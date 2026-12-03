"""De-identify DICOM files under the profile, verify them, and route them to output or review.

`deidentify_file` reads one file, applies `tanuh_deidentifier.profile.apply` in a private
temporary directory, audits the result, and writes it to `dst` only when the audit passes;
a file whose pixels OCR flags (or cannot decode, or that declares `BurnedInAnnotation=YES`)
is written under `review_dir` instead for a person to rule on. `deidentify_bytes` does the
same for DICOM bytes held in memory. Both return a `DicomDeidentifyResult`; one bad file is
one failed result, never an exception that stops the batch.

The write into the destination is staged: the audited bytes go to a hidden temporary file
next to the destination and are moved into place with `os.replace`, so a destination file is
either the old one or the complete new one. A failed write is reported for that file alone.
"""

from __future__ import annotations

import io
import os
import shutil
import tempfile
from pathlib import Path

import pydicom

from tanuh_deidentifier.audit import audit_file
from tanuh_deidentifier.models import (
    FAILED,
    NEEDS_REVIEW,
    OK,
    PIXELS_UNCHECKED,
    DicomAuditResult,
    DicomDeidentifyResult,
    Severity,
)
from tanuh_deidentifier.pixels import BURNED_IN_TEXT, PIXEL_DECODE_ERROR
from tanuh_deidentifier.profile import ProfileError, apply, declares_burned_in

_REVIEW_CODES = {BURNED_IN_TEXT, PIXEL_DECODE_ERROR}


def deidentify_file(
    src: Path,
    dst: Path,
    review_dir: Path,
    *,
    source_key: str | None = None,
    key: bytes,
    check_pixels: bool = False,
) -> DicomDeidentifyResult:
    """De-identify `src`, verify it, and write it to `dst` or `review_dir`.

    Status is `ok` when the audit passes (and pixels are clean or unchecked was allowed),
    `needs_review` when pixels are flagged and `check_pixels` is on, and `failed` otherwise.
    Without `check_pixels` a passing file is `pixels_unchecked`, and goes to `dst`.
    """
    reported_key = source_key if source_key is not None else str(src)
    try:
        data = src.read_bytes()
    except OSError as error:
        return _failed(reported_key, f"read error: {error.strerror or error}")
    return deidentify_bytes(
        data,
        dst,
        review_dir,
        source_key=reported_key,
        key=key,
        check_pixels=check_pixels,
    )


def deidentify_bytes(
    data: bytes,
    dst: Path,
    review_dir: Path,
    *,
    source_key: str,
    key: bytes,
    check_pixels: bool = False,
) -> DicomDeidentifyResult:
    """De-identify DICOM `data` and write it to `dst`, or to `review_dir` when flagged."""
    try:
        dataset = pydicom.dcmread(io.BytesIO(data), force=False)
    except Exception as error:
        return _failed(source_key, f"unreadable DICOM: {type(error).__name__}")

    try:
        meta = apply(dataset, key)
    except ProfileError as error:
        return _failed(source_key, str(error))

    with tempfile.TemporaryDirectory(prefix="tanuh-deid-") as work:
        tmp_path = Path(work) / "out.dcm"
        try:
            dataset.save_as(tmp_path, enforce_file_format=True)
        except Exception as error:
            return _failed(source_key, f"could not save: {type(error).__name__}")

        post_audit = audit_file(tmp_path, source_key=source_key, check_pixels=check_pixels)
        hard_errors = [
            f
            for f in post_audit.findings
            if f.severity is Severity.ERROR and f.code not in _REVIEW_CODES
        ]
        if not post_audit.valid_dicom or hard_errors:
            return DicomDeidentifyResult(
                source_key=source_key,
                status=FAILED,
                output_rel=None,
                pseudo_patient_id=meta.pseudo_patient_id,
                pseudo_study_uid=meta.pseudo_study_uid,
                audit=post_audit,
                error="post-deidentification verification failed",
            )

        review_reasons = _review_reasons(tmp_path, post_audit, check_pixels)
        if review_reasons:
            target = review_dir / dst.name
            written = _safe_write(tmp_path, target)
            if written is None:
                return DicomDeidentifyResult(
                    source_key=source_key,
                    status=FAILED,
                    output_rel=None,
                    pseudo_patient_id=meta.pseudo_patient_id,
                    pseudo_study_uid=meta.pseudo_study_uid,
                    audit=post_audit,
                    error="write to review folder failed",
                )
            return DicomDeidentifyResult(
                source_key=source_key,
                status=NEEDS_REVIEW,
                output_rel=str(target),
                pseudo_patient_id=meta.pseudo_patient_id,
                pseudo_study_uid=meta.pseudo_study_uid,
                audit=post_audit,
            )

        written = _safe_write(tmp_path, dst)
        if written is None:
            return DicomDeidentifyResult(
                source_key=source_key,
                status=FAILED,
                output_rel=None,
                pseudo_patient_id=meta.pseudo_patient_id,
                pseudo_study_uid=meta.pseudo_study_uid,
                audit=post_audit,
                error="write failed",
            )
        status = OK if check_pixels else PIXELS_UNCHECKED
        return DicomDeidentifyResult(
            source_key=source_key,
            status=status,
            output_rel=str(dst),
            pseudo_patient_id=meta.pseudo_patient_id,
            pseudo_study_uid=meta.pseudo_study_uid,
            audit=post_audit,
        )


def _review_reasons(path: Path, post_audit: DicomAuditResult, check_pixels: bool) -> list[str]:
    """Why the audited file goes to the review folder: OCR hits, undecodable pixels, or a
    declared BurnedInAnnotation=YES. Empty when the file should go straight to output."""
    if not check_pixels:
        return []
    reasons = [f.code for f in post_audit.findings if f.code in _REVIEW_CODES]
    try:
        dataset = pydicom.dcmread(path, stop_before_pixels=True)
    except Exception:  # pragma: no cover - just audited successfully
        return reasons or ["unreadable_after_audit"]
    if declares_burned_in(dataset):
        reasons.append("burned_in_annotation_declared")
    return reasons


def _safe_write(src: Path, dst: Path) -> Path | None:
    """Copy `src` to `dst` through a staged file; None when the write failed."""
    staged = dst.parent / f".{dst.name}.tmp-{os.getpid()}"
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, staged)
        os.replace(staged, dst)
        return dst
    except OSError:
        staged.unlink(missing_ok=True)
        return None


def _failed(source_key: str, error: str) -> DicomDeidentifyResult:
    return DicomDeidentifyResult(
        source_key=source_key,
        status=FAILED,
        output_rel=None,
        pseudo_patient_id=None,
        pseudo_study_uid=None,
        audit=None,
        error=error,
    )
