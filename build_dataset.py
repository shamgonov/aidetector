# -*- coding: utf-8 -*-
"""data/human и data/ai -> data/dataset.jsonl
Рекурсивно обходит папки классов; подтип берётся из подпапки первого уровня:
data/human/poetry -> poetry, data/human/songs -> songs, корень -> mixed.
Для каждого текста считает вектор признаков (features.py) и кладёт в поле "features".
"""
import inspect
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
OUT = DATA / "dataset.jsonl"
LABEL_DIRS = {"human": "human", "ai": "ai"}
SUBTYPES = {"poetry", "songs", "mixed", "blog", "lyrics"}
MIN_LINES, MIN_CHARS, MAX_CHARS = 3, 60, 8000


def _features_fn():
    """Ищет в модуле features функцию, принимающую один строковый аргумент."""
    import features
    for name in ("extract_features", "get_features", "compute_features",
                 "lyric_features", "features_of", "features_for", "analyze", "features"):
        f = getattr(features, name, None)
        if not callable(f):
            continue
        try:
            sig = inspect.signature(f)
        except (ValueError, TypeError):
            continue
        params = list(sig.parameters.values())
        pos = [p for p in params
               if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        var = any(p.kind == p.VAR_POSITIONAL for p in params)
        if len(pos) == 1 and not var:
            return f
    return None


FEAT = _features_fn()


def collect(label_dir: Path):
    rows = []
    for p in sorted(label_dir.rglob("*.txt")):
        if not p.is_file():
            continue
        try:
            raw = p.read_text(encoding="utf-8-sig", errors="ignore")
        except OSError:
            continue
        text = "\n".join(line.strip() for line in raw.splitlines() if line.strip())
        if not (MIN_CHARS <= len(text) <= MAX_CHARS) or text.count("\n") < MIN_LINES:
            continue
        rel = p.relative_to(label_dir)
        subtype = rel.parts[0] if len(rel.parts) > 1 else "mixed"
        if subtype not in SUBTYPES:
            subtype = "mixed"
        feats = FEAT(text) if FEAT is not None else None
        if not isinstance(feats, dict):
            feats = None
        stem = p.stem
        if stem.startswith("bulk_") and stem.count("_") >= 2:
            group = stem.split("_", 2)[2][:40] or stem
        elif len(rel.parts) > 1:
            group = rel.parts[0]
        else:
            group = stem
        rows.append({"text": text, "label": LABEL_DIRS[label_dir.name],
                     "subtype": subtype, "file": rel.as_posix(),
                     "group": group, "features": feats})
    return rows


def main():
    if FEAT is None:
        print("ОШИБКА: в features.py не найдена функция признаков с одним аргументом.")
        try:
            src = (ROOT / "features.py").read_text(encoding="utf-8-sig", errors="ignore")
            defs = [l.strip() for l in src.splitlines() if l.lstrip().startswith("def ")]
            print("Функции, объявленные в features.py:")
            for d in defs:
                print("  ", d)
        except OSError:
            pass
        sys.exit(1)
    rows = []
    for name in ("human", "ai"):
        d = DATA / name
        if d.exists():
            rows.extend(collect(d))
    OUT.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    stats = {}
    for r in rows:
        key = (r["label"], r["subtype"])
        stats[key] = stats.get(key, 0) + 1
    h = sum(v for (lab, _), v in stats.items() if lab == "human")
    a = sum(v for (lab, _), v in stats.items() if lab == "ai")
    nof = sum(1 for r in rows if r["features"] is None)
    parts = [f"{lab}:" + ",".join(f"{sub} {n}" for (l2, sub), n in sorted(stats.items()) if l2 == lab)
             for lab in ("human", "ai")]
    print(f"датасет: human {h}, ai {a}, всего {len(rows)} -> dataset.jsonl")
    for p in parts:
        print("   ", p)
    if nof:
        print(f"   внимание: у {nof} записей не посчитаны признаки")


if __name__ == "__main__":
    main()
