"""Adversarial deterministic tests for Banco de Portugal (bdp) and Banco de España (bde)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import SeriesID
from centralbank_data.providers.bde import parse_bde_csv_series, parse_bde_date
from centralbank_data.providers.bdp import parse_bpstat_jsonstat
from centralbank_data.service import CentralBankService
from centralbank_data.transport import HttpResponse


def test_bde_spanish_dates_iso8859_15_missing_tokens_and_stop_markers() -> None:
    """Verify ENE/ABR/AGO/DIC parsing, ISO-8859-15 € decoding, .../_ missing tokens, and FUENTE stop."""
    # Monthly vs quarterly disambiguation using FRECUENCIA
    p_m, d_m = parse_bde_date("ENE 2026", "M") or ("", datetime.date(1900, 1, 1))
    assert (p_m, d_m) == ("2026-01", datetime.date(2026, 1, 31))
    p_q, d_q = parse_bde_date("MAR 2026", "Q") or ("", datetime.date(1900, 1, 1))
    assert (p_q, d_q) == ("2026-Q1", datetime.date(2026, 3, 31))
    p_q4, d_q4 = parse_bde_date("DIC 2025", "Q") or ("", datetime.date(1900, 1, 1))
    assert (p_q4, d_q4) == ("2025-Q4", datetime.date(2025, 12, 31))

    # Build an ISO-8859-15 CSV containing €STR, ENE/ABR/AGO/DIC, _ and ... tokens, and FUENTE/NOTAS
    csv_text = (
        '"CÓDIGO DE LA SERIE",D_DNBAA572,D_G0B1F0ZP\n'
        '"NÚMERO SECUENCIAL",1,2\n'
        '"ALIAS DE LA SERIE","TI_1_7.1","TI_1_3.11"\n'
        '"DESCRIPCIÓN DE LA SERIE","Tipos de interés. UEM. €STR. 1 día","Bonos 10 años"\n'
        '"DESCRIPCIÓN DE LAS UNIDADES","Porcentaje","Porcentaje"\n'
        '"FRECUENCIA","DIARIA","DIARIA"\n'
        '"15 ENE 2026",2.40,3.10\n'
        '"10 ABR 2026","_",3.25\n'
        '"20 AGO 2026","...",3.45\n'
        '"18 DIC 2026",2.50,3.854\n'
        '"FUENTE","BCE","BME"\n'
        '"NOTAS","01 ENE 2099","99.99"\n'
    )
    raw = csv_text.encode("iso-8859-15")

    s_estr = parse_bde_csv_series(
        raw,
        series_id=SeriesID("bde", "ti_1_7", "D_DNBAA572"),
        curated_title=None,
        source_url="https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_7.csv",
        last_updated=None,
        fetched_at="2026-11-30T00:00:00+00:00",
    )
    assert "€STR" in s_estr.title
    assert [(o.period, o.value) for o in s_estr.observations] == [
        ("2026-01-15", 2.40),
        ("2026-12-18", 2.50),
    ]

    s_10y = parse_bde_csv_series(
        raw,
        series_id=SeriesID("bde", "ti_1_3", "D_G0B1F0ZP"),
        curated_title="Spain 10-year Government Bond Yield (daily)",
        source_url="https://www.bde.es/webbe/es/estadisticas/compartido/datos/csv/ti_1_3.csv",
        last_updated=None,
        fetched_at="2026-11-30T00:00:00+00:00",
    )
    assert len(s_10y.observations) == 4
    assert s_10y.observations[-1].period == "2026-12-18"
    assert s_10y.observations[-1].value == 3.854


def test_bdp_jsonstat_and_service_flows(tmp_path: Path) -> None:
    """Verify BdP 63-domain filtering, domain mismatch rejection, JSON-stat parsing, and BdE catalog."""
    domains_json = json.dumps(
        [
            {"id": 11, "label": "Parent empty", "has_series": False},
            {
                "id": 26,
                "label": "Secondary market",
                "description": "Portuguese yields",
                "has_series": True,
            },
        ]
    ).encode()
    series_meta_json = json.dumps(
        [
            {
                "id": 12099459,
                "label": "Yield on Treasury bonds 10 years",
                "obs_updated_at": "2026-11-23T17:00:00Z",
                "dataset_id": "ds-uuid-26",
                "domain_ids": [26],
            }
        ]
    ).encode()
    jstat_json = json.dumps(
        {
            "version": "2.0",
            "id": ["40", "70", "reference_date"],
            "size": [1, 1, 3],
            "dimension": {
                "40": {"category": {"index": {"4263": 0}, "label": {"4263": "Daily"}}},
                "70": {"category": {"index": {"3327": 0}, "label": {"3327": "Percentage"}}},
                "reference_date": {
                    "category": {
                        "index": ["2019-07-25", "2026-11-19", "2026-11-20"],
                    }
                },
            },
            "value": [0.42, 3.85, 3.77],
        }
    ).encode()
    api_series_page = json.dumps(
        {
            "links": {"next": None, "previous": None},
            "data": [
                {
                    "id": 12099459,
                    "membercombination": [
                        {"member": {"title": {"EN": "Yield on TB (Treasury Bonds)"}}},
                        {"member": {"title": {"EN": "10 years"}}},
                    ],
                }
            ],
        }
    ).encode()

    bde_catalogo = (
        "Nombre de la serie ,Número secuencial,Alias de la serie,Nombre del archivo con los valores de la serie,Descripción de la serie\n"
        "D_G0B1F0ZP,1,TI_1_3.11,TI_1_3.csv,Bonos 10 años\n"
    ).encode("iso-8859-15")
    bde_ti13 = (
        '"CÓDIGO DE LA SERIE",D_G0B1F0ZP\n'
        '"NÚMERO SECUENCIAL",1\n'
        '"ALIAS DE LA SERIE","TI_1_3.11"\n'
        '"DESCRIPCIÓN DE LA SERIE","Bonos 10 años"\n'
        '"DESCRIPCIÓN DE LAS UNIDADES","Porcentaje"\n'
        '"FRECUENCIA","DIARIA"\n'
        '"26 NOV 2026",3.854\n'
        '"FUENTE","BME"\n'
    ).encode("iso-8859-15")

    class _IberianTransport:
        def close(self) -> None:
            return None

        def breaker_status(self, provider: str) -> tuple[bool, int | None]:
            return False, None

        def get(
            self,
            url: str,
            *,
            provider: str,
            allowed_hosts: frozenset[str],
            headers: dict[str, str] | None = None,
            params: dict[str, str] | None = None,
            max_bytes: int | None = None,
            allow_redirects: bool = True,
        ) -> HttpResponse:
            if "bpstat.bportugal.pt/data/v1/domains/" in url and "/datasets/" not in url:
                return HttpResponse(200, url, {}, domains_json)
            if "bpstat.bportugal.pt/data/v1/series/" in url:
                return HttpResponse(200, url, {}, series_meta_json)
            if "bpstat.bportugal.pt/data/v1/domains/26/datasets/ds-uuid-26/" in url:
                return HttpResponse(200, url, {}, jstat_json)
            if "bpstat.bportugal.pt/api/series/" in url:
                return HttpResponse(200, url, {}, api_series_page)
            if "www.bde.es" in url and url.endswith("/catalogo_ti.csv"):
                return HttpResponse(200, url, {}, bde_catalogo)
            if "www.bde.es" in url and url.endswith("/ti_1_3.csv"):
                return HttpResponse(200, url, {}, bde_ti13)
            return HttpResponse(302, url, {}, b"")

    # Direct parser check
    parsed = parse_bpstat_jsonstat(
        json.loads(jstat_json),
        series_id=SeriesID("bdp", "26", "12099459"),
        title="Portugal 10Y",
        source_url="https://bpstat.bportugal.pt/serie/12099459",
        last_updated="2026-11-23T17:00:00Z",
        fetched_at="2026-11-30T00:00:00+00:00",
    )
    assert parsed.observations[-1].value == 3.77
    assert parsed.frequency == "D"

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bdp", "bde"],
        transport=_IberianTransport(),  # type: ignore[arg-type]
    )
    try:
        # 1. BdP skips has_series=False parent domain
        n_bdp, _ = svc.sync_catalog("bdp")
        assert n_bdp == 1
        _, dims_bdp, _ = svc.describe_dataset("bdp:26", code_filter="10 years")
        assert dims_bdp[0].codes[0][0] == "12099459"

        # 2. BdP rejects wrong domain_id
        with pytest.raises(CentralBankError) as exc_info:
            svc.get_series("bdp:99:12099459")
        assert exc_info.value.code == ErrorCode.NOT_FOUND

        # 3. BdP valid fetch
        s_pt = svc.get_series("bdp:26:12099459")
        assert s_pt.observations[-1].value == 3.77

        # 4. BdE catalog sync + lowercased describe + fetch
        n_bde, _ = svc.sync_catalog("bde")
        assert n_bde == 1
        _, dims_bde, _ = svc.describe_dataset("bde:TI_1_3", code_filter="10-year")
        assert dims_bde[0].codes[0][0] == "D_G0B1F0ZP"
        s_es = svc.get_series("bde:TI_1_3:D_G0B1F0ZP")
        assert s_es.observations[-1].value == 3.854

        # 5. Canonical gov_yield_10y includes both bdp and bde
        cmp = svc.compare_indicators("gov_yield_10y")
        by_prov = {e.provider: e.as_of_value for e in cmp.entries}
        assert by_prov == {"bdp": 3.77, "bde": 3.854}
    finally:
        svc.close()
