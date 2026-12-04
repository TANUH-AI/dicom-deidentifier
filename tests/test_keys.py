"""Tests for key loading: file, environment variable, and the refusal without either."""

from __future__ import annotations

from pathlib import Path

import pytest

from dicom_deidentifier.keys import KEY_ENV, MissingKey, load_key


def test_key_from_file(tmp_path: Path):
    key_file = tmp_path / "key.bin"
    key_file.write_bytes(b"  material-with-trailing-newline\n")
    assert load_key(str(key_file)) == b"material-with-trailing-newline"


def test_key_from_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(KEY_ENV, "env-material")
    assert load_key(None) == b"env-material"


def test_missing_and_empty_keys_refuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    with pytest.raises(MissingKey):
        load_key(None)

    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"   \n")
    with pytest.raises(MissingKey):
        load_key(str(empty))

    with pytest.raises(MissingKey):
        load_key(str(tmp_path / "not-there.bin"))
