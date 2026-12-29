#!/usr/bin/env python3
"""Baut kompakte App-JSONs aus KANJIDIC2, JMdict, radicals.json und KanjiVG-Components."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any


def find_existing(explicit: Path | None, *candidates: str) -> Path:
    if explicit is not None:
        if not explicit.exists():
            raise FileNotFoundError(f"Datei nicht gefunden: {explicit}")
        return explicit
    for rel in candidates:
        p = Path(rel)
        if p.exists():
            return p
    raise FileNotFoundError(f"Keine der Dateien gefunden: {candidates}")


def write_compact_json(path: Path, data: Any) -> int:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    path.write_text(payload, encoding="utf-8")
    return len(payload.encode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kanjidic", type=Path, default=None)
    parser.add_argument("--jmdict", type=Path, default=None)
    parser.add_argument("--radicals", type=Path, default=None)
    parser.add_argument("--components", type=Path, default=Path("dist/kanji_components.json"))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--all-kanji", action="store_true", help="Alle ~13.000 KANJIDIC2-Kanji einbinden")
    parser.add_argument("--max-vocab-per-kanji", type=int, default=5)
    args = parser.parse_args()

    kanjidic_path = find_existing(
        args.kanjidic, "raw/kanjidic2-en-3.6.2.json", "kanjidic2-en-3.6.2.json"
    )
    jmdict_path = find_existing(
        args.jmdict, "raw/jmdict-eng-common-3.6.2.json", "jmdict-eng-common-3.6.2.json"
    )
    radicals_path = find_existing(args.radicals, "raw/radicals.json", "radicals.json")
    components_path = find_existing(args.components, "dist/kanji_components.json")

    args.out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Radikale + KRADFILE-Fallback laden
    rad_raw = json.loads(radicals_path.read_text(encoding="utf-8"))
    app_radicals: dict[str, dict[str, Any]] = {}
    for entry in rad_raw.get("radicals", []):
        rchar = entry.get("radical")
        if not rchar:
            continue
        app_radicals[rchar] = {
            "c": rchar,
            "s": entry.get("stroke_count"),
            "kx": entry.get("classical_number"),
            "m": entry.get("meanings") or [],
            "k": entry.get("kanji") or [],
        }
    kanji_to_rad: dict[str, list[str]] = rad_raw.get("kanji_to_radicals", {})

    # 2. KanjiVG-Zerlegung laden
    kvg_data: dict[str, dict[str, Any]] = json.loads(
        components_path.read_text(encoding="utf-8")
    )

    # 3. KANJIDIC2 parsen und zusammenführen
    kdic_raw = json.loads(kanjidic_path.read_text(encoding="utf-8"))
    app_kanji: dict[str, dict[str, Any]] = {}

    for item in kdic_raw.get("characters", []):
        ch = item.get("literal")
        if not ch:
            continue
        misc = item.get("misc") or {}
        grade = misc.get("grade")
        freq = misc.get("frequency")
        jlpt_old = misc.get("jlptLevel")
        stroke_counts = misc.get("strokeCounts") or []
        strokes = stroke_counts[0] if stroke_counts else None

        if not args.all_kanji and grade is None and freq is None and jlpt_old is None:
            continue

        on_readings: list[str] = []
        kun_readings: list[str] = []
        meanings: list[str] = []
        rm = item.get("readingMeaning") or {}
        for grp in rm.get("groups", []):
            for r in grp.get("readings", []):
                rtype = r.get("type")
                val = r.get("value")
                if not val:
                    continue
                if rtype == "ja_on" and val not in on_readings:
                    on_readings.append(val)
                elif rtype == "ja_kun" and val not in kun_readings:
                    kun_readings.append(val)
            for m in grp.get("meanings", []):
                lang = m.get("lang") or "en"
                val = m.get("value")
                if lang == "en" and val and val not in meanings:
                    meanings.append(val)

        # Zerlegung aus KanjiVG (mit Fallback auf KRADFILE aus radicals.json)
        kvg = kvg_data.get(ch)
        if kvg:
            comp_chars = list(
                dict.fromkeys(
                    c["element"]
                    for c in kvg.get("components", [])
                    if c.get("element") and c["element"] != ch
                )
            )
            radical_ids = kvg.get("mapped_radical_ids", [])
            strokes = kvg.get("stroke_count") or strokes
        else:
            comp_chars = kanji_to_rad.get(ch, [])
            radical_ids = []

        app_kanji[ch] = {
            "c": ch,
            "s": strokes,
            "g": grade,
            "f": freq,
            "j": jlpt_old,  # altes JLPT-System 1–4 vor 2010
            "on": on_readings,
            "kun": kun_readings,
            "m": meanings[:6],
            "r": comp_chars,
            "rid": radical_ids,
            "v": [],
        }

    # 4. JMdict-Vokabeln zu den gewählten Kanji zuordnen
    jm_raw = json.loads(jmdict_path.read_text(encoding="utf-8"))
    kanji_vocab_hits: dict[str, list[tuple[int, str]]] = defaultdict(list)
    app_vocab: dict[str, dict[str, Any]] = {}

    for word in jm_raw.get("words", []):
        wid = str(word.get("id", ""))
        kanji_forms = word.get("kanji") or []
        kana_forms = word.get("kana") or []
        if not wid or not kanji_forms or not kana_forms:
            continue

        # Bevorzuge häufige Schreibform
        chosen_k = next((k for k in kanji_forms if k.get("common")), kanji_forms[0])
        ktext = chosen_k.get("text", "")
        matched_kanji = list(dict.fromkeys(c for c in ktext if c in app_kanji))
        if not matched_kanji:
            continue

        # Passende Lesung heraussuchen
        chosen_r = next(
            (
                r
                for r in kana_forms
                if r.get("common")
                and ("*" in (r.get("appliesToKanji") or ["*"]) or ktext in r.get("appliesToKanji", []))
            ),
            kana_forms[0],
        )
        rtext = chosen_r.get("text", "")

        glosses: list[str] = []
        for sense in word.get("sense", []):
            for g in sense.get("gloss", []):
                lang = g.get("lang") or "eng"
                txt = g.get("text")
                if lang in ("eng", "en") and txt and txt not in glosses:
                    glosses.append(txt)
                    if len(glosses) >= 3:
                        break
            if len(glosses) >= 3:
                break
        if not glosses:
            continue

        is_common = 0 if (chosen_k.get("common") or chosen_r.get("common")) else 1
        sort_key = is_common * 100 + len(ktext)

        stored = False
        for ch in matched_kanji:
            hits = kanji_vocab_hits[ch]
            if len(hits) < args.max_vocab_per_kanji:
                hits.append((sort_key, wid))
                stored = True
        if stored:
            app_vocab[wid] = {"id": wid, "w": ktext, "r": rtext, "m": glosses}

    # Referenzen verknüpfen & unreferenzierte Vokabeln nicht mitschleppen
    used_vids: set[str] = set()
    for ch, hits in kanji_vocab_hits.items():
        hits.sort()
        vids = [wid for _, wid in hits[: args.max_vocab_per_kanji]]
        app_kanji[ch]["v"] = vids
        used_vids.update(vids)
    app_vocab = {wid: v for wid, v in app_vocab.items() if wid in used_vids}

    # 5. Kompakt schreiben
    sz_rad = write_compact_json(args.out_dir / "app_radicals.json", app_radicals)
    sz_kan = write_compact_json(args.out_dir / "app_kanji.json", app_kanji)
    sz_voc = write_compact_json(args.out_dir / "app_vocab.json", app_vocab)

    print(
        json.dumps(
            {
                "radicals": len(app_radicals),
                "kanji": len(app_kanji),
                "vocab": len(app_vocab),
                "sizes_kb": {
                    "app_radicals.json": round(sz_rad / 1024, 1),
                    "app_kanji.json": round(sz_kan / 1024, 1),
                    "app_vocab.json": round(sz_voc / 1024, 1),
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
