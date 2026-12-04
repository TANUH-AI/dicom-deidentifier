"""The manifest a deidentify run writes: one row per source, no real identifiers.

`ManifestRow` (from `dicom_deidentifier.models`) is the row; `write_manifest` writes every
row to `DIR/manifest.csv` and `DIR/manifest.json`. Columns are the redacted source key, the
output path relative to `DIR`, the pseudonymous patient ID and study UID, the status, the
finding codes (codes only, never values), and the profile and tool versions.

The manifest never carries a real ID, name, date or signed-URL query string, and no table
mapping real IDs to pseudonyms exists anywhere: the HMAC key is the only way from one to the
other, which is why it is not written here either.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from dicom_deidentifier.models import ManifestRow

CSV_NAME = "manifest.csv"
COLUMNS = (
    "source_key",
    "output_rel",
    "pseudo_patient_id",
    "pseudo_study_uid",
    "status",
    "finding_codes",
    "profile_version",
    "tool_version",
)


def write_manifest(out_dir: Path, rows: list[ManifestRow]) -> tuple[Path, Path]:
    """Write `rows` to `out_dir`/manifest.csv and manifest.json; returns both paths.

    `output_rel` values are stored as given, which callers keep relative to `out_dir`; a row
    with no file written stores an empty string rather than a path that does not exist.
    """
    csv_path = out_dir / CSV_NAME
    json_path = out_dir / "manifest.json"
    out_dir.mkdir(parents=True, exist_ok=True)

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow(
                [
                    row.source_key,
                    row.output_rel or "",
                    row.pseudo_patient_id or "",
                    row.pseudo_study_uid or "",
                    row.status,
                    ";".join(row.finding_codes),
                    row.profile_version,
                    row.tool_version,
                ]
            )

    payload = {
        "rows": [row.to_dict() for row in rows],
    }
    json_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return csv_path, json_path
