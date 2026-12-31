# -*- coding: utf-8 -*-
"""Анализ: какие маркеры реально разделяют классы, а какие мусор.

Использование: analyze.cmd
Сравнивает частоту встречаемости каждого маркера в data/human и data/ai.
diff = частота в ai - частота в human. Положительный diff — рабочий маркер.
"""
import sys
from collections import Counter
from pathlib import Path

from markers import MARKERS, CATEGORY

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent


def read_all(folder):
    texts = []
    d = ROOT / folder
    for f in sorted(d.glob("*.txt")):
        try:
            texts.append(f.read_text(encoding="utf-8").lower())
        except Exception:
            pass
    return texts


def main():
    human = read_all("data/human")
    ai = read_all("data/ai")
    if not human or not ai:
        print("нужны файлы в обеих папках: data/human и data/ai")
        return
    print("human: {} файлов, ai: {} файлов\n".format(len(human), len(ai)))
    rows = []
    for m, w in MARKERS.items():
        fh = sum(1 for t in human if m in t) / len(human)
        fa = sum(1 for t in ai if m in t) / len(ai)
        rows.append((fa - fh, fa, fh, m, w, CATEGORY[m]))
    rows.sort(reverse=True)
    print("{:<28} {:>6} {:>6} {:>7}  {}".format("маркер", "ai%", "hum%", "diff", "кат."))
    print("-" * 60)
    for diff, fa, fh, m, w, cat in rows[:30]:
        if diff > 0 or fa > 0:
            print("{:<28} {:>5.0%} {:>5.0%} {:>+7.0%}  {} w={}".format(m[:28], fa, fh, diff, cat, w))
    dead = [(m, fa, fh) for diff, fa, fh, m, w, c in rows if diff <= 0]
    if dead:
        print("\nмусорные маркеры (не разделяют): " + ", ".join(m for m, _, _ in dead[:10]))


if __name__ == "__main__":
    main()
