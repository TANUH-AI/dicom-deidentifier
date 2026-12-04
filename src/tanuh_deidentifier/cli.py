"""The `tanuh-deid` command line: `dicom check` and `dicom deidentify`.

`main` parses argv, runs the command and returns the process exit status: 0 when every file
passed (a deidentify run without `--check-pixels` counts `pixels_unchecked` as passing), 1
for a refusal this module explains on stderr, and 2 for a command line argparse rejects.

`dicom check <sources...>` audits files already de-identified against the profile.
`dicom deidentify <sources...> --out DIR --key-file PATH` de-identifies into `DIR`, writing
`DIR/manifest.csv` and `DIR/manifest.json`, holding OCR-flagged files in `DIR/_review/`.
Both take `--allow-prefix` (repeatable) for remote downloads, `--check-pixels` for the OCR
inspection, and `--json` for machine-readable output.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    import httpx2 as httpx

import tanuh_deidentifier
from tanuh_deidentifier.audit import audit_bytes, audit_file
from tanuh_deidentifier.dicom import deidentify_bytes, deidentify_file
from tanuh_deidentifier.keys import MissingKey, load_key
from tanuh_deidentifier.manifest import write_manifest
from tanuh_deidentifier.models import (
    FAILED,
    DicomAuditResult,
    DicomDeidentifyResult,
    DicomFinding,
    ManifestRow,
    Severity,
)
from tanuh_deidentifier.pixels import PixelOcrUnavailable, ensure_ocr_available
from tanuh_deidentifier.profile import PROFILE_VERSION
from tanuh_deidentifier.sources import (
    DicomSource,
    DicomSourceRefused,
    fetch_dicom,
    new_client,
    resolve_sources,
)

REVIEW_SUBDIR = "_review"


def main(argv: list[str] | None = None) -> int:
    """The `tanuh-deid` entry point; returns the process exit status."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "dicom" and args.dicom_command == "check":
        return dicom_check(
            args.sources,
            allowed_prefixes=args.allow_prefix,
            check_pixels=args.check_pixels,
            as_json=args.as_json,
        )
    return dicom_deidentify(
        args.sources,
        args.out,
        key_file=args.key_file,
        allowed_prefixes=args.allow_prefix,
        check_pixels=args.check_pixels,
        as_json=args.as_json,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tanuh-deid", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    dicom = commands.add_parser("dicom", help="de-identify and verify DICOM files")
    dicom_commands = dicom.add_subparsers(dest="dicom_command", required=True)

    check = dicom_commands.add_parser("check", help="audit files against the DICOM profile")
    check.add_argument(
        "sources", nargs="+", help="DICOM file paths, directories, .txt/.csv lists, or URLs"
    )
    check.add_argument(
        "--allow-prefix",
        action="append",
        default=[],
        help="allowed URL prefix for remote downloads (repeatable)",
    )
    check.add_argument(
        "--check-pixels",
        action="store_true",
        help="run OCR for burned-in text (requires the ocr extra)",
    )
    check.add_argument("--json", dest="as_json", action="store_true", help="emit JSON output")

    deid = dicom_commands.add_parser("deidentify", help="de-identify files under the profile")
    deid.add_argument(
        "sources", nargs="+", help="DICOM file paths, directories, .txt/.csv lists, or URLs"
    )
    deid.add_argument("--out", required=True, help="output directory")
    deid.add_argument(
        "--key-file",
        required=False,
        help="file holding the HMAC key (or set TANUH_DEID_KEY)",
    )
    deid.add_argument(
        "--allow-prefix",
        action="append",
        default=[],
        help="allowed URL prefix for remote downloads (repeatable)",
    )
    deid.add_argument(
        "--check-pixels",
        action="store_true",
        help="run OCR and hold flagged files in _review/ (requires the ocr extra)",
    )
    deid.add_argument("--json", dest="as_json", action="store_true", help="emit JSON output")
    return parser


def dicom_check(
    sources: list[str],
    *,
    allowed_prefixes: list[str],
    check_pixels: bool,
    as_json: bool,
) -> int:
    """Audit every source against the profile; 0 when all pass, 1 otherwise."""
    if check_pixels and _ocr_unavailable():
        return 1
    try:
        resolved = resolve_sources(sources, allowed_prefixes=allowed_prefixes)
    except DicomSourceRefused as error:
        print(str(error), file=sys.stderr)
        return 1

    results: list[DicomAuditResult] = []
    has_urls = any(s.kind == "url" for s in resolved)
    try:
        client_ctx: contextlib.AbstractContextManager[httpx.Client | None] = (
            new_client() if has_urls else contextlib.nullcontext(None)
        )
    except ModuleNotFoundError:
        print(
            "remote sources need the remote extra: uv pip install -e '.[remote]'",
            file=sys.stderr,
        )
        return 1
    with client_ctx as client:
        for src in resolved:
            if src.kind == "file":
                results.append(audit_file(Path(src.raw), check_pixels=check_pixels))
            else:
                fetched = fetch_dicom(src, client=client)
                if fetched.data is None:
                    results.append(_fetch_error(src.key, fetched.error or "unknown error"))
                else:
                    results.append(audit_bytes(fetched.data, src.key, check_pixels=check_pixels))

    all_ok = all(r.ok for r in results)
    if as_json:
        print(
            json.dumps(
                {
                    "ok": all_ok,
                    "total": len(results),
                    "passed": sum(1 for r in results if r.ok),
                    "failed": sum(1 for r in results if not r.ok),
                    "results": [r.to_dict() for r in results],
                },
                indent=2,
            )
        )
    else:
        for r in results:
            status = "PASS" if r.ok else "FAIL"
            print(f"[{status}] {r.source_key} (modality={r.modality or '?'})")
            for f in r.findings:
                print(f"  - {f.severity.value.upper()} {f.tag} {f.code}: {f.message}")
    return 0 if all_ok else 1


def dicom_deidentify(
    sources: list[str],
    out_dir: str,
    *,
    key_file: str | None,
    allowed_prefixes: list[str],
    check_pixels: bool,
    as_json: bool,
) -> int:
    """De-identify every source into `out_dir` and write the manifest."""
    if check_pixels and _ocr_unavailable():
        return 1
    try:
        key = load_key(key_file)
    except MissingKey as error:
        print(str(error), file=sys.stderr)
        return 1
    try:
        resolved = resolve_sources(sources, allowed_prefixes=allowed_prefixes)
    except DicomSourceRefused as error:
        print(str(error), file=sys.stderr)
        return 1

    target = Path(out_dir).resolve()
    target.mkdir(parents=True, exist_ok=True)
    review_dir = target / REVIEW_SUBDIR
    used_names: set[str] = set()
    results = []

    try:
        client_ctx: contextlib.AbstractContextManager[httpx.Client | None] = (
            new_client() if any(s.kind == "url" for s in resolved) else contextlib.nullcontext(None)
        )
    except ModuleNotFoundError:
        print(
            "remote sources need the remote extra: uv pip install -e '.[remote]'",
            file=sys.stderr,
        )
        return 1
    with client_ctx as client:
        for src in resolved:
            dst = _output_path_for(src, target, used_names)
            if src.kind == "file":
                result = deidentify_file(
                    Path(src.raw),
                    dst,
                    review_dir,
                    source_key=src.key,
                    key=key,
                    check_pixels=check_pixels,
                )
            else:
                fetched = fetch_dicom(src, client=client)
                if fetched.data is None:
                    result = _deid_fetch_failed(src.key, fetched.error or "unknown error")
                else:
                    result = deidentify_bytes(
                        fetched.data,
                        dst,
                        review_dir,
                        source_key=src.key,
                        key=key,
                        check_pixels=check_pixels,
                    )
            result = _relativised(result, target)
            results.append(result)

    rows = [
        ManifestRow.from_result(result, PROFILE_VERSION, tanuh_deidentifier.__version__)
        for result in results
    ]
    csv_path, json_path = write_manifest(target, rows)
    all_ok = all(r.ok for r in results)

    if as_json:
        print(
            json.dumps(
                {
                    "ok": all_ok,
                    "total": len(results),
                    "passed": sum(1 for r in results if r.ok),
                    "failed": sum(1 for r in results if not r.ok),
                    "manifest_csv": str(csv_path),
                    "manifest_json": str(json_path),
                    "results": [r.to_dict() for r in results],
                },
                indent=2,
            )
        )
    else:
        for r in results:
            target_line = f" -> {r.output_rel}" if r.output_rel else ""
            print(f"[{r.status.upper()}] {r.source_key}{target_line}")
            if r.error:
                print(f"  - ERROR: {r.error}")
            if r.audit is not None:
                for f in r.audit.findings:
                    print(f"  - {f.severity.value.upper()} {f.tag} {f.code}: {f.message}")
        print(f"manifest: {csv_path}")
    return 0 if all_ok else 1


def _relativised(result: DicomDeidentifyResult, target: Path) -> DicomDeidentifyResult:
    """The result with `output_rel` made relative to `target`, when it is under it."""
    if result.output_rel is None:
        return result
    try:
        rel = os.path.relpath(result.output_rel, target)
    except ValueError:
        return result
    return dataclasses.replace(result, output_rel=rel)


def _output_path_for(source: DicomSource, out_dir: Path, used: set[str]) -> Path:
    """A collision-free output path for `source` under `out_dir`."""
    if source.kind == "file":
        name = Path(source.raw).name
    else:
        name = Path(urlsplit(source.key).path).name or "image.dcm"
    if not name.lower().endswith((".dcm", ".dicom")):
        name = f"{name}.dcm"
    candidate = name
    stem = Path(name).stem
    suffix = Path(name).suffix
    if candidate in used:
        digest = hashlib.sha256(source.key.encode("utf-8")).hexdigest()[:8]
        candidate = f"{stem}_{digest}{suffix}"
        counter = 1
        while candidate in used:
            candidate = f"{stem}_{digest}_{counter}{suffix}"
            counter += 1
    used.add(candidate)
    return out_dir / candidate


def _fetch_error(source_key: str, error: str) -> DicomAuditResult:
    return DicomAuditResult(
        source_key=source_key,
        valid_dicom=False,
        modality=None,
        rows=None,
        columns=None,
        findings=(
            DicomFinding(
                tag="(0000,0000)",
                keyword="",
                severity=Severity.ERROR,
                code="fetch_error",
                message=f"Could not fetch DICOM: {error}",
            ),
        ),
    )


def _deid_fetch_failed(source_key: str, error: str) -> DicomDeidentifyResult:
    return DicomDeidentifyResult(
        source_key=source_key,
        status=FAILED,
        output_rel=None,
        pseudo_patient_id=None,
        pseudo_study_uid=None,
        audit=_fetch_error(source_key, error),
        error=error,
    )


def _ocr_unavailable() -> bool:
    try:
        ensure_ocr_available()
    except PixelOcrUnavailable as error:
        print(str(error), file=sys.stderr)
        return True
    return False


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
