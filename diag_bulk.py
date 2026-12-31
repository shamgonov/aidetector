# -*- coding: utf-8 -*-
"""Диагностика корпуса стихов: формат, кодировка, теги."""
from pathlib import Path
import re
from collections import Counter

p = Path("bulk") / "poetry_corpus.xml"
data = p.read_bytes()
print("файл:", p.resolve(), "| байт:", len(data))

head = data[:900]
for enc in ("utf-8", "cp1251"):
    try:
        print("--- первые 900 символов ({}) ---".format(enc))
        print(head.decode(enc))
        break
    except UnicodeDecodeError:
        continue

sample = data[:5_000_000].decode("utf-8", "ignore")
print("--- частые открывающие теги ---")
for tag, n in Counter(re.findall(r"<([a-zA-Z_][a-zA-Z0-9_]*)", sample)).most_common(15):
    print("  <{}>: {}".format(tag, n))
print("--- прочие маркеры ---")
for pat in ["\"year\"", "\"text\"", "\"title\"", "\"author\"",
            "<poem", "<item", "jsonl", "\n{"]:
    print("  {!r}: {}".format(pat, sample.count(pat)))
