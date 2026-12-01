"""Streaming stdlib zipfile + defusedxml .xlsx reader with sparse cell mapping."""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Collection, Iterator
from typing import Any

from defusedxml import ElementTree as DefusedET

from centralbank_data.errors import CentralBankError, ErrorCode

_CELL_REF_COL_RE = re.compile(r"^([A-Za-z]+)")
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def sanitize_cell_text(raw: str) -> str:
    """Strip zero-width spaces and normalize NBSP in Excel cell text."""
    return raw.replace("\u200b", "").replace("\u00a0", " ").strip()


def col_letters_to_index(letters: str) -> int:
    """Convert Excel column letters ('A' -> 0, 'I' -> 8, 'AA' -> 26) to 0-based index."""
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    """Stream xl/sharedStrings.xml into a list of sanitized strings."""
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    strings: list[str] = []
    with zf.open("xl/sharedStrings.xml") as fp:
        for _event, elem in DefusedET.iterparse(fp, events=("end",)):
            if _local_name(elem.tag) == "si":
                parts: list[str] = []
                for child in elem.iter():
                    if _local_name(child.tag) == "t" and child.text:
                        parts.append(child.text)
                strings.append(sanitize_cell_text("".join(parts)))
                elem.clear()
    return strings


def _workbook_sheet_targets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Return ordered `(sheet_name, zip_member_path)` pairs from workbook.xml + rels."""
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            "Invalid XLSX archive: missing xl/workbook.xml.",
        )

    rels: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in names:
        with zf.open("xl/_rels/workbook.xml.rels") as fp:
            root = DefusedET.parse(fp).getroot()
            if root is not None:
                for rel in root:
                    if _local_name(rel.tag) == "Relationship":
                        rid = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if rid and target:
                            target_clean = target.lstrip("/")
                            if not target_clean.startswith("xl/"):
                                target_clean = f"xl/{target_clean}"
                            rels[rid] = target_clean

    sheets: list[tuple[str, str]] = []
    with zf.open("xl/workbook.xml") as fp:
        root = DefusedET.parse(fp).getroot()
        sheet_idx = 0
        if root is not None:
            for elem in root.iter():
                if _local_name(elem.tag) == "sheet":
                    sheet_idx += 1
                    name = elem.attrib.get("name", f"Sheet{sheet_idx}")
                    rid = elem.attrib.get(f"{{{_REL_NS}}}id") or elem.attrib.get("r:id", "")
                    target = rels.get(rid) or f"xl/worksheets/sheet{sheet_idx}.xml"
                    sheets.append((name, target))
    return sheets


def list_xlsx_sheets(data: bytes) -> list[str]:
    """Return all sheet names in an XLSX byte payload without parsing sheet rows."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return [name for name, _ in _workbook_sheet_targets(zf)]
    except zipfile.BadZipFile as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Invalid XLSX archive: {exc}",
        ) from exc


def _extract_cell_value(cell_elem: Any, shared_strings: list[str]) -> str:
    cell_type = cell_elem.attrib.get("t", "")
    if cell_type == "inlineStr":
        parts: list[str] = []
        for sub in cell_elem.iter():
            if _local_name(sub.tag) == "t" and sub.text:
                parts.append(sub.text)
        return sanitize_cell_text("".join(parts))

    val_text = ""
    for child in cell_elem:
        if _local_name(child.tag) == "v" and child.text is not None:
            val_text = child.text
            break

    if cell_type == "s":
        try:
            idx = int(val_text)
        except ValueError:
            return ""
        if 0 <= idx < len(shared_strings):
            return shared_strings[idx]
        return ""

    return sanitize_cell_text(val_text)


def iter_xlsx_rows(
    data: bytes,
    *,
    sheet_names: Collection[str] | None = None,
) -> Iterator[tuple[str, Iterator[list[str]]]]:
    """Yield `(sheet_name, row_iterator)` for allowlisted sheets only.

    Sparse `<c r="I2">` references are mapped to exact 0-based column indices.
    Unlisted sheets (e.g. TR_Metadata.xlsx's 1M-row 'Other banks' sheet) are never opened.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Invalid XLSX archive: {exc}",
        ) from exc

    with zf:
        targets = _workbook_sheet_targets(zf)
        allow = set(sheet_names) if sheet_names is not None else None
        selected = [(name, path) for name, path in targets if allow is None or name in allow]
        if not selected:
            return
        shared_strings = _load_shared_strings(zf)
        members = set(zf.namelist())

        for name, target in selected:
            if target not in members:
                continue

            def _stream_sheet(member_path: str) -> Iterator[list[str]]:
                with zf.open(member_path) as fp:
                    for _event, elem in DefusedET.iterparse(fp, events=("end",)):
                        if _local_name(elem.tag) != "row":
                            continue
                        row_cells: dict[int, str] = {}
                        next_col = 0
                        max_col = -1
                        for child in elem:
                            if _local_name(child.tag) != "c":
                                continue
                            ref = child.attrib.get("r", "")
                            m = _CELL_REF_COL_RE.match(ref)
                            if m:
                                col_idx = col_letters_to_index(m.group(1))
                            else:
                                col_idx = next_col
                            next_col = col_idx + 1
                            val = _extract_cell_value(child, shared_strings)
                            if val != "":
                                row_cells[col_idx] = val
                            max_col = max(max_col, col_idx)
                        elem.clear()
                        if max_col < 0 or not row_cells:
                            continue
                        dense = [""] * (max_col + 1)
                        for c_idx, val in row_cells.items():
                            dense[c_idx] = val
                        yield dense

            yield name, _stream_sheet(target)


def read_xlsx_sheet_rows(data: bytes, sheet_name: str) -> list[list[str]]:
    """Convenience helper to materialize all non-empty rows of one named sheet."""
    for name, row_iter in iter_xlsx_rows(data, sheet_names=(sheet_name,)):
        if name == sheet_name:
            return list(row_iter)
    return []
