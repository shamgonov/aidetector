# -*- coding: utf-8 -*-
"""База маркеров ИИ-лирики. КАСТОМНАЯ ЗОНА — правится свободно, работает без переобучения.

Базовые маркеры вшиты ниже. Кастомные добавляются скриптом:
    add_marker.cmd "фраза" [вес] [категория]
и лежат в data/custom_markers.json (перекрывают базу при совпадении фразы).
Веса: 1 — слабый сигнал, 2 — заметный, 3 — сильный, 5 — улика копипаста.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CUSTOM_PATH = ROOT / "data" / "custom_markers.json"

# ---------------------------------------------------------------- база маркеров
BASE_MARKERS = {
    # --- канцелярит и служебные обороты ---
    "важно отметить": 3.0,
    "стоит отметить": 3.0,
    "следует отметить": 3.0,
    "необходимо подчеркнуть": 3.0,
    "кроме того": 2.0,
    "более того": 2.0,
    "таким образом": 2.0,
    "в заключение": 3.0,
    "подводя итог": 3.0,
    "в современном мире": 3.0,
    "в наше время": 2.5,
    "открывает новые горизонты": 3.0,
    "играет ключевую роль": 3.0,
    "играет важную роль": 2.5,
    "не секрет, что": 2.0,
    "с другой стороны": 1.5,
    "в конечном итоге": 2.0,
    "стоит учитывать": 2.0,
    "безусловно": 2.0,
    "несомненно": 2.0,
    "данный ": 1.0,
    "осуществлять": 2.0,
    "является одним из": 2.0,
    "существует множество": 2.0,
    "не только": 1.5,
    "с одной стороны": 1.5,
    "при этом": 1.0,
    "в первую очередь": 1.5,
    "не менее важным является": 3.0,

    # --- русские песенные штампы ---
    "неоновый свет": 2.0,
    "неоновый рассвет": 2.5,
    "эхо в ночи": 2.5,
    "танцует темнота": 2.5,
    "города спят": 2.0,
    "свет в конце тоннеля": 2.0,
    "огонь в груди": 2.5,
    "сердце бьётся": 2.0,
    "в такт сердцу": 2.0,
    "шёпот дождя": 2.5,
    "шёпот ветра": 2.0,
    "звёзды над нами": 2.0,
    "разбиты мечты": 2.0,
    "осколки прошлого": 2.5,
    "пепел надежды": 2.5,
    "плачет дождь": 2.0,
    "плачут дожди": 2.0,
    "тени прошлого": 2.0,
    "песня души": 2.0,
    "время лечит": 1.5,
    "в сердце огонь": 2.5,
    "на крыльях ночи": 2.5,
    "музыка ночи": 2.0,
    "танцуй со мной": 1.5,
    "горит в ночи": 2.0,
    "гонка за мечтой": 2.0,
    "до самого рассвета": 1.5,
    "в ритме дождя": 2.0,

    # --- английские штампы ---
    "neon lights": 2.0,
    "echoes of": 2.0,
    "rise above": 2.0,
    "concrete jungle": 2.5,
    "story unfolds": 2.5,
    "chasing dreams": 2.0,
    "shadows dance": 2.5,
    "heart on fire": 2.0,
    "broken wings": 2.0,
    "endless night": 2.0,
    "city lights": 1.5,
    "we will rise": 2.0,

    # --- улики копипаста (самые сильные) ---
    "конечно! вот": 5.0,
    "конечно, вот": 5.0,
    "вот ваш текст": 5.0,
    "вот исправленный": 5.0,
    "надеюсь, это поможет": 5.0,
    "если нужно, могу": 4.0,
    "utm_source=chatgpt": 5.0,
    "turn0search": 5.0,
    "как языковая модель": 4.0,
    "**": 1.0,
}

# тупые рифмы: пары, после которых веет генерацией
DUMB_RHYME_PAIRS = [
    ("любовь", "кровь"),
    ("слёзы", "морозы"),
    ("глаза", "гроза"),
    ("плачет", "значит"),
    ("снова", "слово"),
    ("тумане", "обмане"),
    ("море", "горе"),
    ("рай", "играй"),
    ("рядом", "взглядом"),
    ("пусть", "грусть"),
]

VERB_ENDINGS = ("ать", "ять", "еть", "ить", "ыть", "оть", "уть")


def _load_custom():
    if CUSTOM_PATH.exists():
        try:
            raw = json.loads(CUSTOM_PATH.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    else:
        raw = {}
    return raw


def _rebuild():
    MARKERS.clear()
    CATEGORY.clear()
    for m, w in BASE_MARKERS.items():
        MARKERS[m] = float(w)
        CATEGORY[m] = "база"
    for m, v in _load_custom().items():
        MARKERS[m.lower()] = float(v["w"])
        CATEGORY[m.lower()] = v.get("cat", "кастом")


MARKERS = {}
CATEGORY = {}
_rebuild()


def add_marker(phrase, weight=2.0, category="кастом"):
    """Добавить/обновить кастомный маркер. Работает сразу, без обучения."""
    p = phrase.strip().lower()
    if not p:
        return "пустая фраза — не добавлено"
    custom = _load_custom()
    custom[p] = {"w": float(weight), "cat": category}
    CUSTOM_PATH.parent.mkdir(parents=True, exist_ok=True)
    CUSTOM_PATH.write_text(
        json.dumps(custom, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _rebuild()
    return "добавлено: '{}' (вес {}, категория {})".format(p, weight, category)


def remove_marker(phrase):
    p = phrase.strip().lower()
    custom = _load_custom()
    if p in custom:
        del custom[p]
        CUSTOM_PATH.write_text(
            json.dumps(custom, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _rebuild()
        return "удалено: {}".format(p)
    return "'{}' не найден среди кастомных (базовый можно заблокировать, добавив с весом 0)".format(p)


def score(text):
    """Суммарный маркерный балл текста."""
    t = text.lower()
    hits = []
    for m, w in MARKERS.items():
        c = t.count(m)
        if c:
            hits.append((m, w, c))
    total = sum(w * c for _, w, c in hits)
    words = max(len(re.findall(r"[а-яёa-z]+", t)), 1)
    return {
        "score": round(total, 2),
        "density": round(total / words * 100, 2),
        "hits": hits,
    }


def dumb_rhymes(text):
    """Число тупых рифм: заданные пары + одинаковые глагольные концовки соседних строк."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    ends = []
    for l in lines:
        ws = re.findall(r"[а-яёa-z]+", l.lower())
        ends.append(ws[-1] if ws else "")
    pairs = list(zip(ends, ends[1:]))
    n = 0
    for a, b in pairs:
        if not a or not b:
            continue
        if a == b:
            continue
        if (a, b) in DUMB_RHYME_PAIRS or (b, a) in DUMB_RHYME_PAIRS:
            n += 1
        elif (
            a.endswith(VERB_ENDINGS)
            and b.endswith(VERB_ENDINGS)
            and a[-3:] == b[-3:]
        ):
            n += 1
    return n
