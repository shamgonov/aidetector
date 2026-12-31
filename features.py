# -*- coding: utf-8 -*-
"""Признаки лирики: ритм, рифма, повторы, штампы. ЯДРО — не править руками."""
import re
import statistics as st

from markers import score, dumb_rhymes

VOWELS = set("аеёиоуыэюяaeiouy")


def _syllables(line):
    return sum(1 for ch in line.lower() if ch in VOWELS)


def _words(line):
    return re.findall(r"[а-яёa-z]+", line.lower())


def _end3(line):
    ws = _words(line)
    return ws[-1][-3:] if ws else ""


_CONSONANTS = "бвгджзйклмнпрстфхцчшщ"


def _consonant_close(a, b):
    """Согласные корда: два конца рифмуются, если совпадает последняя
    согласная или обе согласные последних трёх символов близки."""
    if not a or not b:
        return False
    if a == b:
        return False  # точное совпадение уже учтено выше
    ca = [ch for ch in a if ch in _CONSONANTS]
    cb = [ch for ch in b if ch in _CONSONANTS]
    if not ca or not cb:
        return False
    if ca[-1] == cb[-1]:
        return True
    return len(ca) >= 2 and len(cb) >= 2 and ca[-2:] == cb[-2:]


def extract_features(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    n = len(lines)
    lens = [len(l) for l in lines] or [0]
    wcounts = [len(l.split()) for l in lines] or [0]
    syl = [_syllables(l) for l in lines] or [0]
    words = _words(text)
    wc = len(words) or 1
    word_lens = [len(w) for w in words] or [0]
    ttr = len(set(words)) / wc
    rep_lines = 1 - len(set(l.lower() for l in lines)) / n if n else 0.0
    ends = [_end3(l) for l in lines]
    pairs = sum(
        1 for i in range(n - 1)
        if ends[i] and ((i + 1 < n and (ends[i] == ends[i + 1]
                        or _consonant_close(ends[i], ends[i + 1])))
                        or (i + 2 < n and (ends[i] == ends[i + 2]
                        or _consonant_close(ends[i], ends[i + 2]))))
    )
    rhyme_ratio = pairs / (n - 1) if n > 1 else 0.0
    punct_end = sum(1 for l in lines if l and l[-1] in ".,!?;:—-…") / n if n else 0.0
    s = score(text)

    return {
        "n_lines": float(n),
        "avg_line_chars": round(st.mean(lens), 2),
        "std_line_chars": round(st.pstdev(lens), 2) if n > 1 else 0.0,
        "avg_words_line": round(st.mean(wcounts), 2),
        "std_words_line": round(st.pstdev(wcounts), 2) if n > 1 else 0.0,
        "avg_syll_line": round(st.mean(syl), 2),
        "std_syll_line": round(st.pstdev(syl), 2) if n > 1 else 0.0,
        "avg_word_len": round(st.mean(word_lens), 2),
        "ttr": round(ttr, 3),
        "rep_lines": round(rep_lines, 3),
        "rhyme_ratio": round(rhyme_ratio, 3),
        "dumb_rhyme_count": float(dumb_rhymes(text)),
        "marker_score": s["score"],
        "marker_density": s["density"],
        "marker_hits_n": float(len(s["hits"])),
        "punct_end_ratio": round(punct_end, 3),
    }


FEATURE_KEYS = sorted(extract_features("тест").keys())
