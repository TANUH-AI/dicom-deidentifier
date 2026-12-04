"""Tests for the profile: allow-list, pseudonyms, UID remap, date shift, age cap."""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path

import pydicom
from pydicom.sequence import Sequence

from tanuh_deidentifier import pseudonym
from tanuh_deidentifier.audit import audit_bytes
from tanuh_deidentifier.dicom import deidentify_bytes
from tanuh_deidentifier.profile import AGE_CAP_YEARS, apply
from tests.synth import KEY, PATIENT_ID, STUDY_UID, make_dicom_bytes


def _read(data: bytes) -> pydicom.Dataset:
    return pydicom.dcmread(io.BytesIO(data))


def _deid(data: bytes, tmp_path: Path, name: str, *, key: bytes = KEY):
    out = tmp_path / f"{name}.dcm"
    return deidentify_bytes(data, out, tmp_path / "_review", source_key=name, key=key)


def test_unknown_public_tag_is_removed(tmp_path: Path):
    data = make_dicom_bytes(with_phi=True)
    ds = _read(data)
    ds.Manufacturer = "TestVendor"  # on neither the keep list nor the action list
    ds.ManufacturerModelName = "M-1"
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)

    result = _deid(buf.getvalue(), tmp_path, "unknown")
    assert result.ok, result.to_dict()
    out = _read(Path(result.output_rel).read_bytes())
    assert "Manufacturer" not in out
    assert "ManufacturerModelName" not in out


def test_phi_tags_and_nested_sequences_removed_and_pseudonymised():
    data = make_dicom_bytes(with_phi=True, with_private=True, with_nested_phi=True)
    ds = _read(data)
    apply(ds, KEY)

    assert str(ds.PatientID) == pseudonym.pseudo_patient_id(KEY, PATIENT_ID)
    assert str(ds.PatientName) == pseudonym.pseudo_patient_id(KEY, PATIENT_ID)
    assert "PatientBirthDate" not in ds
    assert "InstitutionName" not in ds
    assert "AccessionNumber" not in ds
    assert "ReferencedStudySequence" not in ds  # a sequence is dropped whole
    assert not any(e.tag.is_private for e in ds)
    assert "StudyTime" not in ds
    assert "AcquisitionTime" not in ds


def test_nested_phi_injected_after_deid_is_caught_by_audit(tmp_path: Path):
    result = _deid(make_dicom_bytes(with_phi=True), tmp_path, "clean")
    assert result.ok
    clean = _read(Path(result.output_rel).read_bytes())

    inner = pydicom.Dataset()
    inner.PatientName = "Nested^Deep"
    inner.PatientBirthDate = "19800101"
    outer = pydicom.Dataset()
    outer.ReferencedStudySequence = Sequence([inner])
    clean.ReferencedPatientSequence = Sequence([outer])

    buf = io.BytesIO()
    clean.save_as(buf, enforce_file_format=True)
    audit = audit_bytes(buf.getvalue(), "injected")
    assert not audit.ok
    assert "sequence_present" in set(audit.codes())


def test_same_patient_same_pseudo_and_shift_across_files(tmp_path: Path):
    january = make_dicom_bytes(with_phi=True, study_date="20260101")
    june = make_dicom_bytes(with_phi=True, study_date="20260615")

    ra = _deid(january, tmp_path, "jan")
    rb = _deid(june, tmp_path, "jun")
    assert ra.pseudo_patient_id == rb.pseudo_patient_id

    ds_a = _read(Path(ra.output_rel).read_bytes())
    ds_b = _read(Path(rb.output_rel).read_bytes())
    shift_a = pseudonym.date_shift_days(KEY, ra.pseudo_patient_id or "")
    expected_a = datetime.strptime("20260101", "%Y%m%d").toordinal() + shift_a
    assert str(ds_a.StudyDate) == datetime.fromordinal(expected_a).strftime("%Y%m%d")
    original_gap = (
        datetime.strptime("20260615", "%Y%m%d") - datetime.strptime("20260101", "%Y%m%d")
    ).days
    out_gap = (
        datetime.strptime(str(ds_b.StudyDate), "%Y%m%d")
        - datetime.strptime(str(ds_a.StudyDate), "%Y%m%d")
    ).days
    assert out_gap == original_gap

    rc = _deid(january, tmp_path, "other", key=b"another-key-entirely-9876543210")
    assert rc.pseudo_patient_id != ra.pseudo_patient_id
    ds_c = _read(Path(rc.output_rel).read_bytes())
    assert str(ds_c.StudyDate) != str(ds_a.StudyDate)


def test_times_removed_and_dates_are_date_only(tmp_path: Path):
    result = _deid(make_dicom_bytes(with_phi=True), tmp_path, "times")
    ds = _read(Path(result.output_rel).read_bytes())
    assert "StudyTime" not in ds
    assert "AcquisitionTime" not in ds
    assert len(str(ds.StudyDate)) == 8
    assert str(ds.StudyDate).isdigit()


def test_uid_remapping_deterministic_and_valid(tmp_path: Path):
    ra = _deid(make_dicom_bytes(with_phi=True), tmp_path, "u1")
    rb = _deid(make_dicom_bytes(with_phi=True), tmp_path, "u2")

    ds_a = _read(Path(ra.output_rel).read_bytes())
    ds_b = _read(Path(rb.output_rel).read_bytes())
    # Study and series UIDs are shared by the two files, so their remaps must match.
    for keyword in ("StudyInstanceUID", "SeriesInstanceUID"):
        uid_a = str(getattr(ds_a, keyword))
        uid_b = str(getattr(ds_b, keyword))
        assert uid_a == uid_b, keyword
        assert pseudonym.PSEUDO_UID_RE.fullmatch(uid_a), uid_a
        assert len(uid_a) <= 64
    # Each file has its own SOPInstanceUID, so each gets its own remap, both valid.
    sop_a = str(ds_a.SOPInstanceUID)
    sop_b = str(ds_b.SOPInstanceUID)
    assert sop_a != sop_b
    assert pseudonym.PSEUDO_UID_RE.fullmatch(sop_a)
    assert pseudonym.PSEUDO_UID_RE.fullmatch(sop_b)
    assert pseudonym.PSEUDO_UID_RE.fullmatch(str(ds_a.file_meta.MediaStorageSOPInstanceUID))
    assert ra.pseudo_study_uid == pseudonym.pseudo_uid(KEY, STUDY_UID)
    # Determinism: the same source UID remaps to the same output under the same key.
    assert pseudonym.pseudo_uid(KEY, STUDY_UID) == pseudonym.pseudo_uid(KEY, STUDY_UID)
    assert pseudonym.pseudo_uid(KEY, STUDY_UID) != pseudonym.pseudo_uid(b"other", STUDY_UID)


def test_type2_tags_present_after_deidentification(tmp_path: Path):
    result = _deid(make_dicom_bytes(with_phi=True), tmp_path, "type2")
    ds = _read(Path(result.output_rel).read_bytes())
    for keyword in ("PatientName", "PatientID", "PatientSex", "StudyID"):
        assert keyword in ds, keyword
    assert str(ds.StudyID).strip() == ""


def test_patient_age_capped(tmp_path: Path):
    assert AGE_CAP_YEARS == 85
    result = _deid(make_dicom_bytes(with_phi=True), tmp_path, "age")  # PatientAge 095Y
    ds = _read(Path(result.output_rel).read_bytes())
    assert str(ds.PatientAge) == f"{AGE_CAP_YEARS:03d}Y"


def test_missing_patient_id_fails_the_file(tmp_path: Path):
    result = _deid(make_dicom_bytes(with_phi=False), tmp_path, "noid")
    assert not result.ok
    assert result.output_rel is None


def test_study_description_generic(tmp_path: Path):
    data = make_dicom_bytes(with_phi=True)
    ds = _read(data)
    ds.StudyDescription = "MAMMOGRAM OF MRS TEST PATIENT ONE"
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)

    result = _deid(buf.getvalue(), tmp_path, "sd")
    assert result.ok
    out = _read(Path(result.output_rel).read_bytes())
    assert str(out.StudyDescription).startswith("Study S-")
    assert "MRS TEST" not in str(out.StudyDescription)


def test_age_cap_unit_variants():
    from tanuh_deidentifier.profile import _cap_age

    assert _cap_age("095Y") == "085Y"
    assert _cap_age("070Y") == "070Y"
    assert _cap_age("006M") == "006M"  # paediatric precision passes through
    assert _cap_age("garbage") == ""


def test_shift_drops_time_components_and_rejects_garbage():
    from tanuh_deidentifier.profile import _shift_date_value

    assert _shift_date_value("20260101", 10) == "20260111"
    assert _shift_date_value("20260101143000", 10) == "20260111"  # time of day dropped
    assert _shift_date_value("not-a-date", 10) == ""
    assert _shift_date_value("", 10) == ""


def test_deidentification_confirmation_tags_are_allowed(tmp_path: Path):
    """PS3.15's own markers survive the profile and pass the audit."""
    result = _deid(make_dicom_bytes(with_phi=True), tmp_path, "confirm")
    assert result.ok
    ds = _read(Path(result.output_rel).read_bytes())
    ds.PatientIdentityRemoved = "YES"
    ds.DeidentificationMethod = "tanuh-dicom-v1"
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    assert audit_bytes(buf.getvalue(), "marked").ok


def test_apply_tolerates_dataset_without_file_meta():
    """An in-memory Dataset with no file_meta applies cleanly (callers build those)."""
    import pydicom as pdcm

    ds = pdcm.Dataset()
    ds.PatientID = "NO-META-1"
    ds.PatientName = "TEST^NOMETA"
    ds.Modality = "MG"
    ds.StudyDate = "20260101"
    result = apply(ds, KEY)
    assert result.pseudo_patient_id.startswith("P-")
    assert str(ds.PatientID) == result.pseudo_patient_id
    assert len(str(ds.StudyDate)) == 8
    assert "PatientName" in ds


def test_apply_result_names_keywords_without_values():
    data = make_dicom_bytes(with_phi=True, with_private=True)
    result = apply(_read(data), KEY)
    assert "InstitutionName" in result.removed_keywords
    assert "PatientID" in result.replaced_keywords
    assert any(k.startswith("private:") for k in result.removed_keywords)
    joined = " ".join(result.removed_keywords + result.replaced_keywords)
    for secret in ("TEST", "SECRET", "1980", "2026"):
        assert secret not in joined
