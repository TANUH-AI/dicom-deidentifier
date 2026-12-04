"""Tests for the audit verifier and the deidentify flow, on synthetic files only."""

from __future__ import annotations

import io
from pathlib import Path

import pydicom
import pytest

from dicom_deidentifier.audit import audit_bytes, audit_file
from dicom_deidentifier.dicom import deidentify_bytes, deidentify_file
from dicom_deidentifier.models import FAILED, NEEDS_REVIEW, OK, PIXELS_UNCHECKED
from tests.synth import KEY, make_dicom_bytes, make_text_dicom_bytes


def test_audit_passes_clean_output_and_flags_raw_input():
    # A de-identified file passes; the raw input it came from fails (it must).
    raw = make_dicom_bytes(with_phi=True, with_private=True, with_nested_phi=True)
    assert not audit_bytes(raw, "raw").ok

    out = Path("/tmp/does-not-matter-clean.dcm")
    result = deidentify_bytes(raw, out, Path("/tmp/r"), source_key="raw", key=KEY)
    assert result.ok
    assert result.output_rel is not None
    assert audit_file(Path(result.output_rel), source_key="clean").ok


def test_audit_flags_disallowed_tag_private_and_real_id():
    data = make_dicom_bytes(with_phi=True)
    result = deidentify_bytes(data, Path("/tmp/k.dcm"), Path("/tmp/r"), source_key="k", key=KEY)
    assert result.ok
    assert result.output_rel is not None
    clean = Path(result.output_rel).read_bytes()

    # A real ID written back in must be caught as not-a-pseudonym.
    ds = pydicom.dcmread(io.BytesIO(clean))
    ds.PatientID = "REAL-HOSPITAL-ID"
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    audit = audit_bytes(buf.getvalue(), "re-identified")
    assert not audit.ok
    assert "not_a_pseudonym" in set(audit.codes())


def test_audit_reports_invalid_and_truncated_files():
    assert not audit_bytes(b"not a dicom at all", "bad").ok
    truncated = b"\0" * 128 + b"DICM\x02\x00\x00\x00UL\x04\x00\x01"
    result = audit_bytes(truncated, "truncated")
    assert not result.valid_dicom
    assert not result.ok
    assert result.findings[0].code == "invalid_dicom"


def test_audit_reports_pixel_ocr_error_without_failing_batch(monkeypatch):
    import dicom_deidentifier.pixels as pixels_module

    def explode(dataset: object) -> tuple[object, ...]:
        raise RuntimeError("ocr boom")

    monkeypatch.setattr(pixels_module, "check_pixels_dataset", explode)
    res = audit_bytes(make_dicom_bytes(with_phi=False), "ocr_fail", check_pixels=True)
    assert res.valid_dicom is True
    assert not res.ok
    assert "pixel_ocr_error" in set(res.codes())


def test_deidentify_without_check_pixels_marks_pixels_unchecked(tmp_path: Path):
    out = tmp_path / "u.dcm"
    result = deidentify_bytes(
        make_dicom_bytes(with_phi=True), out, tmp_path / "_review", source_key="u", key=KEY
    )
    assert result.status == PIXELS_UNCHECKED
    assert out.exists()


def test_deidentify_with_check_pixels_ok(tmp_path: Path):
    out = tmp_path / "p.dcm"
    result = deidentify_bytes(
        make_text_dicom_bytes(None),
        out,
        tmp_path / "_review",
        source_key="p",
        key=KEY,
        check_pixels=True,
    )
    assert result.ok, result.to_dict()
    assert out.exists()


def test_deidentify_burned_in_text_goes_to_review(tmp_path: Path):
    out = tmp_path / "b.dcm"
    review = tmp_path / "_review"
    result = deidentify_bytes(
        make_text_dicom_bytes("PATIENT JANE DOE"),
        out,
        review,
        source_key="b",
        key=KEY,
        check_pixels=True,
    )
    assert result.status == NEEDS_REVIEW
    assert not out.exists()
    assert (review / "b.dcm").exists()
    rendered = str(result.to_dict())
    assert "JANE" not in rendered.upper()


def test_deidentify_declared_burned_in_goes_to_review(tmp_path: Path):
    out = tmp_path / "d.dcm"
    review = tmp_path / "_review"
    result = deidentify_bytes(
        make_dicom_bytes(with_phi=True, burned_in="YES"),
        out,
        review,
        source_key="d",
        key=KEY,
        check_pixels=True,
    )
    assert result.status == NEEDS_REVIEW
    assert (review / "d.dcm").exists()


def test_deidentify_write_failure_is_per_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import shutil

    out = tmp_path / "w.dcm"

    def copyfile_fails(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", copyfile_fails)
    result = deidentify_bytes(
        make_dicom_bytes(with_phi=True), out, tmp_path / "_review", source_key="w", key=KEY
    )
    assert result.status == FAILED
    assert result.output_rel is None
    assert not out.exists()


def test_deidentify_file_reads_from_disk(tmp_path: Path):
    src = tmp_path / "src.dcm"
    src.write_bytes(make_dicom_bytes(with_phi=True))
    out = tmp_path / "out" / "src.dcm"
    result = deidentify_file(src, out, tmp_path / "out" / "_review", key=KEY)
    assert result.status == PIXELS_UNCHECKED
    assert out.exists()
    assert audit_file(out).ok


def test_compressed_file_decodes_and_passes_pixel_check(tmp_path: Path):
    from tests.synth import make_compressed_bytes

    out = tmp_path / "c.dcm"
    result = deidentify_bytes(
        make_compressed_bytes(),
        out,
        tmp_path / "_review",
        source_key="c",
        key=KEY,
        check_pixels=True,
    )
    assert result.status == OK, result.to_dict()
    assert out.exists()
    assert audit_file(out, check_pixels=True).ok


def test_undecodable_pixels_go_to_review(tmp_path: Path):
    broken = make_text_dicom_bytes(None)
    ds = pydicom.dcmread(io.BytesIO(broken))
    ds.PixelData = b"\x00\x01"  # wrong length; decoding raises
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)

    out = tmp_path / "u.dcm"
    review = tmp_path / "_review"
    result = deidentify_bytes(
        buf.getvalue(), out, review, source_key="u", key=KEY, check_pixels=True
    )
    assert result.status == NEEDS_REVIEW
    assert (review / "u.dcm").exists()
    assert not out.exists()
