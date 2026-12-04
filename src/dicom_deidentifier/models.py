"""The immutable results and manifest rows the commands report.

`Severity` is a finding's level, `DicomFinding` one audit finding, `DicomAuditResult` the
outcome for one file, `DicomDeidentifyResult` the outcome of de-identifying one file, and
`ManifestRow` one row of the manifest a deidentify run writes. Each result carries an `ok`
property and a `to_dict` for the JSON output; a deidentify result whose file failed holds
`output_rel` None, because no file was written.

A finding carries a tag, a keyword, a code and a short reason, and that is all: values are
never copied into findings or exceptions, so a report can be shown where the patient data it
describes cannot.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

OK = "ok"
NEEDS_REVIEW = "needs_review"
FAILED = "failed"
PIXELS_UNCHECKED = "pixels_unchecked"


class Severity(StrEnum):
    """Severity of a finding."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class DicomFinding:
    """One audit finding on a DICOM file. Never carries raw tag values."""

    tag: str
    keyword: str
    severity: Severity
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "tag": self.tag,
            "keyword": self.keyword,
            "severity": self.severity.value,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class DicomAuditResult:
    """Outcome of auditing one DICOM file against the profile."""

    source_key: str
    valid_dicom: bool
    modality: str | None
    rows: int | None
    columns: int | None
    findings: tuple[DicomFinding, ...]

    @property
    def ok(self) -> bool:
        """True when the file is a valid DICOM with zero ERROR findings."""
        return self.valid_dicom and not any(f.severity is Severity.ERROR for f in self.findings)

    def codes(self) -> list[str]:
        return [f.code for f in self.findings]

    def to_dict(self) -> dict[str, object]:
        return {
            "source_key": self.source_key,
            "ok": self.ok,
            "valid_dicom": self.valid_dicom,
            "modality": self.modality,
            "rows": self.rows,
            "columns": self.columns,
            "findings": [f.to_dict() for f in self.findings],
        }


@dataclass(frozen=True)
class DicomDeidentifyResult:
    """Outcome of de-identifying one DICOM file.

    `status` is `ok`, `needs_review`, `failed` or `pixels_unchecked`; `output_rel` is the
    written file's path relative to the output directory, or None when nothing was written.
    """

    source_key: str
    status: str
    output_rel: str | None
    pseudo_patient_id: str | None
    pseudo_study_uid: str | None
    audit: DicomAuditResult | None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status in (OK, PIXELS_UNCHECKED)

    def to_dict(self) -> dict[str, object]:
        return {
            "source_key": self.source_key,
            "status": self.status,
            "ok": self.ok,
            "output_rel": self.output_rel,
            "pseudo_patient_id": self.pseudo_patient_id,
            "pseudo_study_uid": self.pseudo_study_uid,
            "error": self.error,
            "audit": self.audit.to_dict() if self.audit is not None else None,
        }


@dataclass(frozen=True)
class ManifestRow:
    """One row of the manifest: what happened to one source. Carries no real identifiers."""

    source_key: str
    output_rel: str | None
    pseudo_patient_id: str | None
    pseudo_study_uid: str | None
    status: str
    finding_codes: tuple[str, ...]
    profile_version: str
    tool_version: str

    def to_dict(self) -> dict[str, object]:
        return {
            "source_key": self.source_key,
            "output_rel": self.output_rel,
            "pseudo_patient_id": self.pseudo_patient_id,
            "pseudo_study_uid": self.pseudo_study_uid,
            "status": self.status,
            "finding_codes": list(self.finding_codes),
            "profile_version": self.profile_version,
            "tool_version": self.tool_version,
        }

    @classmethod
    def from_result(
        cls, result: DicomDeidentifyResult, profile_version: str, tool_version: str
    ) -> ManifestRow:
        codes = result.audit.codes() if result.audit is not None else []
        if result.error is not None:
            codes.append("error")
        return cls(
            source_key=result.source_key,
            output_rel=result.output_rel,
            pseudo_patient_id=result.pseudo_patient_id,
            pseudo_study_uid=result.pseudo_study_uid,
            status=result.status,
            finding_codes=tuple(codes),
            profile_version=profile_version,
            tool_version=tool_version,
        )
