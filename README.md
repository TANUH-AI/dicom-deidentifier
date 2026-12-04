# dicom-deidentifier

De-identification for training data: DICOM first. A Python library and CLI that prepares
de-identified copies of clinical files for model training under one explicit, versioned
profile (`dicom-v1`), so every dataset an organisation releases is made the same way —
and can be verified after the fact.

Fail-closed throughout: any tag the profile does not allow is removed, anything that cannot
be decoded or checked never reaches the output folder, and no key, tag value, OCR text,
patient ID or signed-URL query string is ever written to a log, an exception, a finding or
the manifest.

## What it does

- **`dicom-deid dicom check <sources...>`** — audits already-de-identified files against the
  profile (disallowed tags, private tags, sequences, non-pseudonymous IDs, unremapped UIDs,
  unshifted dates, surviving times, uncapped ages). `--check-pixels` adds OCR for burned-in
  text.
- **`dicom-deid dicom deidentify <sources...> --out DIR --key-file PATH`** — de-identifies
  each file into `DIR` and writes `DIR/manifest.csv` + `DIR/manifest.json`. With
  `--check-pixels`, files whose pixels carry non-marker text, cannot be decoded, or declare
  `BurnedInAnnotation=YES` are written to `DIR/_review/` with status `needs_review`; without
  it, every passing file is marked `pixels_unchecked`.

Sources may be local files, directories (scanned for `.dcm`/`.dicom` and `DICM`-magic
files), `.txt`/`.csv` lists, or HTTPS URLs. URLs are downloaded only under an
`--allow-prefix` prefix, redirects are never followed, and every reported key strips user
info, query string and fragment.

Exit status is 0 when every file passed (`ok`, or `pixels_unchecked` without
`--check-pixels`), 1 otherwise.

## Install

```bash
uv venv --python 3.12
uv pip install -e .                # core: header de-identification (pydicom + gdcm)
uv pip install -e ".[ocr]"         # + pixel OCR (rapidocr)
uv pip install -e ".[remote]"      # + downloading sources over HTTP (httpx2)
uv pip install -e ".[dev]"         # + test and lint tools
```

`python-gdcm` (BSD) decodes JPEG Lossless and JPEG 2000 pixel data; OCR needs it to see
compressed images at all. The core stays importable in environments that pin `numpy<2` or
where another package owns the `httpx` name, which is why OCR, remote fetching and their
dependencies sit behind extras.

## The profile (`dicom-v1`)

- **Allow-list.** Only tags on `KEEP_AS_IS` survive unchanged. Everything else on the main
  dataset is removed; every private tag is removed; every sequence is dropped whole.
- **Pseudonyms.** `PatientID` and `PatientName` become `P-` + HMAC-SHA256(key, patient ID)
  truncated to 16 hex characters.
- **UIDs.** `StudyInstanceUID`, `SeriesInstanceUID`, `SOPInstanceUID`, `FrameOfReferenceUID`,
  `DeviceUID` and `MediaStorageSOPInstanceUID` remap deterministically to the `2.25.` UUID
  form, so studies and series still group.
- **Dates.** Every profile date tag shifts by one per-patient offset in ±182 days, derived
  from (key, pseudo patient ID), so intervals survive. Time-of-day is removed everywhere: it
  works as a linkage key.
- **Age cap.** `PatientAge` above 85 years becomes `085Y` (aggregate the oldest band).
- **Type 2 tags.** `PatientName`, `PatientID`, `PatientSex` and `StudyID` stay present
  (pseudonymous or empty) so the file remains conformant.

Adding or changing anything here is a profile-version bump, never a silent change: every
manifest row carries the profile version it was made under.

## Key setup

The HMAC key comes from `--key-file PATH` or the `DICOM_DEID_KEY` environment variable —
never from the repository or a CLI value. With no key, `deidentify` refuses to start. The
same key and scheme link one patient's files across runs and across systems that share the
profile; losing the key breaks that link permanently, and no real-to-pseudo table exists
anywhere — the key is the only way from one to the other.

## Manifest

One row per source: redacted `source_key`, `output_rel` (relative to the output directory),
`pseudo_patient_id`, `pseudo_study_uid`, `status` (`ok` / `needs_review` / `failed` /
`pixels_unchecked`), `finding_codes` (codes only, never values), `profile_version`
(`dicom-v1`) and `tool_version`.

## Open decisions for any deployment

These are deliberately left to whoever owns the data:

- **Key custody.** Who holds the HMAC key, and where. If de-identified data must link to
  labels or records held elsewhere, both sides need the same key and scheme.
- **Ethics and consent.** The data owner must confirm that training on de-identified copies
  is allowed and that the applicable consents cover model training.
- **Tags the model needs.** The profile keeps view, laterality and pixel geometry, but not
  scanner make and model. Models often need those to handle scanner differences — add them
  deliberately, with a profile-version bump.
- **Owner.** Whoever carries the risk if PHI leaks is the natural owner of both the key and
  the profile.

## Development

```bash
.venv/bin/ruff check src tests && .venv/bin/ruff format --check src tests
.venv/bin/mypy
.venv/bin/pytest            # add -m slow_ocr for the real-OCR test
```

CI (`.github/workflows/check.yml`) runs the same on every push and pull request. All test
DICOMs are built in code with `pydicom` from fabricated values; real patient data is never
committed.

## License

Apache-2.0. See [LICENSE](LICENSE).
