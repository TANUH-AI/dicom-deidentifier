"""The DICOM de-identification profile this tool and the data lake share.

`KEEP_AS_IS` names the clinical and technical attributes kept unchanged, `ACTIONS` names the
tags given a treatment (X remove, Z empty, R replace, U remap to a deterministic UID,
D shift the date and drop the time of day), and `apply` rewrites a dataset under those rules.
`PROFILE_VERSION` stamps every manifest row, so output made by an older profile can be told
apart. `DATE_TAGS` and `TIME_TAGS` list the date and time tags `audit` expects shifted or gone.

The profile is an allow-list, in the lake's direction: a tag on neither list is removed, every
private tag is removed, and a sequence on neither list is dropped whole. Two tags sit on the
keep list beyond the lake's — `SOPClassUID` (what the file is) and `SpecificCharacterSet`
(how its strings decode) — because removing either corrupts the file rather than protecting
the patient. `Manufacturer` and `ManufacturerModelName` are deliberately absent pending the
BCS team's answer on scanner-difference handling; adding them is a profile version bump.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from pydicom.dataset import Dataset

from tanuh_deidentifier.pseudonym import (
    date_shift_days,
    pseudo_patient_id,
    pseudo_study_id,
    pseudo_uid,
)

PROFILE_VERSION = "tanuh-dicom-v1"
AGE_CAP_YEARS = 85  # the lake caps at 85+ for its IEC submission; 89 (HIPAA) would need a bump
_AGE_RE = re.compile(r"^(\d{1,3})([DWMY]?)$")
_REVIEW_FLAG_TAG = (0x0028, 0x0301)  # BurnedInAnnotation

KEEP_AS_IS: frozenset[str] = frozenset(
    {
        "Modality",
        "BodyPartExamined",
        "SeriesDescription",
        "PatientPosition",
        "ViewPosition",
        "Laterality",
        "Rows",
        "Columns",
        "NumberOfFrames",
        "PixelSpacing",
        "SliceThickness",
        "SpacingBetweenSlices",
        "ImageOrientationPatient",
        "ImagePositionPatient",
        "ImageType",
        "PhotometricInterpretation",
        "BitsAllocated",
        "BitsStored",
        "HighBit",
        "PixelRepresentation",
        "SamplesPerPixel",
        "PlanarConfiguration",
        "PixelData",
        "RescaleSlope",
        "RescaleIntercept",
        "RescaleType",
        "WindowCenter",
        "WindowWidth",
        "WindowCenterWidthExplanation",
        "LossyImageCompression",
        "LossyImageCompressionRatio",
        "LossyImageCompressionMethod",
        "AcquisitionMatrix",
        "KVP",
        "MagneticFieldStrength",
        "FlipAngle",
        "EchoTime",
        "RepetitionTime",
        "InversionTime",
        "ExposureTime",
        "XRayTubeCurrent",
        "Exposure",
        "PatientSex",
        "PatientWeight",
        "PatientSize",
        "PatientPregnancyStatus",
        "SmallestImagePixelValue",
        "LargestImagePixelValue",
        "PixelPaddingValue",
        "BurnedInAnnotation",  # kept so 'YES' can route the file to review
        "PatientIdentityRemoved",  # PS3.15's own confirmation tags; the values a
        "DeidentificationMethod",  # de-identifier writes here are not PHI
        "PresentationLUTShape",
        "VOILUTFunction",
        # technical must-haves the lake's file_meta sync relies on or pydicom needs to decode:
        "SOPClassUID",
        "SpecificCharacterSet",
    }
)

# keyword -> action code. X=remove, Z=zero-length, R=replace, U=uid remap, D=date shift.
ACTIONS: dict[str, str] = {
    "PatientID": "R:patient",
    "PatientName": "R:patient",
    "PatientAge": "R:age_cap",
    "StudyDescription": "R:study",
    "StudyID": "Z",
    "PatientAddress": "X",
    "PatientBirthDate": "X",
    "PatientBirthTime": "X",
    "PatientBirthName": "X",
    "PatientMotherBirthName": "X",
    "OtherPatientIDs": "X",
    "OtherPatientNames": "X",
    "OtherPatientIDsSequence": "X",
    "EthnicGroup": "X",
    "CountryOfResidence": "X",
    "RegionOfResidence": "X",
    "PatientComments": "X",
    "ImageComments": "X",
    "VisitComments": "X",
    "StudyComments": "X",
    "AccessionNumber": "X",
    "ReferringPhysicianName": "X",
    "PerformingPhysicianName": "X",
    "NameOfPhysiciansReadingStudy": "X",
    "OperatorsName": "X",
    "InstitutionName": "X",
    "InstitutionAddress": "X",
    "InstitutionalDepartmentName": "X",
    "StationName": "X",
    "DeviceSerialNumber": "X",
    "ProtocolName": "X",
    "DeviceUID": "U",
    "StudyInstanceUID": "U",
    "SeriesInstanceUID": "U",
    "SOPInstanceUID": "U",
    "FrameOfReferenceUID": "U",
    "MediaStorageSOPInstanceUID": "U",
    # Times are removed outright: the time of day works as a linkage key, and a shifted
    # date with the original time beside it would leak the schedule it came from.
    "StudyTime": "X",
    "SeriesTime": "X",
    "AcquisitionTime": "X",
    "ContentTime": "X",
    "InstanceCreationTime": "X",
    # Dates shift by the patient's constant offset; any time of day in a DT value is dropped.
    "StudyDate": "D",
    "SeriesDate": "D",
    "AcquisitionDate": "D",
    "ContentDate": "D",
    "AcquisitionDateTime": "D",
    "LastMenstrualDate": "D",
    "PerformedProcedureStepStartDate": "D",
    "PerformedProcedureStepEndDate": "D",
    "InstanceCreationDate": "D",
}

DATE_TAGS: frozenset[str] = frozenset(name for name, action in ACTIONS.items() if action == "D")
TIME_TAGS: frozenset[str] = frozenset(
    name for name, action in ACTIONS.items() if action == "X" and name.endswith("Time")
)

TYPE2_KEEP_EMPTY: frozenset[str] = frozenset({"PatientName", "PatientID", "PatientSex", "StudyID"})

# file meta kept as-is; MediaStorageSOPInstanceUID is remapped through ACTIONS.
# FileMetaInformationVersion is written by pydicom itself on every save.
FILE_META_KEEP: frozenset[str] = frozenset(
    {
        "MediaStorageSOPClassUID",
        "TransferSyntaxUID",
        "ImplementationClassUID",
        "ImplementationVersionName",
        "FileMetaInformationVersion",
        "FileMetaInformationGroupLength",
    }
)


class ProfileError(Exception):
    """The dataset cannot be de-identified under the profile (says which tag, never its value)."""


@dataclass(frozen=True)
class ApplyResult:
    """What applying the profile produced: the pseudonyms written, the counts, and the
    keyword of every tag removed or replaced (keywords only; values never travel)."""

    pseudo_patient_id: str
    pseudo_study_uid: str | None
    removed: int = 0
    replaced: int = 0
    uids_remapped: int = 0
    dates_shifted: int = 0
    removed_keywords: tuple[str, ...] = ()
    replaced_keywords: tuple[str, ...] = ()


def patient_reference(dataset: Dataset) -> str:
    """The source patient reference pseudonyms derive from: `PatientID`, which must be set."""
    patient_id = str(dataset.get("PatientID", "") or "").strip()
    if not patient_id:
        raise ProfileError("PatientID is empty; no pseudonym can be derived")
    return patient_id


def apply(dataset: Dataset, key: bytes) -> ApplyResult:
    """Rewrite `dataset` in place under the profile; returns the `ApplyResult`.

    Raises `ProfileError` when the file carries no `PatientID` to derive a pseudonym from.
    """
    patient_ref = patient_reference(dataset)
    p_patient = pseudo_patient_id(key, patient_ref)
    shift = date_shift_days(key, p_patient)
    study_uid = str(dataset.get("StudyInstanceUID", "") or "").strip()
    p_study = pseudo_study_id(key, study_uid) if study_uid else ""

    counts = {"removed": 0, "replaced": 0, "uids_remapped": 0, "dates_shifted": 0}
    removed_keywords: list[str] = []
    replaced_keywords: list[str] = []

    meta = getattr(dataset, "file_meta", None)
    if meta is not None:
        for elem in list(meta.iterall()):
            if elem.keyword == "MediaStorageSOPInstanceUID":
                elem.value = pseudo_uid(key, str(elem.value))
                counts["uids_remapped"] += 1
                replaced_keywords.append("MediaStorageSOPInstanceUID")
            elif elem.keyword not in FILE_META_KEEP:
                del meta[elem.tag]
                counts["removed"] += 1
                removed_keywords.append(elem.keyword or str(elem.tag))

    for elem in list(dataset):
        if elem.tag.is_private:
            del dataset[elem.tag]
            counts["removed"] += 1
            removed_keywords.append(f"private:{elem.tag}")
            continue
        if elem.VR == "SQ":
            del dataset[elem.tag]
            counts["removed"] += 1
            removed_keywords.append(keyword_of(elem))
            continue

        keyword = elem.keyword or ""
        action = ACTIONS.get(keyword)
        if action is None:
            if keyword in KEEP_AS_IS:
                continue
            del dataset[elem.tag]
            counts["removed"] += 1
            removed_keywords.append(keyword_of(elem))
            continue

        if action == "X":
            del dataset[elem.tag]
            counts["removed"] += 1
            removed_keywords.append(keyword_of(elem))
        elif action == "Z":
            elem.value = None
            counts["replaced"] += 1
            replaced_keywords.append(keyword_of(elem))
        elif action == "U":
            elem.value = pseudo_uid(key, str(elem.value))
            counts["uids_remapped"] += 1
            replaced_keywords.append(keyword_of(elem))
        elif action == "D":
            elem.value = _shift_date_value(elem.value, shift)
            counts["dates_shifted"] += 1
            replaced_keywords.append(keyword_of(elem))
        elif action.startswith("R:"):
            param = action[2:]
            if param == "patient":
                elem.value = p_patient
            elif param == "study":
                elem.value = f"Study {p_study}".strip()
            elif param == "age_cap":
                elem.value = _cap_age(elem.value)
            counts["replaced"] += 1
            replaced_keywords.append(keyword_of(elem))

    if "SOPClassUID" in dataset and meta is not None:
        meta.MediaStorageSOPClassUID = dataset.SOPClassUID

    # Type 2 tags must be present even when the source lacked them; a file without them
    # can be refused by archives whatever the profile did to the rest.
    for keyword, value in (
        ("PatientName", p_patient),
        ("PatientID", p_patient),
        ("PatientSex", None),
        ("StudyID", None),
    ):
        if keyword not in dataset:
            setattr(dataset, keyword, value)

    return ApplyResult(
        pseudo_patient_id=p_patient,
        pseudo_study_uid=pseudo_uid(key, study_uid) if study_uid else None,
        removed_keywords=tuple(removed_keywords),
        replaced_keywords=tuple(replaced_keywords),
        **counts,
    )


def keyword_of(elem: object) -> str:
    """The element's keyword, or its hex tag: a name to report, never a value."""
    keyword = getattr(elem, "keyword", "") or ""
    if keyword:
        return keyword
    tag = getattr(elem, "tag", None)
    return str(tag) if tag is not None else "unknown"


def _cap_age(value: object) -> str:
    """Cap a years age at `AGE_CAP_YEARS`; paediatric D/W/M precision passes through.

    An unparseable value becomes empty rather than passing through, because a value the
    profile cannot read is a value it cannot promise anything about.
    """
    text = str(value).strip()
    match = _AGE_RE.fullmatch(text)
    if not match:
        return ""
    number, unit = int(match.group(1)), match.group(2)
    if unit in ("", "Y"):
        return f"{min(number, AGE_CAP_YEARS):03d}Y"
    return text


def _shift_date_value(value: object, shift_days: int) -> str:
    """A date value shifted by `shift_days`, with any time-of-day dropped.

    An unparseable date-like value becomes empty: removing it is the only outcome that
    cannot leak the original.
    """
    if not value:
        return ""
    text = str(value).strip()
    try:
        parsed = datetime.strptime(text[:8], "%Y%m%d")
    except ValueError:
        return ""
    shifted = parsed.toordinal() + shift_days
    return date.fromordinal(shifted).strftime("%Y%m%d")


def declares_burned_in(dataset: Dataset) -> bool:
    """True when `BurnedInAnnotation` says YES."""
    return str(dataset.get("BurnedInAnnotation", "") or "").strip().upper() == "YES"
