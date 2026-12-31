# -*- coding: utf-8 -*-
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from features import extract_features, _end3

FILES = [
    "data/ai/a_017.txt",
    "data/human/poetry_bulk/bulk_0042_Илья_Сельвинский.txt",
]
for f in FILES:
    t = Path(f).read_text(encoding="utf-8")
    x = extract_features(t)
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    print(f)
    print("  строк: {} | std_line_chars: {} | rhyme_ratio: {}".format(
        x["n_lines"], x["std_line_chars"], x["rhyme_ratio"]))
    print("  концы строк (первые 12):", [_end3(l) for l in lines[:12]])
    print()
