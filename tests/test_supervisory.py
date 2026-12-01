"""Comprehensive offline tests for Tier 1 bank-level supervisory panel (`centralbank_data.supervisory`)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client

from centralbank_data.cli.main import main as cli_main
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.mcp.server import create_mcp_server
from centralbank_data.service import CentralBankService
from centralbank_data.supervisory.manifest import load_supervisory_manifest, load_supervisory_units
from centralbank_data.supervisory.xlsx import iter_xlsx_rows
from centralbank_data.transport import Transport


def _col_letter(idx: int) -> str:
    """Convert 0-based column index to Excel letters."""
    res = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        res = chr(ord("A") + rem) + res
    return res


def _build_xlsx(
    sheets: dict[str, list[dict[int, str]]],
    *,
    raw_sheet_xml: dict[str, str] | None = None,
) -> bytes:
    """Build a minimal OOXML .xlsx zip in memory with sparse cell refs and sharedStrings."""
    shared_strings: list[str] = []
    ss_index: dict[str, int] = {}

    def _intern(text: str) -> int:
        if text not in ss_index:
            ss_index[text] = len(shared_strings)
            shared_strings.append(text)
        return ss_index[text]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        sheet_names = list(sheets.keys())
        wb_sheets_xml: list[str] = []
        rels_xml: list[str] = []
        for idx, name in enumerate(sheet_names, start=1):
            rid = f"rId{idx}"
            target = f"worksheets/sheet{idx}.xml"
            wb_sheets_xml.append(f'<sheet name="{name}" sheetId="{idx}" r:id="{rid}"/>')
            rels_xml.append(
                f'<Relationship Id="{rid}" '
                f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="{target}"/>'
            )

            if raw_sheet_xml and name in raw_sheet_xml:
                zf.writestr(f"xl/{target}", raw_sheet_xml[name].encode("utf-8"))
                continue

            row_chunks: list[str] = []
            for r_idx, row_dict in enumerate(sheets[name], start=1):
                cells_xml: list[str] = []
                for c_idx in sorted(row_dict.keys()):
                    val = row_dict[c_idx]
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    si = _intern(val)
                    cells_xml.append(f'<c r="{ref}" t="s"><v>{si}</v></c>')
                row_chunks.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"<sheetData>{''.join(row_chunks)}</sheetData>"
                "</worksheet>"
            )
            zf.writestr(f"xl/{target}", sheet_xml.encode("utf-8"))

        wb_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{''.join(wb_sheets_xml)}</sheets>"
            "</workbook>"
        )
        zf.writestr("xl/workbook.xml", wb_xml.encode("utf-8"))

        wb_rels = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(rels_xml)}"
            "</Relationships>"
        )
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels.encode("utf-8"))

        def _xml_escape(s: str) -> str:
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        ss_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + "".join(f"<si><t>{_xml_escape(s)}</t></si>" for s in shared_strings)
            + "</sst>"
        )
        zf.writestr("xl/sharedStrings.xml", ss_xml.encode("utf-8"))
    return buf.getvalue()


def _make_fixtures() -> dict[str, bytes]:
    """Build realistic minimal fixtures for TE2025, ST2025, SSM2025, and SSM2023."""
    manifest = load_supervisory_manifest()

    # TE2025 TR_Metadata.xlsx (includes sparse cells + malformed 'Other banks' sheet to prove skip)
    te25_meta = _build_xlsx(
        {
            "Banks": [
                {
                    0: "LEI_Code",
                    1: "Name",
                    2: "Country",
                    3: "NSA",
                    8: "LEI_Code_TE24",  # Sparse column I (index 8) after skipped empty cols!
                },
                {
                    0: "213800DBQIB6VBNU5C64",
                    1: "Alpha Bank S.A.",
                    2: "GR",
                    3: "Bank of Greece",
                    8: "5299009N55YRQC69CN08",  # Historical LEI bridging ST25 <-> TE25
                },
                {
                    0: "PSNL19R2RXX5U3QWHI44",
                    1: "Mediobanca - Banca di Credito Finanziario S.p.A.",
                    2: "IT",
                    3: "Banca d'Italia",
                },
                {
                    0: "AT0000000000043000VB",  # Pseudo-LEI
                    1: "Volksbanken-Verbund",
                    2: "AT",
                    3: "FMA",
                },
                {
                    0: "XXXXXXXXXXXXXXXXXXXX",  # EU/EEA aggregate
                    1: "EU/EEA Aggregate",
                    2: "EU",
                    3: "EBA",
                },
            ],
            "Other banks": [],
        },
        raw_sheet_xml={
            # Intentionally broken XML: if 'Other banks' is ever parsed, XML parser raises!
            "Other banks": "<not-valid-xml<<><",
        },
    )

    # TE2025 SDD.xlsx (uses DERIVED_TEMPLATE + tests adversarial labels for unit map)
    te25_sdd = _build_xlsx(
        {
            "Items": [
                {
                    0: "Item",
                    1: "DERIVED_TEMPLATE",
                    2: "Category",
                    3: "Label",
                    4: "Item_TE24",
                },
                {
                    0: "2520140",
                    1: "Capital",
                    2: "Ratios",
                    3: "CET1 capital ratio (transitional)",
                    4: "2420140",
                },
                {
                    0: "2521215",
                    1: "Credit risk",
                    2: "Loans",
                    3: "Total gross carrying amount of loans and advances",
                    4: "2421215",
                },
                {
                    0: "2520215",
                    1: "Capital",
                    2: "Own funds",
                    3: "Own funds deduction percentage/ratio threshold amount",
                    4: "2420215",
                },
                {
                    0: "2520903",
                    1: "P&L",
                    2: "Income",
                    3: "Net interest income (ratio of total operating income memo)",
                    4: "2420903",
                },
                {
                    0: "2520331",
                    1: "Market risk",
                    2: "REA",
                    3: "Market risk exposure amount",
                    4: "2420331",
                },
            ],
            "Portfolio": [
                {0: "Code", 1: "Label"},
                {0: "1", 1: "Standardised Approach (SA)"},
                {0: "5", 1: "Internal Models Approach (IMA)"},
            ],
        }
    )

    # TE2025 tr_oth.csv:
    # - 2521215 has total (0,0,0,0) + nested breakdown (exposure=1, assets_stages=2)
    # - Mediobanca has June FYE (n_quarters=2, fin_year_end=6)
    # - CRR3 pre-floor blank amount ("") vs explicit 0.0
    # - Pseudo-LEI AT0000000000043000VB + aggregate XXXXXXXXXXXXXXXXXXXX
    te25_oth = (
        b"LEI_Code,Country,Period,Item,Assets_FV,Assets_Stages,Exposure,Financial_instruments,"
        b"Amount,N_quarters,Fin_year_end\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2520140,0,0,0,0,0.177,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2521215,0,0,0,0,42000.0,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2521215,0,2,1,0,15000.0,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2520215,0,0,0,0,,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202412,2520215,0,0,0,0,0.0,4,12\n"
        b"PSNL19R2RXX5U3QWHI44,IT,202412,2520903,0,0,0,0,980.5,2,6\n"
        b"AT0000000000043000VB,AT,202506,2520140,0,0,0,0,0.162,2,12\n"
        b"XXXXXXXXXXXXXXXXXXXX,EU,202506,2520140,0,0,0,0,0.161,2,12\n"
    )

    # TE2025 tr_mrk.csv:
    # - No Portfolio=0 row! Portfolio IN (1, 5) with MKT_Modprod=0, Mkt_risk=0 + detailed breakdown
    te25_mrk = (
        b"LEI_Code,Country,Period,Item,Portfolio,MKT_Modprod,Mkt_risk,Amount,N_quarters,Fin_year_end\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2520331,1,0,0,120.5,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2520331,5,0,0,45.0,2,12\n"
        b"213800DBQIB6VBNU5C64,GR,202506,2520331,1,2,3,30.0,2,12\n"
    )

    # ST2025 Metadata_TR.xlsx (uses OLD Alpha Bank LEI 5299009N55YRQC69CN08)
    st25_meta = _build_xlsx(
        {
            "Banks": [
                {0: "LEI_Code", 1: "Name", 2: "Country", 3: "NSA"},
                {
                    0: "5299009N55YRQC69CN08",
                    1: "Alpha Services and Holdings S.A.",
                    2: "GR",
                    3: "BoG",
                },
            ]
        }
    )

    # ST2025 Data_Dictionary.xlsx
    st25_dict = _build_xlsx(
        {
            "Items": [
                {0: "Item", 1: "Template", 2: "Category", 3: "Label"},
                {0: "2537061", 1: "Capital", 2: "Ratios", 3: "CET1 capital ratio (transitional)"},
                {0: "2537077", 1: "Summary", 2: "Ratios", 3: "Leverage ratio fully loaded"},
                {0: "2531017", 1: "Summary", 2: "Flags", 3: "NII floor/cap applicability"},
            ]
        }
    )

    # ST2025 TRA_OTH.csv:
    # - Scenario 1 (actual) vs 11 (restated) at 202412
    # - Scenario 2 (baseline) & 3 (adverse) at 202712
    # - Fact_char for 2531017
    st25_oth = (
        b"LEI_Code,Country,Period,Item,Scenario,Amount,Fact_char\n"
        b"5299009N55YRQC69CN08,GR,202412,2537061,1,0.163,\n"
        b"5299009N55YRQC69CN08,GR,202412,2537061,11,0.158,\n"
        b"5299009N55YRQC69CN08,GR,202712,2537061,2,0.175,\n"
        b"5299009N55YRQC69CN08,GR,202712,2537061,3,0.119,\n"
        b"5299009N55YRQC69CN08,GR,202412,2531017,1,,Yes (static and dynamic)\n"
    )

    # SSM2025 results xlsx (contains zero-width space \u200b and NBSP \u00a0 in bank name)
    ssm25_xlsx = _build_xlsx(
        {
            "Results": [
                {
                    0: "Bank name",
                    1: "Sample",
                    2: "Max CET1 depletion (FL)",
                    3: "Min CET1 (FL)",
                    4: "CET1 ratio start",
                    5: "Delta LLP pp",
                },
                {
                    0: "Alpha\u200b Bank\u00a0S.A.",
                    1: "EBA sample",
                    2: "300 to 599 bps",
                    3: "11% to 13.99%",
                    4: "0.163",
                    5: "-2.4",  # 2025 pnl_impact sign convention
                },
            ]
        }
    )

    # SSM2023 results xlsx (loss_magnitude sign convention)
    ssm23_xlsx = _build_xlsx(
        {
            "Results": [
                {
                    0: "Bank name",
                    1: "Sample",
                    2: "Max CET1 depletion (FL)",
                    3: "Min CET1 (FL)",
                    4: "CET1 ratio start",
                    5: "Delta LLP pp",
                },
                {
                    0: "Alpha Bank S.A.",
                    1: "EBA sample",
                    2: "300 to 599 bps",
                    3: "8% to 10.99%",
                    4: "0.119",
                    5: "3.1",  # 2023 loss_magnitude sign convention
                },
            ]
        }
    )

    url_map: dict[str, bytes] = {}
    te25_files = {f.kind: f.url for f in manifest.exercises["TE2025"].files}
    url_map[te25_files["metadata"]] = te25_meta
    url_map[te25_files["sdd"]] = te25_sdd
    url_map[te25_files["tr_oth"]] = te25_oth
    url_map[te25_files["tr_mrk"]] = te25_mrk

    st25_files = {f.kind: f.url for f in manifest.exercises["ST2025"].files}
    url_map[st25_files["metadata"]] = st25_meta
    url_map[st25_files["dictionary"]] = st25_dict
    url_map[st25_files["tra_oth"]] = st25_oth

    url_map[manifest.exercises["SSM2025"].files[0].url] = ssm25_xlsx
    url_map[manifest.exercises["SSM2023"].files[0].url] = ssm23_xlsx
    return url_map


def _make_mock_transport(url_map: dict[str, bytes]) -> Transport:
    def handler(req: httpx.Request) -> httpx.Response:
        body = url_map.get(str(req.url))
        if body is None:
            return httpx.Response(404, content=b"not found")
        return httpx.Response(200, content=body)

    return Transport(
        min_interval_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_sparse_xlsx_cell_indexing_and_sheet_allowlist() -> None:
    """Case 12: Sparse <c r='I2'> maps to col 8 and 'Other banks' is never parsed."""
    fixtures = _make_fixtures()
    manifest = load_supervisory_manifest()
    meta_url = {f.kind: f.url for f in manifest.exercises["TE2025"].files}["metadata"]
    meta_bytes = fixtures[meta_url]

    sheets = {
        name: list(row_iter) for name, row_iter in iter_xlsx_rows(meta_bytes, sheet_names=["Banks"])
    }
    rows = sheets["Banks"]
    assert len(rows[0]) == 9
    assert rows[0][8] == "LEI_Code_TE24"
    assert rows[1][0] == "213800DBQIB6VBNU5C64"
    assert rows[1][8] == "5299009N55YRQC69CN08"
    assert rows[1][4] == ""  # skipped empty columns are empty strings, never shifted!


def test_unit_map_no_regex_false_positives() -> None:
    """Case 13: Explicit unit map resolves 2520215, 2520903, 2537077, 2531017 without regex."""
    units = load_supervisory_units()
    assert units.resolve("2520215", template="Capital") == "eur_mn"
    assert units.resolve("2520903", template="P&L") == "eur_mn"
    assert units.resolve("2537077", template="Summary") == "ratio"
    assert units.resolve("2531017", template="Summary") == "code"
    assert units.resolve("2520140", template="Capital") == "ratio"
    assert units.resolve("2420140", template="Capital") == "ratio"
    assert units.resolve("2320140", template="Capital") == "ratio"
    assert units.resolve("2537061", template="Capital") == "ratio"
    assert units.resolve("2337061", template="Capital") == "ratio"
    assert units.resolve("9999999", template="UnmappedTemplate") == "unknown"


@pytest.mark.surface("sdk:SupervisoryService.sync")
@pytest.mark.surface("sdk:SupervisoryService.status")
@pytest.mark.surface("sdk:SupervisoryService.search_banks")
@pytest.mark.surface("sdk:SupervisoryService.list_metrics")
@pytest.mark.surface("sdk:SupervisoryService.get_facts")
def test_supervisory_end_to_end_semantic_edge_cases(tmp_path: Path) -> None:
    """Covers Cases 1-11 across TE2025, ST2025, SSM2025, and SSM2023 offline via MockTransport."""
    fixtures = _make_fixtures()
    transport = _make_mock_transport(fixtures)
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=transport)
    sup = svc.supervisory

    # Case 11: Unsynced exercise returns synced=False cleanly (not an error)
    unsynced = sup.get_facts("transparency", exercise="TE2025")
    assert unsynced.synced is False
    assert unsynced.returned == 0
    assert unsynced.rows == ()

    # SHA-256 verification catches digest mismatch when verify_sha256=True
    with pytest.raises(CentralBankError) as sha_err:
        sup.sync(["TE2025"], verify_sha256=True)
    assert sha_err.value.code == ErrorCode.INTERNAL_ERROR
    assert "SHA-256 mismatch" in sha_err.value.message
    # Failed staging must not leave .staging behind
    assert not (tmp_path / "supervisory.sqlite.staging").exists()

    # Sync ST2025 FIRST, then TE2025, SSM2025, SSM2023 — verifies reverse-order LEI bridging!
    res = sup.sync(["ST2025", "TE2025", "SSM2025", "SSM2023"], verify_sha256=False)
    assert len(res) == 4
    assert all(not r.skipped_unchanged for r in res)
    assert (tmp_path / "supervisory.sqlite").exists()
    assert not (tmp_path / "supervisory.sqlite.staging").exists()

    # Status reports manifest vs synced exercises
    st = sup.status()
    assert "TE2025" in st.synced_exercises
    assert "ST2025" in st.synced_exercises
    assert "TE2024" in st.manifest_exercises
    assert "TE2024" not in st.synced_exercises

    # Case 11 again: synced TE2025 works, unsynced TE2024 still returns synced=False
    te24_res = sup.get_facts("transparency", exercise="TE2024")
    assert te24_res.synced is False

    # Case 1: 2521215 total vs nested breakdown (default slice returns total only, never sums)
    loans_default = sup.get_facts(
        "transparency", banks=["Alpha Bank"], metrics=["2521215"], exercise="TE2025"
    )
    assert loans_default.synced is True
    assert len(loans_default.rows) == 1
    assert loans_default.rows[0].value_num == 42000.0
    assert loans_default.rows[0].is_default_slice is True

    loans_all = sup.get_facts(
        "transparency",
        banks=["Alpha Bank"],
        metrics=["2521215"],
        exercise="TE2025",
        include_breakdowns=True,
    )
    assert len(loans_all.rows) == 2
    assert {r.value_num for r in loans_all.rows} == {42000.0, 15000.0}

    # Case 2: tr_mrk Portfolio IN (1, 5) with MKT_Modprod=0, Mkt_risk=0 (no Portfolio=0 row)
    mrk_default = sup.get_facts(
        "transparency", banks=["Alpha Bank"], metrics=["2520331"], exercise="TE2025"
    )
    assert len(mrk_default.rows) == 2
    assert {(r.dimensions or {}).get("portfolio"): r.value_num for r in mrk_default.rows} == {
        1: 120.5,
        5: 45.0,
    }
    mrk_all = sup.get_facts(
        "transparency",
        banks=["Alpha Bank"],
        metrics=["2520331"],
        exercise="TE2025",
        include_breakdowns=True,
    )
    assert len(mrk_all.rows) == 3

    # Case 3: Mediobanca June year-end P&L (n_quarters=2, fin_year_end=6 verbatim, never annualized)
    mb_pnl = sup.get_facts(
        "transparency", banks=["Mediobanca"], metrics=["2520903"], exercise="TE2025"
    )
    assert len(mb_pnl.rows) == 1
    assert mb_pnl.rows[0].value_num == 980.5
    assert mb_pnl.rows[0].n_quarters == 2
    assert mb_pnl.rows[0].fin_year_end == 6
    assert mb_pnl.rows[0].unit == "eur_mn"

    # Case 4: CRR3 pre-floor blank amount -> NULL (None), distinct from 0.0
    crr3 = sup.get_facts(
        "transparency", banks=["Alpha Bank"], metrics=["2520215"], exercise="TE2025"
    )
    by_period = {r.period: r.value_num for r in crr3.rows}
    assert by_period[202506] is None
    assert by_period[202412] == 0.0

    # Case 5: Fact_char (2531017 -> unit='code', value_text='Yes (static and dynamic)')
    st_char = sup.get_facts(
        "eba_stress_test", banks=["213800DBQIB6VBNU5C64"], metrics=["2531017"], exercise="ST2025"
    )
    assert len(st_char.rows) == 1
    assert st_char.rows[0].unit == "code"
    assert st_char.rows[0].value_num is None
    assert st_char.rows[0].value_text == "Yes (static and dynamic)"

    # Case 6: ST scenario 1 ('actual') vs 11 ('restated') at 202412
    st_202412 = sup.get_facts(
        "eba_stress_test",
        banks=["213800DBQIB6VBNU5C64"],
        metrics=["2537061"],
        periods=[202412],
        exercise="ST2025",
    )
    scen_map = {r.scenario: r.value_num for r in st_202412.rows}
    assert scen_map == {"actual": 0.163, "restated": 0.158}

    # Case 7: Alpha Bank LEI bridge (ST25 old LEI <-> TE25 new LEI resolve to ONE bank_id)
    hits_old = sup.search_banks("5299009N55YRQC69CN08")
    hits_new = sup.search_banks("213800DBQIB6VBNU5C64")
    assert len(hits_old) == 1 and len(hits_new) == 1
    assert hits_old[0].bank_id == hits_new[0].bank_id
    assert hits_new[0].canonical_lei == "213800DBQIB6VBNU5C64"
    assert "5299009N55YRQC69CN08" in hits_new[0].historical_leis

    # Case 8: Pseudo-LEI AT0000000000043000VB accepted & queryable
    at_hits = sup.search_banks("AT0000000000043000VB")
    assert len(at_hits) == 1 and at_hits[0].country == "AT"
    at_facts = sup.get_facts(
        "transparency", banks=["AT0000000000043000VB"], metrics=["2520140"], exercise="TE2025"
    )
    assert len(at_facts.rows) == 1 and at_facts.rows[0].value_num == 0.162

    # Case 9: XXXXXXXXXXXXXXXXXXXX tagged kind='aggregate' and excluded from default cross-bank queries
    assert sup.search_banks("Aggregate") == []
    agg_hits = sup.search_banks("Aggregate", include_aggregates=True)
    assert len(agg_hits) == 1 and agg_hits[0].kind == "aggregate"
    cross_bank = sup.get_facts("transparency", metrics=["2520140"], exercise="TE2025")
    assert all(r.canonical_lei != "XXXXXXXXXXXXXXXXXXXX" for r in cross_bank.rows)
    explicit_agg = sup.get_facts(
        "transparency", banks=["XXXXXXXXXXXXXXXXXXXX"], metrics=["2520140"], exercise="TE2025"
    )
    assert len(explicit_agg.rows) == 1 and explicit_agg.rows[0].value_num == 0.161

    # Case 10: ECB SSM \u200b sanitization + 2023 (loss_magnitude) vs 2025 (pnl_impact)
    ssm_rows = sup.get_facts("ssm_stress_test", banks=["Alpha Bank"])
    assert len(ssm_rows.rows) == 2
    by_ex = {r.exercise: r for r in ssm_rows.rows}
    assert "\u200b" not in by_ex["SSM2025"].bank_name
    assert "\u00a0" not in by_ex["SSM2025"].bank_name
    assert by_ex["SSM2025"].bank_name == "Alpha Bank S.A."
    assert by_ex["SSM2025"].llp_delta_sign == "pnl_impact"
    assert by_ex["SSM2025"].delta_llp_pp == -2.4
    assert by_ex["SSM2023"].llp_delta_sign == "loss_magnitude"
    assert by_ex["SSM2023"].delta_llp_pp == 3.1

    # list_metrics search & template filter
    te_metrics = sup.list_metrics("transparency", query="CET1", exercise="TE2025")
    assert len(te_metrics) == 1 and te_metrics[0].item_code == "2520140"
    assert te_metrics[0].unit == "ratio"


@pytest.mark.surface("cli:banks")
def test_cli_banks_subcommands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fixtures = _make_fixtures()
    svc = CentralBankService(
        cache_dir=tmp_path, enabled_providers=["ecb"], transport=_make_mock_transport(fixtures)
    )

    rc = cli_main(
        [
            "banks",
            "sync",
            "--exercises",
            "TE2025,SSM2025",
            "--no-verify-sha256",
            "--format",
            "json",
        ],
        service=svc,
    )
    assert rc == 0
    sync_out = json.loads(capsys.readouterr().out)
    assert {r["exercise"] for r in sync_out} == {"TE2025", "SSM2025"}

    rc = cli_main(["banks", "status", "--format", "json"], service=svc)
    assert rc == 0
    status_out = json.loads(capsys.readouterr().out)
    assert "TE2025" in status_out["synced_exercises"]

    rc = cli_main(["banks", "search", "Alpha", "--format", "json"], service=svc)
    assert rc == 0
    search_out = json.loads(capsys.readouterr().out)
    assert search_out[0]["canonical_lei"] == "213800DBQIB6VBNU5C64"

    rc = cli_main(
        ["banks", "metrics", "transparency", "--query", "CET1", "--format", "json"], service=svc
    )
    assert rc == 0
    metrics_out = json.loads(capsys.readouterr().out)
    assert metrics_out[0]["item_code"] == "2520140"

    rc = cli_main(
        [
            "banks",
            "fetch",
            "transparency",
            "--banks",
            "Alpha Bank",
            "--metrics",
            "2520140",
            "--format",
            "json",
        ],
        service=svc,
    )
    assert rc == 0
    fetch_out = json.loads(capsys.readouterr().out)
    assert fetch_out["synced"] is True
    assert fetch_out["rows"][0]["value_num"] == 0.177


@pytest.mark.surface("mcp:cb_search_banks")
@pytest.mark.surface("mcp:cb_list_bank_metrics")
@pytest.mark.surface("mcp:cb_get_bank_facts")
def test_mcp_supervisory_tools_and_status_wire_roundtrip(tmp_path: Path) -> None:
    fixtures = _make_fixtures()
    svc = CentralBankService(
        cache_dir=tmp_path, enabled_providers=["ecb"], transport=_make_mock_transport(fixtures)
    )
    svc.supervisory.sync(["TE2025", "ST2025", "SSM2025"], verify_sha256=False)
    mcp = create_mcp_server(service=svc)

    async def run_calls() -> None:
        async with Client(mcp) as client:
            r_status = await client.call_tool("cb_status", {})
            assert not r_status.is_error
            sup_block: dict[str, Any] = r_status.structured_content["supervisory"]
            assert "TE2025" in sup_block["synced_exercises"]
            assert "TE2024" in sup_block["manifest_exercises"]

            r_banks = await client.call_tool("cb_search_banks", {"query": "Alpha"})
            assert not r_banks.is_error
            assert r_banks.structured_content["banks"][0]["canonical_lei"] == "213800DBQIB6VBNU5C64"

            r_metrics = await client.call_tool(
                "cb_list_bank_metrics",
                {"dataset": "eba_stress_test", "query": "2531017"},
            )
            assert not r_metrics.is_error
            assert r_metrics.structured_content["metrics"][0]["unit"] == "code"

            r_facts = await client.call_tool(
                "cb_get_bank_facts",
                {
                    "dataset": "eba_stress_test",
                    "banks": ["213800DBQIB6VBNU5C64"],
                    "metrics": ["2531017"],
                    "exercise": "ST2025",
                },
            )
            assert not r_facts.is_error
            assert r_facts.structured_content["synced"] is True
            assert r_facts.structured_content["rows"][0]["value_text"] == "Yes (static and dynamic)"

            # Unsynced exercise over MCP returns synced=False cleanly (not is_error)
            r_unsynced = await client.call_tool(
                "cb_get_bank_facts",
                {"dataset": "transparency", "exercise": "TE2023"},
            )
            assert not r_unsynced.is_error
            assert r_unsynced.structured_content["synced"] is False

    asyncio.run(run_calls())


def test_sync_skips_unchanged_when_sha256_matches(tmp_path: Path) -> None:
    """Verify idempotent sync skips download when synced_releases sha256 matches manifest."""
    fixtures = _make_fixtures()
    manifest = load_supervisory_manifest()
    # Build a custom manifest whose SSM2025 sha256 matches our synthetic fixture
    ssm_spec = manifest.exercises["SSM2025"]
    ssm_bytes = fixtures[ssm_spec.files[0].url]
    actual_sha = hashlib.sha256(ssm_bytes).hexdigest()

    from dataclasses import replace

    patched_file = replace(ssm_spec.files[0], sha256=actual_sha, size_bytes=len(ssm_bytes))
    patched_manifest = replace(
        manifest,
        exercises={"SSM2025": replace(ssm_spec, files=(patched_file,))},
    )
    from centralbank_data.supervisory.service import SupervisoryService

    sup = SupervisoryService(
        cache_dir=tmp_path,
        transport=_make_mock_transport(fixtures),
        manifest=patched_manifest,
    )
    first = sup.sync(["SSM2025"], verify_sha256=True)
    assert first[0].skipped_unchanged is False
    assert first[0].rows_loaded == 1

    second = sup.sync(["SSM2025"], verify_sha256=True)
    assert second[0].skipped_unchanged is True
    assert second[0].files_synced == 0
