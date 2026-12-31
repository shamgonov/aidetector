# -*- coding: utf-8 -*-
"""collect_songs_bulk: открытые песенники (lib.ru) -> отдельные файлы песен.

Источники — открытые песенники lib.ru/KSP (тексты с аккордами):
  shlqg50.txt — советская музыка 30-70-х
  shlqg80.txt — шлягеры 80-х
  romansy.txt — романсы
Песни кладутся в data/human/songs_bulk, отдельно от songs и poetry.
"""
import re
import sys
from pathlib import Path
from urllib.request import Request, urlopen

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "human" / "songs_bulk"
BASE = "https://lib.ru/KSP/"

SOURCES = ["shlqg50.txt", "shlqg80.txt", "romansy.txt"]

CYR = re.compile(r"[а-яё]", re.I)
CHORD_TOKEN = re.compile(r"^[A-H][#b]?[a-zA-Z0-9+/#-]{0,8}$")
KEYWORDS = re.compile(r"слова|муз\.|музыка|народн|к/ф|из репертуара|перевод|цитируется", re.I)
AUTHOR = re.compile(r"[А-ЯЁ]\.\s?[А-ЯЁ][а-я\-]+|^[А-ЯЁ][а-яё\-]{2,}\s[А-ЯЁ][а-яё\-]+$")
LEAD_CHORDS = re.compile(r"^(?:[A-H][#b]?[a-zA-Z0-9+/#-]{0,8}\s+){1,6}(?=[а-яёА-ЯЁ«\"])")


def clean_parens(line):
    return re.sub(r"\([^)]*\)", " ", line)


def is_chord_line(line):
    core = clean_parens(line)
    if CYR.search(core):
        return False
    tokens = core.split()
    if not tokens:
        return False
    good = sum(1 for t in tokens if CHORD_TOKEN.match(t))
    return good >= max(1, int(0.7 * len(tokens)))


def is_tab_line(line):
    return line.count("|") >= 3 or bool(re.search(r"\d{4,}", line))


def strip_leading_chords(line):
    return LEAD_CHORDS.sub("", line)


def is_title(line, prev_chord, next_line):
    line = line.lstrip("- ").strip()
    core = clean_parens(line)
    if not core.strip() or not CYR.search(core):
        return False
    if len(core) > 140 or line.startswith(("From:", "http")):
        return False
    if is_chord_line(core):
        return False
    if prev_chord:
        return False  # после аккордовой строки идут слова, не заголовок
    if KEYWORDS.search(core) or AUTHOR.search(core):
        return True
    # короткая строка без знака препинания в конце, за ней аккорды
    if (next_line and is_chord_line(next_line) and len(core) <= 60
            and not core.rstrip().endswith(tuple(".!?…,:;"))):
        return True
    return False


def clean_body(lines):
    out = []
    for raw in lines:
        line = raw.rstrip()
        if is_chord_line(line) or is_tab_line(line):
            continue
        line = strip_leading_chords(line)
        if not CYR.search(clean_parens(line)):
            continue
        out.append(line.strip())
    return [l for l in out if l]


def slug(title, n):
    t = re.sub(r"[^\wа-яё\- ]", "", title, flags=re.I).strip().lower()
    t = re.sub(r"[\s\-]+", "_", t)[:48].strip("_")
    return "bulk_{:02d}_{}".format(n, t or "song")


def parse(text):
    lines = text.splitlines()
    songs = []
    title, body, prev_chord = None, [], False
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line or line.startswith(("Популярность:", "Last-modified:")):
            continue
        nxt = ""
        for j in range(i + 1, len(lines)):
            if lines[j].strip():
                nxt = lines[j].strip()
                break
        if title is not None and is_title(line, prev_chord, nxt):
            if body:
                songs.append((title, body))
            title, body = line, []
        elif title is None:
            if is_title(line, prev_chord, nxt):
                title, body = line, []
        else:
            body.append(line)
        prev_chord = is_chord_line(line)
    if title and body:
        songs.append((title, body))
    return songs


def download(url):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = urlopen(req, timeout=30).read()
    for enc in ("koi8-r", "cp1251", "utf-8"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("koi8-r", errors="replace")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    seen = set()
    for d in [ROOT / "data" / "human" / "songs", OUT]:
        if d.exists():
            for f in d.glob("*.txt"):
                t = f.read_text(encoding="utf-8", errors="replace")
                seen.add(" ".join(t.lower().split()[:60]))
    total = 0
    for name in SOURCES:
        try:
            text = download(BASE + name)
        except Exception as e:
            print("[skip] {}: {}".format(name, e))
            continue
        songs = parse(text)
        saved = 0
        for title, body in songs:
            body = clean_body(body)
            if len(body) < 4 or sum(len(l) for l in body) < 150:
                continue
            text_norm = " ".join(" ".join(body).lower().split()[:60])
            if text_norm in seen:
                continue
            seen.add(text_norm)
            fn = OUT / "{}.txt".format(slug(title, total + saved + 1))
            fn.write_text(title[:200] + "\n\n" + "\n".join(body) + "\n", encoding="utf-8")
            saved += 1
        total += saved
        print("[{}] заголовков: {}, сохранено: {}".format(name, len(songs), saved))
    print("done. всего песен в songs_bulk: {}".format(total))


if __name__ == "__main__":
    main()
