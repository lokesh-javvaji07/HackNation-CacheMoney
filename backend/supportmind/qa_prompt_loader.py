from __future__ import annotations

import hashlib
import zipfile
import xml.etree.ElementTree as ET

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"x": NS_MAIN}

TRACKING_LIBRARY_MARKER = "Tracking Items Library (Use Verbatim)"


def load_qa_prompt_text(
    workbook_path: str,
    sheet_name: str = "QA_Evaluation_Prompt",
) -> str:
    with zipfile.ZipFile(workbook_path) as archive:
        shared_strings = _read_shared_strings(archive)
        target = _resolve_sheet_target(archive, sheet_name=sheet_name)
        if not target:
            return ""
        return _first_non_empty_cell(archive, target=target, shared_strings=shared_strings)


def extract_tracking_items(prompt_text: str) -> list[str]:
    text = prompt_text or ""
    idx = text.find(TRACKING_LIBRARY_MARKER)
    section = text[idx:] if idx >= 0 else text
    items: list[str] = []
    seen: set[str] = set()
    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line.startswith("- "):
            continue
        item = line[2:].strip()
        if not item:
            continue
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(item)
    return items


def qa_prompt_checksum(prompt_text: str) -> str:
    payload = (prompt_text or "").encode("utf-8")
    return hashlib.sha1(payload).hexdigest().upper()[:12]


def _read_shared_strings(archive: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in archive.namelist():
        return []
    root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
    values: list[str] = []
    for item in root.findall("x:si", NS):
        values.append("".join(text_node.text or "" for text_node in item.findall(".//x:t", NS)))
    return values


def _resolve_sheet_target(archive: zipfile.ZipFile, sheet_name: str) -> str:
    workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
    rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    rel_map: dict[str, str] = {}
    for rel in rels_root:
        rel_id = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        rel_map[rel_id] = target

    for sheet in workbook_root.findall("x:sheets/x:sheet", NS):
        if sheet.attrib.get("name", "") != sheet_name:
            continue
        rel_id = sheet.attrib.get(f"{{{NS_REL}}}id", "")
        target = rel_map.get(rel_id, "")
        if not target:
            return ""
        if not target.startswith("xl/"):
            target = f"xl/{target}"
        return target
    return ""


def _first_non_empty_cell(
    archive: zipfile.ZipFile,
    target: str,
    shared_strings: list[str],
) -> str:
    root = ET.fromstring(archive.read(target))
    row_nodes = root.findall(".//x:sheetData/x:row", NS)
    for row_node in row_nodes:
        for cell in row_node.findall("x:c", NS):
            value = _cell_value(cell, shared_strings=shared_strings)
            if value.strip():
                return value
    return ""


def _cell_value(cell_node: ET.Element, shared_strings: list[str]) -> str:
    cell_type = cell_node.attrib.get("t", "")
    value_node = cell_node.find("x:v", NS)
    if value_node is None:
        inline_node = cell_node.find("x:is", NS)
        if inline_node is None:
            return ""
        return "".join(text_node.text or "" for text_node in inline_node.findall(".//x:t", NS))

    raw = value_node.text or ""
    if cell_type == "s":
        try:
            return shared_strings[int(raw)]
        except (ValueError, IndexError):
            return raw
    return raw
