"""Tests for the CLI: check and deidentify, exit codes, manifest contents."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from dicom_deidentifier import __version__
from dicom_deidentifier.cli import main
from dicom_deidentifier.profile import PROFILE_VERSION
from tests.synth import KEY, PATIENT_ID, PATIENT_NAME, make_dicom_bytes, make_text_dicom_bytes


def _key_file(tmp_path: Path) -> Path:
    key_file = tmp_path / "key.bin"
    key_file.write_bytes(KEY)
    return key_file


def test_check_exit_codes_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    key = _key_file(tmp_path)
    raw = tmp_path / "raw.dcm"
    raw.write_bytes(make_dicom_bytes(with_phi=True))
    out_dir = tmp_path / "out"

    assert (
        main(
            [
                "dicom",
                "deidentify",
                str(raw),
                "--out",
                str(out_dir),
                "--key-file",
                str(key),
                "--json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    clean = out_dir / "raw.dcm"
    assert clean.exists()

    assert main(["dicom", "check", str(clean), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    assert main(["dicom", "check", str(raw), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_deidentify_without_key_refuses_to_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("DICOM_DEID_KEY", raising=False)
    src = tmp_path / "a.dcm"
    src.write_bytes(make_dicom_bytes(with_phi=True))
    assert main(["dicom", "deidentify", str(src), "--out", str(tmp_path / "o")]) == 1
    assert "no key" in capsys.readouterr().err.lower()


def test_deidentify_writes_manifest_with_no_real_identifiers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    key = _key_file(tmp_path)
    src = tmp_path / "signed.dcm"
    src.write_bytes(make_dicom_bytes(with_phi=True))

    out_dir = tmp_path / "out"
    assert (
        main(["dicom", "deidentify", str(src), "--out", str(out_dir), "--key-file", str(key)]) == 0
    )
    capsys.readouterr()

    manifest = out_dir / "manifest.csv"
    assert manifest.exists()
    text = manifest.read_text()
    assert PATIENT_ID not in text
    assert PATIENT_NAME not in text
    assert "19800101" not in text
    assert "20260101" not in text

    with manifest.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "pixels_unchecked"
    assert row["profile_version"] == PROFILE_VERSION
    assert row["tool_version"] == __version__
    assert row["output_rel"] == "signed.dcm"
    assert row["pseudo_patient_id"].startswith("P-")

    payload = json.loads((out_dir / "manifest.json").read_text())
    assert payload["rows"][0]["status"] == "pixels_unchecked"


def test_deidentify_routes_burned_in_text_to_review(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    key = _key_file(tmp_path)
    src = tmp_path / "burned.dcm"
    src.write_bytes(make_text_dicom_bytes("PATIENT JANE DOE"))

    out_dir = tmp_path / "out"
    rc = main(
        [
            "dicom",
            "deidentify",
            str(src),
            "--out",
            str(out_dir),
            "--key-file",
            str(key),
            "--check-pixels",
            "--json",
        ]
    )
    assert rc == 1  # a needs_review file means the run is not all-ok
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["results"][0]["status"] == "needs_review"
    assert (out_dir / "_review" / "burned.dcm").exists()
    assert not (out_dir / "burned.dcm").exists()

    # The manifest names codes only, and never the OCR text.
    text = (out_dir / "manifest.csv").read_text()
    assert "JANE" not in text.upper()


def test_deidentify_one_bad_file_does_not_stop_the_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    key = _key_file(tmp_path)
    good = tmp_path / "good.dcm"
    good.write_bytes(make_dicom_bytes(with_phi=True))
    bad = tmp_path / "bad.dcm"
    bad.write_bytes(b"garbage that is not dicom")
    out_dir = tmp_path / "out"

    rc = main(
        ["dicom", "deidentify", str(good), str(bad), "--out", str(out_dir), "--key-file", str(key)]
    )
    capsys.readouterr()
    assert rc == 1  # the bad file failed
    assert (out_dir / "good.dcm").exists()  # but the good one was still written

    with (out_dir / "manifest.csv").open(newline="", encoding="utf-8") as handle:
        rows = {r["source_key"]: r for r in csv.DictReader(handle)}
    assert rows[str(good)]["status"] == "pixels_unchecked"
    assert rows[str(bad)]["status"] == "failed"


def test_check_pixels_without_ocr_extra_refuses(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    import dicom_deidentifier.pixels as pixels_module

    src = tmp_path / "a.dcm"
    src.write_bytes(make_dicom_bytes())

    def unavailable() -> object:
        raise pixels_module.PixelOcrUnavailable("install hint")

    pixels_module._ocr_engine.cache_clear()
    monkeypatch.setattr(pixels_module, "_ocr_engine", unavailable)
    try:
        assert main(["dicom", "check", str(src), "--check-pixels"]) == 1
        assert "install hint" in capsys.readouterr().err
    finally:
        monkeypatch.undo()
        pixels_module._ocr_engine.cache_clear()
