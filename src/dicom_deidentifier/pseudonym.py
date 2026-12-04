"""Pseudonymous identifiers, UID remapping and per-patient date shifting.

`pseudo_patient_id`, `pseudo_study_id` and `pseudo_uid` map a real identifier to a stable
pseudonym or valid 2.25 UID; `date_shift_days` gives one patient's constant date offset. All
are HMAC-SHA256 over the input keyed by the deployment key, in the data lake's format
(``P-``/``S-`` plus 16 hex characters, ``2.25.<decimal>``), so a patient's files link the same
way here as they do in the lake under the same key.

No mapping back exists anywhere: the key is the only way from a real ID to a pseudonym, which
is why it is never stored with the data it protects.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import date, timedelta

PSEUDO_PATIENT_RE = re.compile(r"^P-[0-9a-f]{16}$")
PSEUDO_STUDY_RE = re.compile(r"^S-[0-9a-f]{16}$")
PSEUDO_UID_RE = re.compile(r"^2\.25\.\d{1,39}$")


def _hmac_hex(key: bytes, value: str) -> str:
    return hmac.new(key, value.strip().lower().encode(), hashlib.sha256).hexdigest()


def pseudo_patient_id(key: bytes, source_patient_ref: str) -> str:
    digest = _hmac_hex(key, f"patient:{source_patient_ref}")
    return "P-" + digest[:16]


def pseudo_study_id(key: bytes, source_study_ref: str) -> str:
    digest = _hmac_hex(key, f"study:{source_study_ref}")
    return "S-" + digest[:16]


def pseudo_uid(key: bytes, source_uid: str) -> str:
    """A deterministic, valid DICOM UID (the 2.25 UUID form) for `source_uid`."""
    digest = _hmac_hex(key, f"uid:{source_uid}")
    return "2.25." + str(int(digest[:32], 16))


def date_shift_days(key: bytes, patient_pseudo_id: str) -> int:
    """The patient's constant date offset, within [-182, +182] days.

    Every date of one patient moves by the same offset, so intervals between their dates
    survive; the offset itself comes from the key, so it is stable across runs.
    """
    digest = _hmac_hex(key, f"shift:{patient_pseudo_id}")
    return int(digest[:8], 16) % 365 - 182


def shift_date(day: date, key: bytes, patient_pseudo_id: str) -> date:
    return day + timedelta(days=date_shift_days(key, patient_pseudo_id))
