# -*- coding: utf-8 -*-
"""Разбор bulk/poetry_corpus.xml (RuData) -> data/human/poetry_bulk. ЯДРО — не править."""
import io
import re
import sys
from collections import Counter
from pathlib import Path
import xml.etree.ElementTree as ET

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "bulk" / "poetry_corpus.xml"
OUT = ROOT / "data" / "human" / "poetry_bulk"


def load_bytes():
    data = SRC.read_bytes()
    start = data.find(b"<")
    if start > 0:
        print("перед XML лишних байт: {} — обрезаю".format(start))
        data = data[start:]
    m = re.search(rb'encoding\s*=\s*["\']([^"\']+)["\']', data[:200])
    enc = m.group(1).decode("ascii", "replace") if m else "utf-8"
    print("кодировка по декларации: " + enc)
    try:
        data.decode(enc)
    except (UnicodeDecodeError, LookupError):
        for alt in ("utf-8", "cp1251", "koi8-r", "utf-16", "iso8859_5"):
            try:
                data.decode(alt)
                enc = alt
                print("декларация не сработала, определил по факту: " + alt)
                break
            except UnicodeDecodeError:
                continue
    return data.decode(enc, "ignore").encode("utf-8")


def clean_text(t):
    t = re.sub(r"(?i)<\s*(br|/p|p)\b[^>]*>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in t.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def main():
    limit, per_author = 200, 40
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        limit = int(sys.argv[1])
    OUT.mkdir(parents=True, exist_ok=True)
    stream = io.BytesIO(load_bytes())
    saved, seen, per_auth, skips = 0, set(), Counter(), Counter()
    for _, el in ET.iterparse(stream, events=("end",)):
        if el.tag != "item":
            continue
        get = lambda t: (el.findtext(t) or "").strip()
        author, name, text = get("author"), get("name"), clean_text(get("text"))
        el.clear()
        if not text:
            skips["нет текста"] += 1; continue
        if len(text) < 80:
            skips["короче 80 символов"] += 1; continue
        year = None
        for tag in ("date_from", "date_to"):
            m = re.search(r"\d{4}", get(tag))
            if m:
                y = int(m.group())
                year = y if year is None else min(year, y)
        if year and year > 2000:
            skips["позже 2000"] += 1; continue
        key = " ".join(text.lower().split()[:60])
        if key in seen:
            skips["повтор"] += 1; continue
        if per_auth[author or "неизвестен"] >= per_author:
            skips["лимит автора"] += 1; continue
        if saved >= limit:
            skips["лимит общий"] += 1; continue
        seen.add(key); per_auth[author or "неизвестен"] += 1
        slug = re.sub(r"[^\w-]+", "_", (author or "unknown"))[:40]
        fn = OUT / ("bulk_{:04d}_{}.txt".format(saved + 1, slug))
        header = (author + ": " + name + "\n" if author else "") + (name + "\n" if author and name else "")
        (fn).write_text(header + text, encoding="utf-8")
        saved += 1
    print("сохранено: {} файлов -> {}".format(saved, OUT))
    print("авторов задействовано: {}".format(len(per_auth)))
    print("пропущено с причинами:")
    for k, v in skips.most_common():
        print("  {}: {}".format(k, v))


if __name__ == "__main__":
    main()
