"""Ingestors for EBA Transparency (TE), EBA Stress Test (ST), and ECB SSM Stress Test."""

from __future__ import annotations

import csv
import io
import json
import math
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from centralbank_data.supervisory.manifest import SupervisoryUnitMap
from centralbank_data.supervisory.models import ExerciseSpec, ReleaseFileSpec
from centralbank_data.supervisory.store import (
    normalize_bank_name,
    rebuild_institutions_fts,
    rebuild_metrics_fts,
    upsert_institution,
)
from centralbank_data.supervisory.xlsx import iter_xlsx_rows, list_xlsx_sheets, sanitize_cell_text

ST_SCENARIO_MAP: dict[str, str] = {
    "1": "actual",
    "11": "restated",
    "2": "baseline",
    "3": "adverse",
}

_MISSING_NUM_TOKENS = frozenset({"", "NA", "N/A", "N.A.", ".", "-", "NULL", "NONE"})
_SKIP_METADATA_SHEETS = frozenset({"other banks"})
_HIST_LEI_COL_RE = re.compile(r"^lei_code_([a-z0-9]+)$", re.IGNORECASE)
_PREV_ITEM_COL_RE = re.compile(r"^item[_ ]?(?:te|tr|st)\d+|^prev", re.IGNORECASE)
_DIM_SHEET_ALIASES: dict[str, str] = {
    "country": "country",
    "countries": "country",
    "portfolio": "portfolio",
    "exposure": "exposure",
    "exposures": "exposure",
    "status": "status",
    "perf_status": "perf_status",
    "nace_codes": "nace_codes",
    "nace_code": "nace_codes",
    "nace": "nace_codes",
    "maturity": "maturity",
    "accounting_portfolio": "accounting_portfolio",
    "ifrs9_stages": "ifrs9_stages",
    "ifrs9_stage": "ifrs9_stages",
    "stages": "ifrs9_stages",
}


def _norm_code_str(raw: str) -> str:
    s = raw.strip()
    if s.endswith(".0") and s[:-2].lstrip("-").isdigit():
        return s[:-2]
    return s


def _ingest_dim_sheet(
    conn: sqlite3.Connection,
    sheet_name: str,
    rows: list[list[str]],
    *,
    exercise_family: str,
) -> int:
    """Parse one dimension codelist sheet into dim_codes."""
    norm_sheet = _norm_header(sheet_name)
    dim_name = _DIM_SHEET_ALIASES.get(norm_sheet, norm_sheet)
    code_candidates = {
        "code",
        "id",
        dim_name,
        norm_sheet,
        "country_code",
        "nace_code",
        "nace",
        "ifrs9_stage",
        "ifrs9_stages",
        "stage",
    }
    header_idx = -1
    headers: list[str] = []
    for idx, r in enumerate(rows[:10]):
        normed = [_norm_header(c) for c in r]
        if any(h in code_candidates for h in normed):
            header_idx = idx
            headers = normed
            break
    if header_idx < 0:
        return 0

    dim_rows: list[tuple[str, str, str, str, str | None]] = []
    for r in rows[header_idx + 1 :]:
        rec = {headers[i]: r[i] for i in range(min(len(headers), len(r)))}
        code = _norm_code_str(
            _pick(
                rec,
                "code",
                "id",
                dim_name,
                norm_sheet,
                "country_code",
                "nace_code",
                "nace",
                "ifrs9_stage",
                "ifrs9_stages",
                "stage",
            )
        )
        if not code:
            continue
        label = (
            _pick(rec, "label", "description", "desc_country", "name", "desc", "title").strip()
            or code
        )
        iso_raw = _pick(rec, "iso_code", "iso", "iso2", "country_iso").strip().upper()
        iso_code = iso_raw if iso_raw else None
        dim_rows.append((exercise_family, dim_name, code, label, iso_code))

    if dim_rows:
        conn.executemany(
            """
            INSERT INTO dim_codes (exercise_family, dimension, code, label, iso_code)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(exercise_family, dimension, code) DO UPDATE SET
                label = excluded.label,
                iso_code = COALESCE(excluded.iso_code, dim_codes.iso_code)
            """,
            dim_rows,
        )
    return len(dim_rows)


def _norm_header(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")


def _parse_int(raw: str | None, default: int = 0) -> int:
    if raw is None:
        return default
    s = raw.strip()
    if not s or s.upper() in _MISSING_NUM_TOKENS:
        return default
    try:
        return int(float(s))
    except ValueError:
        return default


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    s = raw.strip()
    if not s or s.upper() in _MISSING_NUM_TOKENS:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def _parse_optional_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    s = sanitize_cell_text(raw)
    if not s or s.upper() in _MISSING_NUM_TOKENS:
        return None
    try:
        value = float(s)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def _pick(row: dict[str, str], *candidates: str) -> str:
    for cand in candidates:
        val = row.get(cand, "")
        if val != "":
            return val
    return ""


_INSTITUTION_SHEETS = frozenset(
    {"list of institutions", "listofbanks", "list of banks", "institutions", "banks"}
)


def _parse_metadata_xlsx(
    conn: sqlite3.Connection,
    data: bytes,
    *,
    exercise: str,
    exercise_family: str = "te",
) -> dict[str, int]:
    """Parse TR_Metadata.xlsx / Metadata_TR.xlsx (institutions + dim_codes), skipping extra/legacy sheets."""
    all_sheets = list_xlsx_sheets(data)
    allowed = [s for s in all_sheets if s.strip().lower() not in _SKIP_METADATA_SHEETS]
    has_named_inst_sheet = any(s.strip().lower() in _INSTITUTION_SHEETS for s in allowed)
    lei_to_bank_id: dict[str, int] = {}

    for sheet_name, row_iter in iter_xlsx_rows(data, sheet_names=allowed):
        rows = list(row_iter)
        if not rows:
            continue
        is_inst_sheet = (
            sheet_name.strip().lower() in _INSTITUTION_SHEETS if has_named_inst_sheet else True
        )
        # Find header row containing LEI_Code / LEI only on institution sheets
        header_idx = -1
        headers: list[str] = []
        if is_inst_sheet:
            for idx, r in enumerate(rows[:10]):
                normed = [_norm_header(c) for c in r]
                if any(h in {"lei_code", "lei", "lei_code_te25", "lei_code_st25"} for h in normed):
                    header_idx = idx
                    headers = normed
                    break
        if header_idx < 0:
            _ingest_dim_sheet(conn, sheet_name, rows, exercise_family=exercise_family)
            continue

        # Identify historical LEI columns (LEI_Code_TE24..TR15, etc.)
        hist_cols: list[tuple[int, str]] = []
        for c_idx, h in enumerate(headers):
            m = _HIST_LEI_COL_RE.match(h)
            if m:
                hist_cols.append((c_idx, m.group(1).upper()))

        for r in rows[header_idx + 1 :]:
            rec = {headers[i]: r[i] for i in range(min(len(headers), len(r)))}
            lei = _pick(rec, "lei_code", "lei").strip().upper()
            if not lei:
                continue
            name = _pick(
                rec, "name", "bank_name", "institution_name", "commercial_name", "desc_country"
            )
            country = _pick(rec, "country", "country_code", "iso_code", "country_iso")
            nsa = _pick(rec, "nsa", "competent_authority") or None
            hist: dict[str, str] = {}
            for c_idx, hist_ex in hist_cols:
                if c_idx < len(r) and r[c_idx].strip():
                    hist[hist_ex] = r[c_idx].strip().upper()
            bid = upsert_institution(
                conn,
                lei=lei,
                exercise=exercise,
                name=name or lei,
                country=country or "EU",
                nsa=nsa,
                historical_leis=hist or None,
            )
            lei_to_bank_id[lei] = bid
            for h_lei in hist.values():
                lei_to_bank_id[h_lei] = bid
    return lei_to_bank_id


def _parse_sdd_or_dictionary_xlsx(
    conn: sqlite3.Connection,
    data: bytes,
    *,
    dataset: str,
    exercise: str,
    exercise_family: str,
    unit_map: SupervisoryUnitMap,
) -> int:
    """Parse SDD.xlsx or Data_Dictionary.xlsx into `metrics` and `dim_codes`."""
    all_sheets = list_xlsx_sheets(data)
    metrics_loaded = 0

    for sheet_name, row_iter in iter_xlsx_rows(data, sheet_names=all_sheets):
        rows = list(row_iter)
        if not rows:
            continue
        header_idx = -1
        headers: list[str] = []
        for idx, r in enumerate(rows[:10]):
            normed = [_norm_header(c) for c in r]
            if any(h in {"item", "item_code", "code"} for h in normed):
                header_idx = idx
                headers = normed
                break
        if header_idx < 0:
            continue

        is_item_sheet = any(h in {"item", "item_code"} for h in headers)
        if is_item_sheet:
            prev_cols = [
                (i, h)
                for i, h in enumerate(headers)
                if _PREV_ITEM_COL_RE.match(h) and h not in {"item", "item_code"}
            ]
            metric_rows: list[tuple[str, str, str, str, str, str, str, str]] = []
            for r in rows[header_idx + 1 :]:
                rec = {headers[i]: r[i] for i in range(min(len(headers), len(r)))}
                item_code = _pick(rec, "item", "item_code").strip()
                if not item_code:
                    continue
                template = _pick(rec, "template", "derived_template", "tab")
                category = _pick(rec, "category", "sub_category", "section")
                label = _pick(rec, "label", "item_label", "description", "name") or item_code
                unit = unit_map.resolve(item_code, template=template)
                prev_items = [
                    r[c_idx].strip()
                    for c_idx, _ in prev_cols
                    if c_idx < len(r) and r[c_idx].strip()
                ]
                metric_rows.append(
                    (
                        dataset,
                        exercise,
                        item_code,
                        template,
                        category,
                        label,
                        unit,
                        json.dumps(prev_items),
                    )
                )
            if metric_rows:
                conn.executemany(
                    """
                    INSERT INTO metrics (
                        dataset, exercise, item_code, template, category, label, unit, prev_items_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dataset, exercise, item_code) DO UPDATE SET
                        template = excluded.template,
                        category = excluded.category,
                        label = excluded.label,
                        unit = excluded.unit,
                        prev_items_json = excluded.prev_items_json
                    """,
                    metric_rows,
                )
                metrics_loaded += len(metric_rows)
        else:
            # Dimension codelist sheet
            _ingest_dim_sheet(conn, sheet_name, rows, exercise_family=exercise_family)
    return metrics_loaded


def _resolve_bank_id_cached(
    conn: sqlite3.Connection,
    cache: dict[str, int],
    *,
    lei: str,
    exercise: str,
    country: str,
) -> int:
    lei_u = lei.strip().upper()
    existing = cache.get(lei_u)
    if existing is not None:
        return existing
    bid = upsert_institution(
        conn,
        lei=lei_u,
        exercise=exercise,
        name=lei_u,
        country=country or "EU",
    )
    cache[lei_u] = bid
    return bid


def _compute_default_slices_for_domain(
    observed: dict[str, set[tuple[int, ...]]],
    dim_names: tuple[str, ...],
) -> tuple[dict[str, set[tuple[int, ...]]], dict[str, str]]:
    """Derive canonical default slice(s) per item_code from observed dimension tuples.

    If all-zeros is observed, only all-zeros is default.
    Otherwise (e.g. tr_mrk where Portfolio IN (1, 5) with MKT_Modprod=0, Mkt_risk=0),
    all tuples with the maximum number of zero dimensions are default — never summing!
    """
    zero_tuple = (0,) * len(dim_names)
    default_tuples_by_item: dict[str, set[tuple[int, ...]]] = {}
    default_json_by_item: dict[str, str] = {}

    for item_code, tuples in observed.items():
        if zero_tuple in tuples:
            chosen = {zero_tuple}
        else:
            max_zeros = max(t.count(0) for t in tuples)
            chosen = {t for t in tuples if t.count(0) == max_zeros}
        default_tuples_by_item[item_code] = chosen
        by_dim: dict[str, list[int]] = {
            name: sorted({t[idx] for t in chosen}) for idx, name in enumerate(dim_names)
        }
        default_json_by_item[item_code] = json.dumps(by_dim, sort_keys=True)
    return default_tuples_by_item, default_json_by_item


def _ingest_te_csv(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    *,
    exercise: str,
    domain: str,
    bank_cache: dict[str, int],
) -> int:
    """Stream-ingest tr_oth.csv or tr_mrk.csv into transparency_facts + item_slices."""
    stream = io.TextIOWrapper(io.BytesIO(raw_bytes), encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(stream)
    if reader.fieldnames is None:
        return 0
    header_map = {h: _norm_header(h) for h in reader.fieldnames}

    observed_dims: dict[str, set[tuple[int, ...]]] = {}
    dim_names: tuple[str, ...]
    if domain == "oth":
        dim_names = ("assets_fv", "assets_stages", "exposure", "fin_inst")
    else:
        dim_names = ("portfolio", "mkt_modprod", "mkt_risk")

    conn.execute(
        "DELETE FROM transparency_facts WHERE exercise = ? AND domain = ?",
        (exercise, domain),
    )

    insert_sql = """
        INSERT OR REPLACE INTO transparency_facts (
            exercise, domain, bank_id, period, item_code,
            assets_fv, assets_stages, exposure, fin_inst,
            portfolio, mkt_modprod, mkt_risk,
            amount, n_quarters, fin_year_end, is_default_slice
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
    """
    batch: list[tuple[Any, ...]] = []
    total_rows = 0

    for raw_row in reader:
        rec = {header_map[k]: (v or "").strip() for k, v in raw_row.items() if k is not None}
        lei = _pick(rec, "lei_code", "lei").upper()
        item_code = _pick(rec, "item", "item_code")
        period = _parse_optional_int(_pick(rec, "period"))
        if not lei or not item_code or period is None:
            continue
        country = _pick(rec, "country", "country_code") or "EU"
        bank_id = _resolve_bank_id_cached(
            conn, bank_cache, lei=lei, exercise=exercise, country=country
        )

        assets_fv = _parse_int(_pick(rec, "assets_fv"))
        assets_stages = _parse_int(_pick(rec, "assets_stages"))
        exposure = _parse_int(_pick(rec, "exposure"))
        fin_inst = _parse_int(_pick(rec, "financial_instruments", "fin_inst"))
        portfolio = _parse_int(_pick(rec, "portfolio"))
        mkt_modprod = _parse_int(_pick(rec, "mkt_modprod"))
        mkt_risk = _parse_int(_pick(rec, "mkt_risk"))
        amount = _parse_optional_float(_pick(rec, "amount"))
        n_quarters = _parse_optional_int(_pick(rec, "n_quarters"))
        fin_year_end = _parse_optional_int(_pick(rec, "fin_year_end", "fye"))

        if domain == "oth":
            d_tuple: tuple[int, ...] = (assets_fv, assets_stages, exposure, fin_inst)
        else:
            d_tuple = (portfolio, mkt_modprod, mkt_risk)
        observed_dims.setdefault(item_code, set()).add(d_tuple)

        batch.append(
            (
                exercise,
                domain,
                bank_id,
                period,
                item_code,
                assets_fv,
                assets_stages,
                exposure,
                fin_inst,
                portfolio,
                mkt_modprod,
                mkt_risk,
                amount,
                n_quarters,
                fin_year_end,
            )
        )
        total_rows += 1
        if len(batch) >= 5000:
            conn.executemany(insert_sql, batch)
            batch.clear()

    if batch:
        conn.executemany(insert_sql, batch)
        batch.clear()

    default_tuples, default_json = _compute_default_slices_for_domain(observed_dims, dim_names)

    conn.executemany(
        """
        INSERT INTO item_slices (dataset, exercise, item_code, default_dims_json)
        VALUES ('transparency', ?, ?, ?)
        ON CONFLICT(dataset, exercise, item_code) DO UPDATE SET
            default_dims_json = excluded.default_dims_json
        """,
        [(exercise, ic, js) for ic, js in default_json.items()],
    )
    update_params: list[tuple[Any, ...]]
    if domain == "oth":
        update_sql = """
            UPDATE transparency_facts
            SET is_default_slice = 1
            WHERE exercise = ? AND domain = 'oth' AND item_code = ?
              AND assets_fv = ? AND assets_stages = ? AND exposure = ? AND fin_inst = ?
        """
        update_params = [
            (exercise, ic, t[0], t[1], t[2], t[3])
            for ic, tuples in default_tuples.items()
            for t in tuples
        ]
    else:
        update_sql = """
            UPDATE transparency_facts
            SET is_default_slice = 1
            WHERE exercise = ? AND domain = 'mrk' AND item_code = ?
              AND portfolio = ? AND mkt_modprod = ? AND mkt_risk = ?
        """
        update_params = [
            (exercise, ic, t[0], t[1], t[2])
            for ic, tuples in default_tuples.items()
            for t in tuples
        ]
    if update_params:
        conn.executemany(update_sql, update_params)
    return total_rows


def _ingest_st_csv(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    *,
    exercise: str,
    bank_cache: dict[str, int],
) -> int:
    """Stream-ingest EBA Stress Test TRA_OTH.csv into eba_stress_test_facts."""
    stream = io.TextIOWrapper(io.BytesIO(raw_bytes), encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(stream)
    if reader.fieldnames is None:
        return 0
    header_map = {h: _norm_header(h) for h in reader.fieldnames}

    conn.execute("DELETE FROM eba_stress_test_facts WHERE exercise = ?", (exercise,))
    insert_sql = """
        INSERT OR REPLACE INTO eba_stress_test_facts (
            exercise, bank_id, period, item_code, scenario, value_num, value_text
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
    """
    batch: list[tuple[Any, ...]] = []
    total_rows = 0
    for raw_row in reader:
        rec = {header_map[k]: (v or "").strip() for k, v in raw_row.items() if k is not None}
        lei = _pick(rec, "lei_code", "lei").upper()
        item_code = _pick(rec, "item", "item_code")
        period = _parse_optional_int(_pick(rec, "period"))
        if not lei or not item_code or period is None:
            continue
        country = _pick(rec, "country", "country_code") or "EU"
        bank_id = _resolve_bank_id_cached(
            conn, bank_cache, lei=lei, exercise=exercise, country=country
        )
        raw_scen = _pick(rec, "scenario")
        scenario = ST_SCENARIO_MAP.get(raw_scen, raw_scen.lower() or "actual")
        value_num = _parse_optional_float(_pick(rec, "amount"))
        raw_char = sanitize_cell_text(_pick(rec, "fact_char", "value_text"))
        value_text = raw_char if raw_char else None
        batch.append((exercise, bank_id, period, item_code, scenario, value_num, value_text))
        total_rows += 1
        if len(batch) >= 5000:
            conn.executemany(insert_sql, batch)
            batch.clear()

    if batch:
        conn.executemany(insert_sql, batch)
        batch.clear()
    return total_rows


def _match_ssm_column(header_norm: str) -> str | None:
    """Map normalized SSM Excel header text to canonical ssm_stress_test column name."""
    h = header_norm
    if h in {"bank", "bank_name", "institution", "name", "institution_name"}:
        return "bank_name"
    if "sample" in h or "category" in h or "group" in h:
        return "sample"
    if "depletion" in h and ("fl" in h or "fully" in h):
        return "max_cet1_depletion_fl"
    if "depletion" in h and ("tr" in h or "trans" in h):
        return "max_cet1_depletion_tr"
    if ("min" in h or "minimum" in h) and "cet1" in h and ("fl" in h or "fully" in h):
        return "min_cet1_fl"
    if ("min" in h or "minimum" in h) and "cet1" in h and ("tr" in h or "trans" in h):
        return "min_cet1_tr"
    if (
        ("min" in h or "minimum" in h)
        and ("lr" in h or "leverage" in h)
        and ("fl" in h or "fully" in h)
    ):
        return "min_lr_fl"
    if (
        ("min" in h or "minimum" in h)
        and ("lr" in h or "leverage" in h)
        and ("tr" in h or "trans" in h)
    ):
        return "min_lr_tr"
    if "crr3" in h and ("restatement" in h or "effect" in h) and ("fl" in h or "fully" in h):
        return "crr3_effect_fl"
    if "crr3" in h and ("restatement" in h or "effect" in h) and ("tr" in h or "trans" in h):
        return "crr3_effect_tr"
    if "cet1" in h and "ratio" in h and "depletion" not in h and "min" not in h:
        return "cet1_ratio_start"
    if "cet1" in h and "capital" in h and "ratio" not in h:
        return "cet1_capital_eur_mn"
    if ("lr" in h or "leverage" in h) and "min" not in h:
        return "lr_start"
    if ("delta" in h or "change" in h or "contribution" in h or "pp" in h) and "nii" in h:
        return "delta_nii_pp"
    if ("delta" in h or "change" in h or "contribution" in h or "pp" in h) and (
        "llp" in h or "impairment" in h or "provision" in h
    ):
        return "delta_llp_pp"
    if ("delta" in h or "change" in h or "contribution" in h or "pp" in h) and (
        "pnl" in h or "p_l" in h or "profit" in h
    ):
        return "delta_pnl_pp"
    if "nii" in h or "net_interest" in h:
        return "nii_eur_mn"
    if "llp" in h or "loan_loss" in h or "impairment" in h:
        return "llp_eur_mn"
    if "pnl" in h or "p_l" in h or "net_profit" in h or "profit_loss" in h:
        return "pnl_eur_mn"
    return None


def _ingest_ssm_xlsx(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    *,
    exercise: str,
    llp_delta_sign: str,
) -> int:
    """Ingest ECB SSM individual bank-level stress test XLSX into ssm_stress_test."""
    all_sheets = list_xlsx_sheets(raw_bytes)
    # Build norm_name -> bank_id lookup from existing institutions
    inst_map = {
        str(r["norm_name"]): int(r["bank_id"])
        for r in conn.execute("SELECT bank_id, norm_name FROM institutions").fetchall()
    }

    records: list[dict[str, Any]] = []
    for _sheet_name, row_iter in iter_xlsx_rows(raw_bytes, sheet_names=all_sheets):
        rows = list(row_iter)
        if not rows:
            continue
        header_idx = -1
        col_map: dict[int, str] = {}
        for idx, r in enumerate(rows[:15]):
            candidate_map: dict[int, str] = {}
            for c_idx, cell in enumerate(r):
                mapped = _match_ssm_column(_norm_header(cell))
                if mapped and mapped not in candidate_map.values():
                    candidate_map[c_idx] = mapped
            if "bank_name" in candidate_map.values() and len(candidate_map) >= 2:
                header_idx = idx
                col_map = candidate_map
                break
        if header_idx < 0:
            continue

        for r in rows[header_idx + 1 :]:
            rec: dict[str, Any] = {}
            for c_idx, col_name in col_map.items():
                if c_idx < len(r):
                    rec[col_name] = sanitize_cell_text(r[c_idx])
            bank_name = str(rec.get("bank_name", "")).strip()
            if not bank_name:
                continue
            bank_key = normalize_bank_name(bank_name)
            if not bank_key:
                continue
            rec["bank_name"] = bank_name
            rec["bank_key"] = bank_key
            rec["bank_id"] = inst_map.get(bank_key)
            records.append(rec)
        if records:
            break

    conn.execute("DELETE FROM ssm_stress_test WHERE exercise = ?", (exercise,))
    num_fields = (
        "cet1_ratio_start",
        "crr3_effect_fl",
        "crr3_effect_tr",
        "cet1_capital_eur_mn",
        "lr_start",
        "nii_eur_mn",
        "llp_eur_mn",
        "pnl_eur_mn",
        "delta_nii_pp",
        "delta_llp_pp",
        "delta_pnl_pp",
    )
    str_fields = (
        "sample",
        "max_cet1_depletion_fl",
        "min_cet1_fl",
        "min_lr_fl",
        "max_cet1_depletion_tr",
        "min_cet1_tr",
        "min_lr_tr",
    )
    conn.executemany(
        """
        INSERT OR REPLACE INTO ssm_stress_test (
            exercise, bank_key, bank_name, bank_id, sample,
            max_cet1_depletion_fl, min_cet1_fl, min_lr_fl,
            max_cet1_depletion_tr, min_cet1_tr, min_lr_tr,
            cet1_ratio_start, crr3_effect_fl, crr3_effect_tr,
            cet1_capital_eur_mn, lr_start, nii_eur_mn, llp_eur_mn, pnl_eur_mn,
            delta_nii_pp, delta_llp_pp, delta_pnl_pp, llp_delta_sign
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                exercise,
                rec["bank_key"],
                rec["bank_name"],
                rec["bank_id"],
                *[rec.get(sf) or None for sf in str_fields],
                *[_parse_optional_float(rec.get(nf)) for nf in num_fields],
                llp_delta_sign,
            )
            for rec in records
        ],
    )
    return len(records)


def _load_bank_cache_from_db(conn: sqlite3.Connection) -> dict[str, int]:
    """Load existing LEI -> bank_id mappings (canonical + historical) into a dict."""
    cache: dict[str, int] = {}
    for row in conn.execute("SELECT lei, bank_id FROM institution_leis").fetchall():
        cache[str(row["lei"]).upper()] = int(row["bank_id"])
    for row in conn.execute(
        "SELECT canonical_lei, bank_id FROM institutions WHERE canonical_lei IS NOT NULL"
    ).fetchall():
        cache[str(row["canonical_lei"]).upper()] = int(row["bank_id"])
    return cache


def _ingest_te_sovereign_csv_file(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    exercise: str,
    bank_cache: dict[str, int],
) -> int:
    """Stream-ingest tr_sov.csv directly from disk in 5,000-row chunks."""
    conn.execute("DELETE FROM transparency_sovereign_facts WHERE exercise = ?", (exercise,))
    insert_sql = """
        INSERT OR REPLACE INTO transparency_sovereign_facts (
            exercise, bank_id, period, item_code,
            country_code, maturity, accounting_portfolio, amount
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """
    batch: list[tuple[Any, ...]] = []
    total_rows = 0
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            return 0
        header_map = {h: _norm_header(h) for h in reader.fieldnames}
        for raw_row in reader:
            rec = {header_map[k]: (v or "").strip() for k, v in raw_row.items() if k is not None}
            lei = _pick(rec, "lei_code", "lei").upper()
            item_code = _pick(rec, "item", "item_code")
            period = _parse_optional_int(_pick(rec, "period"))
            if not lei or not item_code or period is None:
                continue
            nsa_hint = _pick(rec, "nsa")
            bank_country = nsa_hint if len(nsa_hint) == 2 and nsa_hint.isalpha() else "EU"
            bank_id = _resolve_bank_id_cached(
                conn, bank_cache, lei=lei, exercise=exercise, country=bank_country
            )
            country_code = _parse_int(_pick(rec, "country_code", "country"))
            maturity = _parse_int(_pick(rec, "maturity"))
            accounting_portfolio = _parse_int(_pick(rec, "accounting_portfolio", "acct_portfolio"))
            amount = _parse_optional_float(_pick(rec, "amount"))
            batch.append(
                (
                    exercise,
                    bank_id,
                    period,
                    item_code,
                    country_code,
                    maturity,
                    accounting_portfolio,
                    amount,
                )
            )
            total_rows += 1
            if len(batch) >= 5000:
                conn.executemany(insert_sql, batch)
                batch.clear()
    if batch:
        conn.executemany(insert_sql, batch)
        batch.clear()
    return total_rows


def _ingest_te_credit_csv_file(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    exercise: str,
    bank_cache: dict[str, int],
) -> int:
    """Stream-ingest tr_cre.csv directly from disk in 5,000-row chunks."""
    conn.execute("DELETE FROM transparency_credit_facts WHERE exercise = ?", (exercise,))
    insert_sql = """
        INSERT OR REPLACE INTO transparency_credit_facts (
            exercise, bank_id, period, item_code,
            portfolio, country_code, exposure, status,
            perf_status, nace_code, country_rank, amount
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    batch: list[tuple[Any, ...]] = []
    total_rows = 0
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            return 0
        header_map = {h: _norm_header(h) for h in reader.fieldnames}
        for raw_row in reader:
            rec = {header_map[k]: (v or "").strip() for k, v in raw_row.items() if k is not None}
            lei = _pick(rec, "lei_code", "lei").upper()
            item_code = _pick(rec, "item", "item_code")
            period = _parse_optional_int(_pick(rec, "period"))
            if not lei or not item_code or period is None:
                continue
            nsa_hint = _pick(rec, "nsa")
            bank_country = nsa_hint if len(nsa_hint) == 2 and nsa_hint.isalpha() else "EU"
            bank_id = _resolve_bank_id_cached(
                conn, bank_cache, lei=lei, exercise=exercise, country=bank_country
            )
            portfolio = _parse_int(_pick(rec, "portfolio"))
            country_code = _parse_int(_pick(rec, "country_code", "country"))
            exposure = _parse_int(_pick(rec, "exposure"))
            status = _parse_int(_pick(rec, "status"))
            perf_status = _parse_int(_pick(rec, "perf_status"))
            nace_code = _parse_int(_pick(rec, "nace_codes", "nace_code", "nace"))
            country_rank = _parse_int(_pick(rec, "country_rank"))
            amount = _parse_optional_float(_pick(rec, "amount"))
            batch.append(
                (
                    exercise,
                    bank_id,
                    period,
                    item_code,
                    portfolio,
                    country_code,
                    exposure,
                    status,
                    perf_status,
                    nace_code,
                    country_rank,
                    amount,
                )
            )
            total_rows += 1
            if len(batch) >= 5000:
                conn.executemany(insert_sql, batch)
                batch.clear()
    if batch:
        conn.executemany(insert_sql, batch)
        batch.clear()
    return total_rows


def _ingest_st_credit_csv_file(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    exercise: str,
    approach: str,
    bank_cache: dict[str, int],
) -> int:
    """Stream-ingest TRA_CRE_IRB.csv or TRA_CRE_STA.csv directly from disk in 5,000-row chunks."""
    conn.execute(
        "DELETE FROM eba_stress_credit_facts WHERE exercise = ? AND approach = ?",
        (exercise, approach),
    )
    insert_sql = """
        INSERT OR REPLACE INTO eba_stress_credit_facts (
            exercise, bank_id, period, item_code, approach, scenario,
            portfolio, ifrs9_stage, exposure, country_code,
            perf_status, country_rank, amount
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    batch: list[tuple[Any, ...]] = []
    total_rows = 0
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames is None:
            return 0
        header_map = {h: _norm_header(h) for h in reader.fieldnames}
        for raw_row in reader:
            rec = {header_map[k]: (v or "").strip() for k, v in raw_row.items() if k is not None}
            lei = _pick(rec, "lei_code", "lei").upper()
            item_code = _pick(rec, "item", "item_code")
            period = _parse_optional_int(_pick(rec, "period"))
            if not lei or not item_code or period is None:
                continue
            nsa_hint = _pick(rec, "nsa")
            bank_country = nsa_hint if len(nsa_hint) == 2 and nsa_hint.isalpha() else "EU"
            bank_id = _resolve_bank_id_cached(
                conn, bank_cache, lei=lei, exercise=exercise, country=bank_country
            )
            raw_scen = _pick(rec, "scenario")
            scenario = ST_SCENARIO_MAP.get(raw_scen, raw_scen.lower() or "actual")
            portfolio = _parse_int(_pick(rec, "portfolio"))
            ifrs9_stage = _parse_int(_pick(rec, "ifrs9_stages", "ifrs9_stage", "stage"))
            exposure = _parse_int(_pick(rec, "exposure"))
            country_code = _parse_int(_pick(rec, "country_code", "country"))
            perf_status = _parse_int(_pick(rec, "perf_status", "status"))
            country_rank = _parse_int(_pick(rec, "country_rank"))
            amount = _parse_optional_float(_pick(rec, "amount"))
            batch.append(
                (
                    exercise,
                    bank_id,
                    period,
                    item_code,
                    approach,
                    scenario,
                    portfolio,
                    ifrs9_stage,
                    exposure,
                    country_code,
                    perf_status,
                    country_rank,
                    amount,
                )
            )
            total_rows += 1
            if len(batch) >= 5000:
                conn.executemany(insert_sql, batch)
                batch.clear()
    if batch:
        conn.executemany(insert_sql, batch)
        batch.clear()
    return total_rows


def ingest_tier2_file(
    conn: sqlite3.Connection,
    spec: ExerciseSpec,
    fspec: ReleaseFileSpec,
    csv_path: Path,
    *,
    digest: str,
    synced_at: str,
) -> int:
    """Stream-ingest one Tier 2 granular CSV file from disk inside an active staging DB."""
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        bank_cache = _load_bank_cache_from_db(conn)
        before_count = len(bank_cache)
        if fspec.kind == "tr_sov":
            rows_loaded = _ingest_te_sovereign_csv_file(
                conn, csv_path, exercise=spec.exercise, bank_cache=bank_cache
            )
        elif fspec.kind == "tr_cre":
            rows_loaded = _ingest_te_credit_csv_file(
                conn, csv_path, exercise=spec.exercise, bank_cache=bank_cache
            )
        elif fspec.kind == "tra_cre_irb":
            rows_loaded = _ingest_st_credit_csv_file(
                conn, csv_path, exercise=spec.exercise, approach="irb", bank_cache=bank_cache
            )
        elif fspec.kind == "tra_cre_sta":
            rows_loaded = _ingest_st_credit_csv_file(
                conn, csv_path, exercise=spec.exercise, approach="sta", bank_cache=bank_cache
            )
        else:
            from centralbank_data.errors import CentralBankError, ErrorCode

            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unsupported Tier 2 file kind {fspec.kind!r}.",
            )

        conn.execute(
            """
            INSERT INTO synced_releases (
                exercise, dataset_kind, url, sha256, row_count, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(exercise, dataset_kind) DO UPDATE SET
                url = excluded.url,
                sha256 = excluded.sha256,
                row_count = excluded.row_count,
                synced_at = excluded.synced_at
            """,
            (spec.exercise, fspec.kind, fspec.url, digest, rows_loaded, synced_at),
        )
        if len(bank_cache) > before_count:
            rebuild_institutions_fts(conn)
        if own_tx:
            conn.execute("COMMIT")
        return rows_loaded
    except Exception:
        if own_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def ingest_exercise_payloads(
    conn: sqlite3.Connection,
    spec: ExerciseSpec,
    payloads: dict[str, tuple[bytes, str]],
    *,
    unit_map: SupervisoryUnitMap,
    synced_at: str,
) -> int:
    """Ingest downloaded Tier 1 file payloads for one exercise inside an active staging DB transaction."""
    own_tx = not conn.in_transaction
    if own_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        total_rows = 0
        rows_by_kind: dict[str, int] = {}
        bank_cache = _load_bank_cache_from_db(conn)

        if spec.family == "te":
            if "metadata" in payloads:
                parsed_banks = _parse_metadata_xlsx(
                    conn,
                    payloads["metadata"][0],
                    exercise=spec.exercise,
                    exercise_family=spec.family,
                )
                bank_cache.update(parsed_banks)
            if "sdd" in payloads:
                _parse_sdd_or_dictionary_xlsx(
                    conn,
                    payloads["sdd"][0],
                    dataset=spec.dataset,
                    exercise=spec.exercise,
                    exercise_family=spec.family,
                    unit_map=unit_map,
                )
            if "tr_oth" in payloads:
                oth_rows = _ingest_te_csv(
                    conn,
                    payloads["tr_oth"][0],
                    exercise=spec.exercise,
                    domain="oth",
                    bank_cache=bank_cache,
                )
                rows_by_kind["tr_oth"] = oth_rows
                total_rows += oth_rows
            if "tr_mrk" in payloads:
                mrk_rows = _ingest_te_csv(
                    conn,
                    payloads["tr_mrk"][0],
                    exercise=spec.exercise,
                    domain="mrk",
                    bank_cache=bank_cache,
                )
                rows_by_kind["tr_mrk"] = mrk_rows
                total_rows += mrk_rows
        elif spec.family == "st":
            if "metadata" in payloads:
                parsed_banks = _parse_metadata_xlsx(
                    conn,
                    payloads["metadata"][0],
                    exercise=spec.exercise,
                    exercise_family=spec.family,
                )
                bank_cache.update(parsed_banks)
            if "dictionary" in payloads:
                _parse_sdd_or_dictionary_xlsx(
                    conn,
                    payloads["dictionary"][0],
                    dataset=spec.dataset,
                    exercise=spec.exercise,
                    exercise_family=spec.family,
                    unit_map=unit_map,
                )
            if "tra_oth" in payloads:
                st_rows = _ingest_st_csv(
                    conn,
                    payloads["tra_oth"][0],
                    exercise=spec.exercise,
                    bank_cache=bank_cache,
                )
                rows_by_kind["tra_oth"] = st_rows
                total_rows += st_rows
        else:
            if "results" in payloads:
                ssm_rows = _ingest_ssm_xlsx(
                    conn,
                    payloads["results"][0],
                    exercise=spec.exercise,
                    llp_delta_sign=spec.llp_delta_sign or "loss_magnitude",
                )
                rows_by_kind["results"] = ssm_rows
                total_rows += ssm_rows

        # Record synced_releases rows
        file_specs = {f.kind: f for f in spec.files}
        for kind, (_raw, digest) in payloads.items():
            fspec = file_specs[kind]
            kind_rows = rows_by_kind.get(kind, 0)
            conn.execute(
                """
                INSERT INTO synced_releases (
                    exercise, dataset_kind, url, sha256, row_count, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(exercise, dataset_kind) DO UPDATE SET
                    url = excluded.url,
                    sha256 = excluded.sha256,
                    row_count = excluded.row_count,
                    synced_at = excluded.synced_at
                """,
                (spec.exercise, kind, fspec.url, digest, kind_rows, synced_at),
            )

        rebuild_institutions_fts(conn)
        rebuild_metrics_fts(conn)
        if own_tx:
            conn.execute("COMMIT")
        return total_rows
    except Exception:
        if own_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def select_exercises_to_sync(
    all_exercises: Sequence[str], requested: Sequence[str] | None
) -> list[str]:
    """Validate and normalize requested exercise keys."""
    if requested is None:
        return list(all_exercises)
    valid_set = set(all_exercises)
    out: list[str] = []
    for raw in requested:
        norm = raw.strip().upper()
        if norm not in valid_set:
            from centralbank_data.errors import CentralBankError, ErrorCode

            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unknown supervisory exercise {raw!r}. Available: {sorted(valid_set)}",
            )
        if norm not in out:
            out.append(norm)
    return out
