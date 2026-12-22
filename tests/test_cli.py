"""CLI tests: exit codes (0/2/1), stdout vs stderr split, and --format csv golden."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from centralbank_data.cli.main import main
from centralbank_data.service import CentralBankService
from tests.conftest import fixture_clock, make_ecb_fake_transport


@pytest.mark.surface("cli:providers")
def test_cli_providers_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    rc = main(["providers", "--format", "json"], service=svc)
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.err == ""
    data = json.loads(cap.out)
    assert "ecb" in {p["provider"] for p in data}


@pytest.mark.surface("cli:search")
def test_cli_search(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    rc = main(["search", "HICP", "--format", "json"], service=svc)
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.err == ""
    hits = json.loads(cap.out)
    assert any(h["id"] == "ecb:HICP:M.U2.N.000000.4D0.ANR" for h in hits)


@pytest.mark.surface("cli:describe")
def test_cli_describe(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    rc = main(["describe", "ecb:EXR", "--format", "json"], service=svc)
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.err == ""
    data = json.loads(cap.out)
    assert data["dataset"]["dataset_id"] == "EXR"


@pytest.mark.surface("cli:fetch")
def test_cli_fetch_csv_golden_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    svc = CentralBankService(
        cache_dir=tmp_path, transport=make_ecb_fake_transport(), clock=fixture_clock
    )
    rc = main(["fetch", "ecb:EXR:D.USD.EUR.SP00.A", "--format", "csv"], service=svc)
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.err == ""
    expected = (
        "series_id,period,date,value,status\n"
        "ecb:EXR:D.USD.EUR.SP00.A,2026-11-25,2026-11-25,1.0935,A\n"
        "ecb:EXR:D.USD.EUR.SP00.A,2026-11-26,2026-11-26,1.0975,A\n"
        "ecb:EXR:D.USD.EUR.SP00.A,2026-11-27,2026-11-27,1.0957,H\n"
    )
    assert cap.out == expected

    # Invalid wildcard -> exit 2, diagnostic on stderr, empty stdout
    rc_bad = main(["fetch", "ecb:EXR:D..EUR.SP00.A"], service=svc)
    cap_bad = capsys.readouterr()
    assert rc_bad == 2
    assert cap_bad.out == ""
    assert "invalid_argument" in cap_bad.err

    # Upstream 404 -> exit 1, diagnostic on stderr, empty stdout
    rc_nf = main(["fetch", "ecb:EXR:D.ZZZ.EUR.SP00.A"], service=svc)
    cap_nf = capsys.readouterr()
    assert rc_nf == 1
    assert cap_nf.out == ""
    assert "not_found" in cap_nf.err


@pytest.mark.surface("cli:sync-catalog")
def test_cli_sync_catalog(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    rc = main(["sync-catalog", "--provider", "ecb"], service=svc)
    cap = capsys.readouterr()
    assert rc == 0
    assert cap.err == ""
    data = json.loads(cap.out)
    assert data["provider"] == "ecb"
    assert data["datasets"] == 3
