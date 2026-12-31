# -*- coding: utf-8 -*-
r"""
clean_songs.py — этап 3 конвейера: разбор сырых страниц singme и чистка корпуса.
Запуск из папки проекта (C:\dev\aidetector):
    python clean_songs.py

v2: читает .html/.htm/.txt, сам определяет формат содержимого
(html / json / чистый текст).
"""

import re
import csv
import json
import hashlib
import html as htmllib
from pathlib import Path
from collections import Counter

BASE = Path(__file__).resolve().parent
RAW_DIR = BASE / "_raw_songs"
CORPUS_DIR = BASE / "data" / "corpus" / "singme"
QUAR_DIR = BASE / "data" / "_quarantine"
REPORT_CSV = BASE / "data" / "audit_report.csv"

MIN_WORDS = 20
INSTRUMENTAL_HINTS = (
    "инструментальная", "instrumental", "инструментал",
    "без слов", "караоке", "минус", "музыка без текста",
)
NOISE_PATTERNS = (
    r"^\s*припев\s*:?\s*$",
    r"^\s*куплет\s*\d*\s*:?\s*$",
    r"^\s*\[(?:chorus|verse|bridge|outro|intro|instrumental|hook|pre-chorus)(?:\s*\d+)?\]\s*$",
    r"^\s*\((?:intro|outro|chorus|verse|bridge|instrumental)(?:\s*\d+)?\)\s*$",
    r"^\s*(?:chorus|verse|bridge|outro|intro|pre-chorus|instrumental|hook)(?:\s*\d+)?\s*:?\s*$",
    r"^[\W_]+$",
)
# служебные строки, которые загрузчик мог писать в начало .txt
META_LINE = re.compile(r"^\s*(?:https?://\S+|#\s*url\s*:|url:\s*|id:\s*)\S*\s*$", re.I)


# ---------------------------------------------------------------- загрузка сырого файла

def read_raw(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace")


def load_page(path: Path):
    """Возвращает (вид_содержимого, html_или_None, список_строк_или_None).

    вид: 'html' | 'json' | 'plain'
    """
    raw = read_raw(path).replace("\r\n", "\n").replace("\r", "\n")
    stripped = raw.lstrip()

    if stripped.startswith("<"):
        return "html", raw, None

    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(raw)
        except Exception:
            obj = None
        if obj is not None:
            lines = extract_from_json(obj)
            if lines is not None:
                return "json", None, lines
            return "json", None, []

    # иначе считаем чистым текстом: выкидываем служебные строки и пустышки
    lines = [ln.strip() for ln in raw.split("\n")]
    lines = [ln for ln in lines if ln and not META_LINE.match(ln) and not is_noise(ln)]
    return "plain", None, lines


def extract_from_json(obj, depth=0):
    """Ищет в json первое длинное строковое значение — кандидат на лирику."""
    if depth > 8:
        return None
    best = None
    if isinstance(obj, dict):
        for key, val in obj.items():
            if isinstance(val, str) and len(val.split()) >= MIN_WORDS:
                k = key.lower()
                if any(t in k for t in ("lyric", "text", "текст")):
                    return val.split("\n")
                if best is None or len(val) > len(best):
                    best = val
            else:
                sub = extract_from_json(val, depth + 1)
                if sub is not None:
                    return sub
        return best.split("\n") if best else None
    if isinstance(obj, list):
        for item in obj:
            sub = extract_from_json(item, depth + 1)
            if sub is not None:
                return sub
    return None


# ---------------------------------------------------------------- разбор HTML

def strip_tags_keep_lines(html_text: str) -> list[str]:
    text = re.sub(r"<script\b.*?</script>", " ", html_text, flags=re.S | re.I)
    text = re.sub(r"<style\b.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<head\b.*?</head>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<(br|/p|/div|/li|/h[1-6]|/tr)\b[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = htmllib.unescape(text)
    text = text.replace("\u00a0", " ")
    lines = []
    for ln in text.split("\n"):
        ln = re.sub(r"\s+", " ", ln).strip().lstrip(">").strip()
        lines.append(ln)
    return lines


def is_noise(line: str) -> bool:
    if not line:
        return True
    for pat in NOISE_PATTERNS:
        if re.match(pat, line, flags=re.I):
            return True
    return False


def grab_balanced(html_text: str, open_match, tag: str) -> str:
    open_pat = re.compile(r"<" + tag + r"\b|</" + tag + r">", re.I)
    depth = 0
    for m in open_pat.finditer(html_text, open_match.start()):
        if m.group(0).lower().startswith("<" + tag):
            depth += 1
        else:
            depth -= 1
        if depth == 0:
            return html_text[open_match.start():m.end()]
    return html_text[open_match.start():]


def try_structured(html_text: str):
    containers = [
        (r'<div[^>]+class="[^"]*(?:lyrics?|song[-_]?text|text-of-song|content-text)[^"]*"', "div"),
        (r"<pre\b", "pre"),
        (r"<article\b", "article"),
    ]
    short_hit = None
    for pat, tag in containers:
        for m in re.finditer(pat, html_text, flags=re.I):
            block = grab_balanced(html_text, m, tag)
            lines = [ln for ln in strip_tags_keep_lines(block) if not is_noise(ln)]
            words = sum(len(ln.split()) for ln in lines)
            if words >= MIN_WORDS:
                return lines, False
            if lines:
                joined = " ".join(lines).lower()
                if any(h in joined for h in INSTRUMENTAL_HINTS):
                    short_hit = joined
    if short_hit:
        return None, True
    return None, False


def try_main_block(html_text: str):
    blocks = re.split(r"<(?:div|section|article|main)\b", html_text, flags=re.I)
    best, best_score = None, -1
    for blk in blocks:
        lines = [ln for ln in strip_tags_keep_lines(blk) if not is_noise(ln)]
        if not lines or len(lines) < 4:
            continue
        words = sum(len(ln.split()) for ln in lines)
        avg = words / len(lines)
        if not (2 <= avg <= 12):
            continue
        if words > best_score:
            best, best_score = lines, words
    if best and best_score >= MIN_WORDS:
        return best
    return None


def extract_lyrics(html_text: str):
    lines, instrumental = try_structured(html_text)
    if lines:
        return lines, "structured"
    if instrumental:
        return [], "instrumental"
    lines = try_main_block(html_text)
    if lines:
        return lines, "heuristic"
    low = htmllib.unescape(re.sub(r"<[^>]+>", " ", html_text)).lower()
    if any(h in low for h in INSTRUMENTAL_HINTS):
        return [], "instrumental"
    return [], "fail"


def normalize_for_dedup(lines):
    joined = " ".join(lines).lower()
    joined = re.sub(r"[^а-яёa-z ]+", " ", joined)
    return re.sub(r"\s+", " ", joined).strip()


# ---------------------------------------------------------------- очистка

def clean_and_classify(lines):
    out = []
    for ln in lines:
        if out and out[-1].lower() == ln.lower() and len(ln) < 60:
            continue
        out.append(ln)
    text = "\n".join(out)
    words = len(text.split())
    if words < MIN_WORDS:
        return out, f"короткий ({words} слов)"
    low = text.lower()
    if any(h in low for h in INSTRUMENTAL_HINTS) and words < 40:
        return out, "инструментал"
    cnt = Counter(ln.lower() for ln in out if len(ln.split()) >= 2)
    if cnt:
        top, top_n = cnt.most_common(1)[0]
        if top_n / max(1, len(out)) > 0.6:
            return out, f"повторы ({top_n}/{len(out)} строк)"
    return out, None


# ---------------------------------------------------------------- основной проход

def main():
    if not RAW_DIR.exists():
        print(f"Не нашёл папку {RAW_DIR}")
        return
    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    QUAR_DIR.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in RAW_DIR.iterdir()
                   if p.suffix.lower() in (".html", ".htm", ".txt"))
    skipped = sorted(p for p in RAW_DIR.iterdir()
                     if p.is_file() and p.suffix.lower() not in (".html", ".htm", ".txt"))
    print(f"Найдено сырых страниц: {len(files)}"
          + (f" (пропущено прочих файлов: {len(skipped)})" if skipped else ""))

    rows = []
    seen_hashes = {}
    n_ok = n_fail = n_dup = 0
    quarantine_counts = {}

    for idx, path in enumerate(files, 1):
        try:
            kind, html_text, plain_lines = load_page(path)
        except Exception as e:
            rows.append([path.name, "error_read", str(e)[:80], 0, ""])
            n_fail += 1
            continue

        if kind == "html":
            lines, method = extract_lyrics(html_text)
        else:
            lines, method = (plain_lines or []), f"{kind}-прямой"

        if not lines:
            dest = QUAR_DIR / ("instrumental" if method == "instrumental" else "unparsed")
            dest.mkdir(exist_ok=True, parents=True)
            (dest / (path.stem + ".txt")).write_text(
                read_raw(path), encoding="utf-8", errors="replace")
            reason = "инструментал" if method == "instrumental" else "текст не найден"
            rows.append([path.name, "fail", reason, 0, method])
            qk = "instrumental" if method == "instrumental" else "unparsed"
            quarantine_counts[qk] = quarantine_counts.get(qk, 0) + 1
            n_fail += 1
            continue

        out, reason = clean_and_classify(lines)
        text = "\n".join(out)
        words = len(text.split())
        digest = hashlib.md5(normalize_for_dedup(out).encode("utf-8")).hexdigest()

        if reason:
            dest = QUAR_DIR / reason.split(" ")[0]
            dest.mkdir(exist_ok=True, parents=True)
            (dest / (path.stem + ".txt")).write_text(text, encoding="utf-8")
            rows.append([path.name, "quarantine", reason, words, method])
            n_fail += 1
            qk = reason.split(" ")[0]
            quarantine_counts[qk] = quarantine_counts.get(qk, 0) + 1
        elif digest in seen_hashes:
            dest = QUAR_DIR / "duplicates"
            dest.mkdir(exist_ok=True, parents=True)
            (dest / (path.stem + ".txt")).write_text(text, encoding="utf-8")
            rows.append([path.name, "duplicate", f"копия {seen_hashes[digest]}", words, method])
            n_dup += 1
            quarantine_counts["duplicates"] = quarantine_counts.get("duplicates", 0) + 1
        else:
            seen_hashes[digest] = path.name
            header = (
                f"# класс: неизвестен (разметит человек)\n"
                f"# источник: singme\n"
                f"# файл-исходник: {path.name}\n"
                f"# метод разбора: {method}\n"
                f"# слов: {words}\n"
            )
            (CORPUS_DIR / (path.stem + ".txt")).write_text(header + "\n" + text, encoding="utf-8")
            rows.append([path.name, "ok", "", words, method])
            n_ok += 1

        if idx % 500 == 0:
            print(f"  ...обработано {idx}/{len(files)}")

    with open(REPORT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["файл", "статус", "причина/копия", "слов", "метод"])
        w.writerows(rows)

    ok_words = sorted(int(r[3]) for r in rows if r[1] == "ok")
    print("\n===== СВОДКА =====")
    print(f"Всего страниц:        {len(files)}")
    print(f"Чистых текстов:       {n_ok}")
    print(f"В карантин:           {n_fail}")
    print(f"  дубликаты:          {n_dup}")
    for k, v in quarantine_counts.items():
        if k != "duplicates":
            print(f"  {k:<20}{v}")
    if ok_words:
        print(f"\nДлина чистых текстов (слов): мин {ok_words[0]}, медиана "
              f"{ok_words[len(ok_words) // 2]}, макс {ok_words[-1]}")
        buckets = [0] * 5
        for wcount in ok_words:
            buckets[min(4, wcount // 100)] += 1
        labels = ["20-99", "100-199", "200-299", "300-399", "400+"]
        print("Распределение по длинам:")
        for lab, b in zip(labels, buckets):
            print(f"  {lab:<9}{b}")


if __name__ == "__main__":
    main()
