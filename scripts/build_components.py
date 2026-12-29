#!/usr/bin/env python3
"""Mappt KanjiVG-Komponenten (kvg:element / kvg:original) auf Kanji-alive-IDs."""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

# Optionale manuelle Korrekturen für visuelle Varianten, die NFKC nicht faltet
# (z. B. wenn KanjiVG U+4EBB '亻' nutzt, Kanji alive aber U+2E85 '⺅' führt).
ELEMENT_ALIASES: dict[str, str] = {}

KANJI_ID_RE = re.compile(r"kanji_([0-9a-fA-F]{4,6})(?:-(.+))?$")
HEX_CP_RE = re.compile(r"(?:U\+|0x)?([0-9A-Fa-f]{4,6})\b")


def local_name(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def get_attrs(elem: ET.Element) -> dict[str, str]:
    return {local_name(k): v for k, v in elem.attrib.items()}


def normalize_header(name: str) -> str:
    return re.sub(r"[\s_\-#]+", "", name.strip().lower())


def pick_column(
    fieldnames: list[str],
    candidates: list[str],
    *,
    required: bool = False,
    label: str = "",
) -> str | None:
    norm_map = {normalize_header(f): f for f in fieldnames}
    for cand in candidates:
        key = normalize_header(cand)
        if key in norm_map:
            return norm_map[key]
    for cand in candidates:
        key = normalize_header(cand)
        hits = [orig for norm, orig in norm_map.items() if key in norm]
        if len(hits) == 1:
            return hits[0]
    if required:
        raise ValueError(
            f"Spalte '{label}' nicht gefunden. Verfügbare Spalten: {fieldnames}"
        )
    return None


def parse_codepoints(raw: str) -> list[str]:
    """Wandelt z. B. 'U+2E85', '2F08' oder 'U+4EBA, U+2E85' in Zeichen um."""
    chars: list[str] = []
    if not raw:
        return chars
    for m in HEX_CP_RE.finditer(raw):
        cp = int(m.group(1), 16)
        if cp <= 0x10FFFF:
            chars.append(chr(cp))
    return chars


def read_csv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        lines = f.read().splitlines(keepends=True)
    start = next((i for i, line in enumerate(lines) if line.strip()), None)
    if start is None:
        raise ValueError(f"Keine Spaltenköpfe in {path} (Datei ist leer)")
    reader = csv.DictReader(lines[start:])
    if not reader.fieldnames:
        raise ValueError(f"Keine Spaltenköpfe in {path}")
    return list(reader.fieldnames), list(reader)


def load_radicals(
    ids_csv: Path,
    meta_csv: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, str], dict[str, str]]:
    """Lädt Kanji-alive-IDs und baut exakte sowie NFKC-normalisierte Lookups."""
    id_fields, id_rows = read_csv_rows(ids_csv)

    col_id = pick_column(
        id_fields, ["id", "radicalid", "rowid", "uid", "key"], required=True, label="ID"
    )
    col_char = pick_column(
        id_fields,
        ["radical", "character", "char", "glyph", "form", "symbol"],
        required=False,
    )
    col_cp = pick_column(
        id_fields,
        ["codepoint", "unicode", "unicodecodepoint", "hex", "code"],
        required=False,
    )
    col_kx = pick_column(
        id_fields, ["kangxi", "kangxinumber", "kangxino", "number"], required=False
    )
    col_var = pick_column(
        id_fields, ["variantof", "variantofid", "parentid", "baseid"], required=False
    )

    if not col_char and not col_cp:
        raise ValueError(
            f"Weder Zeichen- noch Codepoint-Spalte erkannt in {ids_csv}. "
            f"Gefundene Spalten: {id_fields}"
        )

    meta_rows: list[dict[str, str]] = []
    meta_fields: list[str] = []
    if meta_csv:
        meta_fields, meta_rows = read_csv_rows(meta_csv)
        if len(meta_rows) != len(id_rows):
            print(
                f"[WARN] Zeilenanzahl weicht ab (ids={len(id_rows)}, meta={len(meta_rows)}). "
                "Metadaten-Merge über Zeilenindex wird übersprungen."
            )
            meta_rows = []

    col_meaning = pick_column(meta_fields, ["meaning", "meanings"], required=False) if meta_rows else None
    col_reading = pick_column(meta_fields, ["reading", "readingj"], required=False) if meta_rows else None
    col_imp = pick_column(meta_fields, ["importance"], required=False) if meta_rows else None
    col_orig = pick_column(meta_fields, ["origin"], required=False) if meta_rows else None
    col_pos = pick_column(meta_fields, ["position"], required=False) if meta_rows else None

    entries: dict[str, dict[str, Any]] = {}
    idx_exact: dict[str, str] = {}
    idx_nfkc: dict[str, str] = {}

    def register(table: dict[str, str], key: str, rid: str, is_variant: bool) -> None:
        if not key:
            return
        if key not in table:
            table[key] = rid
        elif not is_variant and entries[table[key]]["is_variant"]:
            # Stammform gegenüber Variante bevorzugen
            table[key] = rid

    for i, row in enumerate(id_rows):
        rid = (row.get(col_id) or "").strip()
        if not rid:
            continue

        variant_of = (row.get(col_var) or "").strip() if col_var else ""
        is_variant = bool(variant_of)

        chars: list[str] = []
        if col_char:
            raw_c = (row.get(col_char) or "").strip()
            if raw_c:
                chars.append(raw_c)
        if col_cp:
            for ch in parse_codepoints((row.get(col_cp) or "").strip()):
                if ch not in chars:
                    chars.append(ch)

        entry: dict[str, Any] = {
            "id": rid,
            "chars": chars,
            "kangxi_number": (row.get(col_kx) or "").strip() if col_kx else None,
            "variant_of": variant_of or None,
            "is_variant": is_variant,
        }

        if meta_rows:
            m = meta_rows[i]
            if col_meaning:
                entry["meaning"] = (m.get(col_meaning) or "").strip() or None
            if col_reading:
                entry["reading"] = (m.get(col_reading) or "").strip() or None
            if col_imp:
                entry["importance"] = (m.get(col_imp) or "").strip() or None
            if col_orig:
                entry["origin"] = (m.get(col_orig) or "").strip() or None
            if col_pos:
                entry["position"] = (m.get(col_pos) or "").strip() or None

        entries[rid] = entry

    # Zweiter Pass, damit entries[table[key]] beim Überschreiben sicher existiert
    for rid, entry in entries.items():
        for ch in entry["chars"]:
            if len(ch) != 1:
                continue
            register(idx_exact, ch, rid, entry["is_variant"])
            nfkc = unicodedata.normalize("NFKC", ch)
            register(idx_nfkc, nfkc, rid, entry["is_variant"])

    return entries, idx_exact, idx_nfkc


def resolve_radical(
    element: str,
    original: str | None,
    idx_exact: dict[str, str],
    idx_nfkc: dict[str, str],
) -> tuple[str | None, str]:
    el = ELEMENT_ALIASES.get(element, element)
    if el in idx_exact:
        return idx_exact[el], "element_exact"
    el_nfkc = unicodedata.normalize("NFKC", el)
    if el_nfkc in idx_nfkc:
        return idx_nfkc[el_nfkc], "element_nfkc"
    if original:
        orig = ELEMENT_ALIASES.get(original, original)
        if orig in idx_exact:
            return idx_exact[orig], "original_exact"
        orig_nfkc = unicodedata.normalize("NFKC", orig)
        if orig_nfkc in idx_nfkc:
            return idx_nfkc[orig_nfkc], "original_nfkc"
    return None, "unmapped"


def count_paths(node: ET.Element) -> int:
    return sum(1 for desc in node.iter() if local_name(desc.tag) == "path")


def extract_kanji_components(
    root_group: ET.Element,
    idx_exact: dict[str, str],
    idx_nfkc: dict[str, str],
) -> list[dict[str, Any]]:
    raw_items: list[dict[str, Any]] = []
    part_index: dict[tuple[str, str | None, str | None], int] = {}

    def walk(node: ET.Element, depth: int) -> None:
        for child in node:
            if local_name(child.tag) != "g":
                continue
            attrs = get_attrs(child)
            element = attrs.get("element")
            if not element:
                # Reiner Struktur-Container ohne kvg:element
                walk(child, depth)
                continue

            original = attrs.get("original")
            position = attrs.get("position")
            radical_type = attrs.get("radical")
            part = attrs.get("part")
            number = attrs.get("number")
            strokes = count_paths(child)

            if part:
                merge_key = (element, original, number)
                if merge_key in part_index:
                    existing = raw_items[part_index[merge_key]]
                    existing["stroke_count"] += strokes
                    if position and position not in existing["positions"]:
                        existing["positions"].append(position)
                    if radical_type and not existing["radical_type"]:
                        existing["radical_type"] = radical_type
                    walk(child, depth + 1)
                    continue
                part_index[merge_key] = len(raw_items)

            rid, match_via = resolve_radical(element, original, idx_exact, idx_nfkc)
            raw_items.append(
                {
                    "element": element,
                    "original": original,
                    "positions": [position] if position else [],
                    "radical_type": radical_type,
                    "stroke_count": strokes,
                    "depth": depth,
                    "radical_id": rid,
                    "match_via": match_via,
                }
            )
            walk(child, depth + 1)

    walk(root_group, depth=1)
    return raw_items


def load_kanji_filter(path: Path | None) -> set[str] | None:
    if not path:
        return None
    text = path.read_text(encoding="utf-8-sig").strip()
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        if isinstance(data, list):
            return {str(x).strip() for x in data if str(x).strip()}
        if isinstance(data, dict):
            return {str(k).strip() for k in data.keys()}
    return {ch for ch in text if not ch.isspace() and ch != ","}


def open_xml_stream(path: Path):
    return gzip.open(path, "rb") if path.suffix.lower() == ".gz" else path.open("rb")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Mappt KanjiVG-Komponenten auf Kanji-alive-Radikal-IDs."
    )
    parser.add_argument("--kanjivg", type=Path, required=True, help="Pfad zu kanjivg-20260714.xml.gz (.xml)")
    parser.add_argument("--radicals-ids", type=Path, required=True, help="Pfad zu japanese-radicals-ids.csv")
    parser.add_argument("--radicals-meta", type=Path, default=None, help="Optional: japanese-radicals.csv")
    parser.add_argument("--kanji-filter", type=Path, default=None, help="Optional: TXT/JSON mit Ziel-Kanji (z. B. JLPT N5-N1)")
    parser.add_argument("--include-variants", action="store_true", help="Auch KanjiVG-Varianten (z. B. -Kaisho) verarbeiten")
    parser.add_argument("--out-dir", type=Path, default=Path("out"), help="Ausgabeordner")
    args = parser.parse_args()

    entries, idx_exact, idx_nfkc = load_radicals(args.radicals_ids, args.radicals_meta)
    kanji_filter = load_kanji_filter(args.kanji_filter)
    print(f"Geladene Kanji-alive-Radikale: {len(entries)}")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    with open_xml_stream(args.kanjivg) as fh:
        tree = ET.parse(fh)
    xml_root = tree.getroot()

    kanji_out: dict[str, dict[str, Any]] = {}
    match_stats: Counter[str] = Counter()
    unmapped_agg: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "originals": set(), "positions": set(), "sample_kanji": []}
    )

    for node in xml_root.iter():
        if local_name(node.tag) != "kanji":
            continue
        kid = node.attrib.get("id", "")
        m = KANJI_ID_RE.search(kid)
        if not m:
            continue
        hex_code, variant = m.group(1), m.group(2)
        if variant and not args.include_variants:
            continue

        kanji_char = chr(int(hex_code, 16))
        if kanji_filter is not None and kanji_char not in kanji_filter:
            continue

        # Äußerste <g>-Gruppe repräsentiert das Kanji selbst
        outer_g = next((c for c in node if local_name(c.tag) == "g"), None)
        if outer_g is None:
            continue

        components = extract_kanji_components(outer_g, idx_exact, idx_nfkc)
        for comp in components:
            match_stats[comp["match_via"]] += 1
            if comp["match_via"] == "unmapped":
                el = comp["element"]
                bucket = unmapped_agg[el]
                bucket["count"] += 1
                if comp["original"]:
                    bucket["originals"].add(comp["original"])
                bucket["positions"].update(comp["positions"])
                if len(bucket["sample_kanji"]) < 10 and kanji_char not in bucket["sample_kanji"]:
                    bucket["sample_kanji"].append(kanji_char)

        key = f"{kanji_char}-{variant}" if variant else kanji_char
        mapped_ids = list(
            dict.fromkeys(c["radical_id"] for c in components if c["radical_id"])
        )
        kanji_out[key] = {
            "kanji": kanji_char,
            "codepoint": f"U+{hex_code.upper()}",
            "stroke_count": count_paths(outer_g),
            "mapped_radical_ids": mapped_ids,
            "components": components,
        }

    unmapped_list = sorted(
        (
            {
                "element": el,
                "codepoint": f"U+{ord(el):04X}" if len(el) == 1 else None,
                "count": data["count"],
                "originals": sorted(data["originals"]),
                "positions": sorted(data["positions"]),
                "sample_kanji": data["sample_kanji"],
            }
            for el, data in unmapped_agg.items()
        ),
        key=lambda x: x["count"],
        reverse=True,
    )

    total_components = sum(match_stats.values())
    report = {
        "kanji_processed": len(kanji_out),
        "radicals_loaded": len(entries),
        "total_component_occurrences": total_components,
        "match_breakdown": dict(match_stats),
        "unique_unmapped_elements": len(unmapped_list),
    }

    (args.out_dir / "kanji_components.json").write_text(
        json.dumps(kanji_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.out_dir / "unmapped_components.json").write_text(
        json.dumps(unmapped_list, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (args.out_dir / "mapping_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
