"""Loading the HMAC key pseudonyms and date shifts derive from.

`load_key` reads the key from the file `--key-file` names, or from the `DICOM_DEID_KEY`
environment variable, and refuses an empty or unreadable one by raising `MissingKey`, which
the CLI answers by printing one line and exiting 1 before any file is read.

The key never comes from the repository or a command-line argument value, because both end up
in shells and logs; a path names a file held outside both.
"""

from __future__ import annotations

import os
from pathlib import Path

KEY_ENV = "DICOM_DEID_KEY"


class MissingKey(Exception):
    """No key was given, or the one given is empty. Names neither key material nor its file."""


def load_key(key_file: str | None) -> bytes:
    """The raw key bytes for `key_file` or `DICOM_DEID_KEY`; raises `MissingKey` without either.

    Surrounding whitespace is stripped, because a trailing newline in a key file is the usual
    way a pasted key goes wrong.
    """
    if key_file is not None:
        try:
            material = Path(key_file).read_bytes()
        except OSError as error:
            raise MissingKey(f"could not read the key file: {error.strerror or error}") from error
    else:
        material = os.environ.get(KEY_ENV, "").encode()
    material = material.strip()
    if not material:
        raise MissingKey(
            f"no key: pass --key-file or set {KEY_ENV}; the key is required and never optional"
        )
    return material
