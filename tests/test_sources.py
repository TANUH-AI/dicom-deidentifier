"""Tests for source resolution and fetching, ported from PR 2 and kept synthetic."""

from __future__ import annotations

from pathlib import Path

import httpx2 as httpx
import pytest

from dicom_deidentifier.sources import (
    DicomSource,
    DicomSourceRefused,
    fetch_dicom,
    resolve_sources,
)
from tests.synth import make_dicom_bytes


def test_resolve_sources_enforces_allowed_prefixes_and_redacts_query():
    allowed = ("https://bucket.s3.ap-south-1.amazonaws.com/studies/",)
    good = "https://bucket.s3.ap-south-1.amazonaws.com/studies/a.dcm?X-Amz-Signature=topsecret"
    sources = resolve_sources([good], allowed_prefixes=allowed)
    assert len(sources) == 1
    assert sources[0].key == "https://bucket.s3.ap-south-1.amazonaws.com/studies/a.dcm"
    assert "topsecret" not in sources[0].key

    bad = "https://evil.example.com/a.dcm?X-Amz-Signature=topsecret"
    with pytest.raises(DicomSourceRefused) as exc_info:
        resolve_sources([bad], allowed_prefixes=allowed)
    assert "topsecret" not in str(exc_info.value)


def test_prefix_hardening():
    allowed = ("https://ex.com/studies/",)
    # A prefix must itself end in '/'.
    with pytest.raises(DicomSourceRefused):
        resolve_sources(
            ["https://ex.com/studies/x.dcm"], allowed_prefixes=("https://ex.com/studies",)
        )
    # Traversal, raw and percent-encoded, is refused.
    with pytest.raises(DicomSourceRefused):
        resolve_sources(["https://ex.com/studies/../secret.dcm"], allowed_prefixes=allowed)
    with pytest.raises(DicomSourceRefused):
        resolve_sources(["https://ex.com/studies/%2e%2e/secret.dcm"], allowed_prefixes=allowed)
    # User info is refused; scheme and host compare case-insensitively.
    with pytest.raises(DicomSourceRefused):
        resolve_sources(["https://user:pw@ex.com/studies/a.dcm"], allowed_prefixes=allowed)
    assert len(resolve_sources(["HTTPS://EX.COM/studies/a.dcm"], allowed_prefixes=allowed)) == 1


def test_resolve_sources_discovers_dcm_and_dicm_magic(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.dcm").write_bytes(b"x")
    (tmp_path / "a.dcm").write_bytes(b"y")
    (tmp_path / "ignore.jpg").write_bytes(b"z")
    no_ext = tmp_path / "IM0001"
    no_ext.write_bytes(make_dicom_bytes())
    uid_named = tmp_path / "1.2.840.10008.1"
    uid_named.write_bytes(make_dicom_bytes())

    names = {Path(s.raw).name for s in resolve_sources([str(tmp_path)])}
    assert {"a.dcm", "b.dcm", "IM0001", "1.2.840.10008.1"}.issubset(names)
    assert "ignore.jpg" not in names


def test_lists_cycles_headers_and_relative_entries(tmp_path: Path, monkeypatch):
    no_ext = tmp_path / "IM0001"
    no_ext.write_bytes(make_dicom_bytes())
    uid_named = tmp_path / "1.2.840.10008.1"
    uid_named.write_bytes(make_dicom_bytes())

    # Self-referential .txt raises instead of looping.
    loop = tmp_path / "loop.txt"
    loop.write_text(str(loop) + "\n", encoding="utf-8")
    with pytest.raises(DicomSourceRefused, match="Cycle"):
        resolve_sources([str(loop)])

    # A CSV with a recognised column skips its header.
    csv_list = tmp_path / "list.csv"
    csv_list.write_text("dicom_url\nIM0001\n", encoding="utf-8")
    assert [Path(s.raw).name for s in resolve_sources([str(csv_list)])] == ["IM0001"]

    # One with no recognised column skips its header only when it is not a real source.
    odd_csv = tmp_path / "odd.csv"
    odd_csv.write_text("some_header\nIM0001\n", encoding="utf-8")
    assert [Path(s.raw).name for s in resolve_sources([str(odd_csv)])] == ["IM0001"]

    # A headerless CSV of relative paths keeps its first row, run from any directory.
    relative = tmp_path / "relative.csv"
    relative.write_text("IM0001\n1.2.840.10008.1\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path.parent)
    assert [Path(s.raw).name for s in resolve_sources([str(relative)])] == [
        "IM0001",
        "1.2.840.10008.1",
    ]


def test_fetch_dicom_blocks_redirects_and_respects_max_bytes():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect.dcm":
            return httpx.Response(302, headers={"Location": "https://other.example/x.dcm"})
        if request.url.path == "/big.dcm":
            return httpx.Response(200, content=b"0" * 100)
        return httpx.Response(200, content=b"fine")

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport, follow_redirects=False) as client:
        r_redir = fetch_dicom(
            DicomSource("url", "https://ex/redirect.dcm", "https://ex/redirect.dcm"),
            client=client,
        )
        assert r_redir.data is None
        assert r_redir.error is not None and "redirect" in r_redir.error

        r_big = fetch_dicom(
            DicomSource("url", "https://ex/big.dcm", "https://ex/big.dcm"),
            client=client,
            max_bytes=50,
        )
        assert r_big.data is None
        assert r_big.error is not None and "larger than" in r_big.error

        r_ok = fetch_dicom(
            DicomSource("url", "https://ex/ok.dcm", "https://ex/ok.dcm"), client=client
        )
        assert r_ok.data is not None and r_ok.error is None


def test_fetch_dicom_reads_local_files(tmp_path: Path):
    dcm = tmp_path / "local.dcm"
    dcm.write_bytes(make_dicom_bytes())
    fetched = fetch_dicom(DicomSource("file", str(dcm), str(dcm)))
    assert fetched.data is not None and fetched.error is None
