"""Verify a DICOM file complies with the profile in `tanuh_deidentifier.profile`.

`audit_file` reads a DICOM file from disk and `audit_bytes` raw DICOM bytes; both return a
`DicomAuditResult` naming every finding, walking top-level elements and file meta. A file
fails when it carries a tag the profile does not allow, a private tag, a sequence, an
identifier that is not a pseudonym, a UID that is not in remapped form, a date that is not
empty or a shifted 8-digit value, a surviving time of day, or an uncapped `PatientAge`.
With `check_pixels`, `tanuh_deidentifier.pixels` also inspects the image for burned-in text.

A finding carries the tag, keyword and a short reason, and that is all: values are never
copied into findings or error messages, so a report can be shown where the patient data it
describes cannot.
"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pydicom
from pydicom.dataset import Dataset

from tanuh_deidentifier.models import DicomAuditResult, DicomFinding, Severity
from tanuh_deidentifier.profile import (
    ACTIONS,
    AGE_CAP_YEARS,
    FILE_META_KEEP,
    KEEP_AS_IS,
)
from tanuh_deidentifier.pseudonym import PSEUDO_PATIENT_RE, PSEUDO_UID_RE

_DATE_ONLY_RE = re.compile(r"^\d{8}$")
_AGE_YEARS_RE = re.compile(r"^(\d{1,3})Y$")


def audit_file(
    path: Path, source_key: str | None = None, *, check_pixels: bool = False
) -> DicomAuditResult:
    """Read and audit a DICOM file on disk."""
    key = source_key if source_key is not None else str(path)
    try:
        data = path.read_bytes()
    except OSError as error:
        return _invalid(key, "read_error", f"Could not read file: {error.strerror or error}")
    return audit_bytes(data, key, check_pixels=check_pixels)


def audit_bytes(data: bytes, source_key: str, *, check_pixels: bool = False) -> DicomAuditResult:
    """Audit raw DICOM bytes against the profile."""
    try:
        dataset = pydicom.dcmread(
            io.BytesIO(data), stop_before_pixels=not check_pixels, force=False
        )
        findings: list[DicomFinding] = []
        _walk_file_meta(dataset, source_key, findings)
        _walk_dataset(dataset, findings, prefix="")
        modality = _opt_str(dataset, "Modality")
        rows = _opt_int(dataset, "Rows")
        columns = _opt_int(dataset, "Columns")
    except Exception as error:
        return _invalid(source_key, "invalid_dicom", f"Invalid DICOM data: {type(error).__name__}")

    if check_pixels:
        from tanuh_deidentifier.pixels import (
            PixelOcrUnavailable,
            check_pixels_dataset,
        )

        try:
            findings.extend(check_pixels_dataset(dataset))
        except PixelOcrUnavailable:
            raise
        except Exception as error:
            findings.append(
                DicomFinding(
                    tag="(7FE0,0010)",
                    keyword="PixelData",
                    severity=Severity.ERROR,
                    code="pixel_ocr_error",
                    message=f"Pixel OCR failed: {type(error).__name__}",
                )
            )

    return DicomAuditResult(
        source_key=source_key,
        valid_dicom=True,
        modality=modality,
        rows=rows,
        columns=columns,
        findings=tuple(findings),
    )


def _walk_file_meta(dataset: Dataset, source_key: str, findings: list[DicomFinding]) -> None:
    meta = getattr(dataset, "file_meta", None)
    if meta is None:
        return
    for elem in list(meta.iterall()):
        keyword = elem.keyword or ""
        if elem.tag.is_private:
            findings.append(_finding(elem.tag, keyword, "private_tag", "Private file-meta tag"))
        elif keyword not in FILE_META_KEEP and keyword != "MediaStorageSOPInstanceUID":
            findings.append(
                _finding(elem.tag, keyword, "tag_outside_profile", "File-meta tag not allowed")
            )


def _walk_dataset(dataset: Dataset, findings: list[DicomFinding], *, prefix: str) -> None:
    for elem in dataset:
        tag = elem.tag
        tag_str = f"{prefix}({tag.group:04X},{tag.element:04X})"
        keyword = elem.keyword or ""

        if tag.is_private:
            findings.append(
                DicomFinding(
                    tag=tag_str,
                    keyword=keyword,
                    severity=Severity.ERROR,
                    code="private_tag",
                    message="Private tag present",
                )
            )
            continue

        if elem.VR == "SQ":
            findings.append(
                DicomFinding(
                    tag=tag_str,
                    keyword=keyword,
                    severity=Severity.ERROR,
                    code="sequence_present",
                    message="Sequence present; the profile drops sequences whole",
                )
            )
            continue

        if keyword in ACTIONS:
            _check_actioned(elem, tag_str, keyword, findings)
            continue

        if keyword in KEEP_AS_IS:
            _check_kept(elem, tag_str, keyword, findings)
            continue

        findings.append(
            DicomFinding(
                tag=tag_str,
                keyword=keyword,
                severity=Severity.ERROR,
                code="tag_outside_profile",
                message="Tag on neither the keep list nor the action list",
            )
        )


def _check_actioned(elem: object, tag_str: str, keyword: str, findings: list[DicomFinding]) -> None:
    action = ACTIONS[keyword]
    value = str(getattr(elem, "value", "") or "").strip()

    if action == "X":
        findings.append(
            _at(tag_str, keyword, "removed_tag_present", f"{keyword} should have been removed")
        )
    elif action == "Z":
        if value:
            findings.append(_at(tag_str, keyword, "not_empty", f"{keyword} should be empty"))
    elif action == "R:patient":
        if not PSEUDO_PATIENT_RE.fullmatch(value):
            findings.append(
                _at(tag_str, keyword, "not_a_pseudonym", f"{keyword} is not a pseudonym")
            )
    elif action == "R:study":
        pass  # generic free text; nothing to verify beyond its presence being allowed
    elif action == "R:age_cap":
        match = _AGE_YEARS_RE.fullmatch(value)
        if match and int(match.group(1)) > AGE_CAP_YEARS:
            findings.append(_at(tag_str, keyword, "age_not_capped", f"{keyword} above the age cap"))
    elif action == "U":
        if value and not PSEUDO_UID_RE.fullmatch(value):
            findings.append(
                _at(tag_str, keyword, "uid_not_remapped", f"{keyword} is not a remapped 2.25 UID")
            )
    elif action == "D" and value and not _DATE_ONLY_RE.fullmatch(value):
        findings.append(
            _at(
                tag_str,
                keyword,
                "date_not_shifted",
                f"{keyword} is not a shifted date-only value",
            )
        )


def _check_kept(elem: object, tag_str: str, keyword: str, findings: list[DicomFinding]) -> None:
    vr = str(getattr(elem, "VR", "") or "")
    if vr in ("TM", "DT"):
        findings.append(_at(tag_str, keyword, "time_survives", f"{keyword} carries a time of day"))


def _finding(tag: object, keyword: str, code: str, message: str) -> DicomFinding:
    return DicomFinding(
        tag=str(tag), keyword=keyword, severity=Severity.ERROR, code=code, message=message
    )


def _at(tag_str: str, keyword: str, code: str, message: str) -> DicomFinding:
    return DicomFinding(
        tag=tag_str, keyword=keyword, severity=Severity.ERROR, code=code, message=message
    )


def _invalid(source_key: str, code: str, message: str) -> DicomAuditResult:
    return DicomAuditResult(
        source_key=source_key,
        valid_dicom=False,
        modality=None,
        rows=None,
        columns=None,
        findings=(
            DicomFinding(
                tag="(0000,0000)", keyword="", severity=Severity.ERROR, code=code, message=message
            ),
        ),
    )


def _opt_str(dataset: Dataset, keyword: str) -> str | None:
    raw = dataset.get(keyword)
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _opt_int(dataset: Dataset, keyword: str) -> int | None:
    raw = dataset.get(keyword)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None
