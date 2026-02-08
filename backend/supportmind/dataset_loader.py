from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"x": NS_MAIN}


@dataclass
class WorkbookDataset:
    path: str
    tables: dict[str, list[dict[str, str]]]

    def table(self, name: str) -> list[dict[str, str]]:
        return self.tables.get(name, [])

    def counts(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.tables.items()}


class WorkbookLoader:
    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> WorkbookDataset:
        workbook_path = Path(self.path)
        if not workbook_path.exists():
            raise FileNotFoundError(f"Dataset file not found: {self.path}")

        with zipfile.ZipFile(workbook_path) as archive:
            shared_strings = self._read_shared_strings(archive)
            sheet_map = self._resolve_sheet_targets(archive)
            tables: dict[str, list[dict[str, str]]] = {}

            for sheet_name, target in sheet_map.items():
                rows = self._read_sheet(archive, target, shared_strings)
                tables[sheet_name] = rows

        return WorkbookDataset(path=self.path, tables=tables)

    def _read_shared_strings(self, archive: zipfile.ZipFile) -> list[str]:
        shared_strings_file = "xl/sharedStrings.xml"
        if shared_strings_file not in archive.namelist():
            return []

        sst_root = ET.fromstring(archive.read(shared_strings_file))
        results: list[str] = []

        for item in sst_root.findall("x:si", NS):
            parts = [text_node.text or "" for text_node in item.findall(".//x:t", NS)]
            results.append("".join(parts))

        return results

    def _resolve_sheet_targets(self, archive: zipfile.ZipFile) -> dict[str, str]:
        workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
        rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))

        rel_map: dict[str, str] = {}
        for rel in rels_root:
            rel_id = rel.attrib.get("Id", "")
            target = rel.attrib.get("Target", "")
            rel_map[rel_id] = target

        sheet_targets: dict[str, str] = {}
        for sheet in workbook_root.findall("x:sheets/x:sheet", NS):
            sheet_name = sheet.attrib.get("name", "")
            rel_id = sheet.attrib.get(f"{{{NS_REL}}}id", "")
            target = rel_map.get(rel_id, "")
            if not target:
                continue

            if not target.startswith("xl/"):
                target = f"xl/{target}"
            sheet_targets[sheet_name] = target

        return sheet_targets

    def _read_sheet(
        self,
        archive: zipfile.ZipFile,
        target: str,
        shared_strings: list[str],
    ) -> list[dict[str, str]]:
        root = ET.fromstring(archive.read(target))
        row_nodes = root.findall(".//x:sheetData/x:row", NS)
        if not row_nodes:
            return []

        header_cells = self._extract_row_cells(row_nodes[0], shared_strings)
        max_header_col = max(header_cells.keys(), default=-1)
        headers = [header_cells.get(i, f"COL_{i + 1}") for i in range(max_header_col + 1)]

        records: list[dict[str, str]] = []
        for row_node in row_nodes[1:]:
            row_values = self._extract_row_cells(row_node, shared_strings)
            if not row_values:
                continue

            record: dict[str, str] = {}
            for idx, header in enumerate(headers):
                record[header] = row_values.get(idx, "")

            # Keep rows with at least one non-empty value.
            if any(value != "" for value in record.values()):
                records.append(record)

        return records

    def _extract_row_cells(
        self,
        row_node: ET.Element,
        shared_strings: list[str],
    ) -> dict[int, str]:
        cells: dict[int, str] = {}

        for cell in row_node.findall("x:c", NS):
            ref = cell.attrib.get("r", "A1")
            col_index = self._column_index(ref)
            value = self._cell_value(cell, shared_strings)
            cells[col_index] = value

        return cells

    @staticmethod
    def _column_index(cell_ref: str) -> int:
        letters = "".join(ch for ch in cell_ref if ch.isalpha())
        value = 0
        for ch in letters:
            value = (value * 26) + (ord(ch.upper()) - ord("A") + 1)
        return max(0, value - 1)

    @staticmethod
    def _cell_value(cell_node: ET.Element, shared_strings: list[str]) -> str:
        cell_type = cell_node.attrib.get("t", "")
        value_node = cell_node.find("x:v", NS)

        if value_node is None:
            inline = cell_node.find("x:is", NS)
            if inline is None:
                return ""
            return "".join(text_node.text or "" for text_node in inline.findall(".//x:t", NS))

        raw = value_node.text or ""
        if cell_type == "s":
            try:
                return shared_strings[int(raw)]
            except (ValueError, IndexError):
                return raw

        return raw
