"""Shared synthetic DICOM builders for the tests.

Every DICOM in this suite is built here, in code, from fabricated values: no real patient
data is ever committed or read. `_make_dicom_bytes` builds a minimal valid file with a
configurable set of identifiers, and `_make_text_dicom_bytes` draws text onto the pixels so
OCR can be exercised without any real image.
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pydicom
from PIL import Image, ImageDraw, ImageFont
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

STUDY_UID = "1.2.826.0.1.3680043.8.498.1"
SERIES_UID = "1.2.826.0.1.3680043.8.498.2"
PATIENT_ID = "TEST-PATIENT-0001"
PATIENT_NAME = "TEST^PATIENT^ONE"
KEY = b"test-key-material-0123456789abcdef"


def _base(modality: str = "MG") -> FileDataset:
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = (
        pydicom.uid.DigitalMammographyXRayImageStorageForPresentation
    )
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset("synthetic.dcm", {}, file_meta=file_meta, preamble=b"\0" * 128)
    ds.SOPClassUID = file_meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = file_meta.MediaStorageSOPInstanceUID
    ds.Modality = modality
    ds.Rows = 4
    ds.Columns = 4
    ds.BitsAllocated = 8
    ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelData = bytes(16)
    return ds


def make_dicom_bytes(
    *,
    modality: str = "MG",
    with_phi: bool = False,
    with_private: bool = False,
    with_nested_phi: bool = False,
    with_structure: bool = False,
    burned_in: str | None = None,
    patient_id: str = PATIENT_ID,
    patient_name: str = PATIENT_NAME,
    study_uid: str = STUDY_UID,
    study_date: str = "20260101",
    acquisition_date: str | None = None,
) -> bytes:
    """A minimal valid DICOM file with optional PHI, private tags and nested sequences."""
    ds = _base(modality)
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = SERIES_UID

    if with_phi:
        ds.PatientName = patient_name
        ds.PatientID = patient_id
        ds.PatientBirthDate = "19800101"
        ds.PatientSex = "F"
        ds.PatientWeight = 72.5
        ds.PatientSize = 1.70
        ds.PatientAge = "095Y"
        ds.StudyDate = study_date
        ds.SeriesDate = study_date
        ds.AcquisitionDate = acquisition_date or study_date
        ds.ContentDate = study_date
        ds.StudyTime = "141850"
        ds.AcquisitionTime = "142130"
        ds.InstitutionName = "Test Clinic"
        ds.ReferringPhysicianName = "Dr^Test"
        ds.AccessionNumber = "ACC-1"
        ds.StudyDescription = "Screening"

    if with_private:
        block = ds.private_block(0x0011, "TEST_CREATOR", create=True)
        block.add_new(0x10, "LO", "PRIVATE-VAL")

    if with_nested_phi:
        item = Dataset()
        item.PatientName = "Nested^Patient"
        ds.ReferencedStudySequence = Sequence([item])

    if with_structure:
        ds.ViewPosition = "CC"
        ds.Laterality = "L"
        ds.BodyPartExamined = "BREAST"
        ds.PatientPosition = "HFP"

    if burned_in is not None:
        ds.BurnedInAnnotation = burned_in

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def make_text_dicom_bytes(
    text: str | None,
    *,
    patient_id: str = PATIENT_ID,
    size: tuple[int, int] = (400, 120),
    font_size: int = 32,
) -> bytes:
    """An 8-bit grayscale DICOM with optional text drawn onto its pixels."""
    img = Image.new("L", size, color=0)
    if text:
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=font_size)
        draw.text((20, 40), text, fill=255, font=font)
    arr = np.asarray(img, dtype=np.uint8)

    ds = _base("MG")
    ds.PatientName = "TEST^PATIENT"
    ds.PatientID = patient_id
    ds.StudyInstanceUID = STUDY_UID
    ds.SeriesInstanceUID = SERIES_UID
    ds.Rows, ds.Columns = arr.shape
    ds.PixelData = arr.tobytes()

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def make_multiframe_bytes(frames: int = 3) -> bytes:
    """A multi-frame DICOM whose frames are plain gray, with a patient ID set."""
    arr = np.zeros((frames, 8, 8), dtype=np.uint8)
    for i in range(frames):
        arr[i] = i * 40

    ds = _base("US")
    ds.PatientName = "TEST^PATIENT"
    ds.PatientID = PATIENT_ID
    ds.StudyInstanceUID = STUDY_UID
    ds.SeriesInstanceUID = SERIES_UID
    ds.NumberOfFrames = frames
    ds.Rows, ds.Columns = 8, 8
    ds.PixelData = arr.tobytes()

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def make_compressed_bytes() -> bytes:
    """A JPEG Lossless compressed DICOM, transcoded with gdcm from a synthetic plain one.

    Exercises the gdcm decode path end to end without any real image.
    """
    import tempfile

    import gdcm

    jpeg_lossless_tstype = gdcm.TransferSyntax.GetTSType("1.2.840.10008.1.2.4.70")
    with tempfile.TemporaryDirectory() as work:
        plain = Path(work) / "plain.dcm"
        plain.write_bytes(make_text_dicom_bytes(None))
        compressed = Path(work) / "lossless.dcm"

        reader = gdcm.ImageReader()
        reader.SetFileName(str(plain))
        assert reader.Read(), "gdcm could not read the synthetic file"

        change = gdcm.ImageChangeTransferSyntax()
        change.SetTransferSyntax(gdcm.TransferSyntax(jpeg_lossless_tstype))
        change.SetInput(reader.GetImage())
        assert change.Change(), "gdcm could not transcode to JPEG Lossless"

        writer = gdcm.ImageWriter()
        writer.SetFileName(str(compressed))
        writer.SetFile(reader.GetFile())
        writer.SetImage(change.GetOutput())
        assert writer.Write(), "gdcm could not write the compressed file"
        return compressed.read_bytes()
