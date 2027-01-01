# -*- coding: utf-8 -*-
"""Станок разметки — детектор ИИ-песен.

Полная сборка: категории, метки, пары, строка/строфа, undo, отчёт,
библиотека фраз, окно «База» с вердиктами и импортом папки, слежение
за буфером обмена с окном быстрой сортировки, глобальные хоткеи.
"""
import ast
import csv
import functools
import hashlib
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
import datetime
from bisect import bisect_right
from pathlib import Path

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from tkinter import font as tkfont

try:
    import keyboard as _kb  # noqa: N811
except Exception:
    _kb = None

try:  # трей: необязательная зависимость, при отсутствии тихо деградируем
    import pystray as _pystray  # noqa: N811
    from PIL import Image as _PILImage  # noqa: N811
    _TRAY_OK = True
except Exception:
    _pystray = None
    _PILImage = None
    _TRAY_OK = False

import marker_base as mb  # база маркеров, датасеты, индекс вхождений (чистая логика)

try:
    import perf_profile as perf
except Exception:  # профилирование необязательно
    class _PerfStub(object):
        def note(self, *a, **k):
            return None

        def note_bytes(self, *a, **k):
            return None

        def record(self, *a, **k):
            return None

        def span(self, *a, **k):
            import contextlib

            @contextlib.contextmanager
            def _cm():
                yield {}
            return _cm()

        def configure(self, *a, **k):
            return None

    perf = _PerfStub()


def perf_timed(label):
    """Декоратор замера: пишет wall time в диагностический профиль.

    Диагностика не показывается пользователю и включается только
    AIDETECTOR_PROFILE=1 или настройкой profile_enabled (задача 15).
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            t0 = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                try:
                    perf.record(label, time.perf_counter() - t0)
                except Exception:
                    pass
        return wrapper
    return deco
try:  # PDF-экспорт отчётов (собственный генератор, без внешних зависимостей)
    import pdf_export as _pdf
except Exception:  # noqa: BLE001 — без PDF станок работает, кнопка даст сообщение
    _pdf = None

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
QUEUE_DIR = DATA_DIR / "texts"
LABELED_DIR = DATA_DIR / "labeled"
MARKERS_DIR = DATA_DIR / "markers"
MARKS_DIR = MARKERS_DIR / "marks"
SETTINGS_FILE = MARKERS_DIR / "settings.json"
LIBRARY_FILE = MARKERS_DIR / "library.json"
LABELS_CSV = DATA_DIR / "labels.csv"
REPORTS_DIR = DATA_DIR / "reports"
CUSTOM_VERDICTS_FILE = MARKERS_DIR / "custom_verdicts.json"
# Новые сущности (задача «база фрагментов»): датасеты и базы маркеров.
# Пути относительные (внутри data/), активные ID хранятся в settings.json.
DATASETS_DIR = DATA_DIR / "datasets"
MARKER_BASES_DIR = DATA_DIR / "marker_bases"
# Обучающие данные и резервные копии — отдельно от текстов и баз фрагментов.
TRAINING_DIR = DATA_DIR / "training"
BACKUPS_DIR = DATA_DIR / "backups"

DEFAULT_DATASET_DIR = r"C:\dev\datasets"

# Темы: имя -> (background, foreground, field, active_bg, select_bg, select_fg, trough)
THEMES = {
    "light": {
        "name": "светлая", "bg": "#F2F2F2", "fg": "#111111", "field": "#FFFFFF",
        "active": "#DDE6F0", "sel_bg": "#4FC3F7", "sel_fg": "#000000", "trough": "#D9D9D9",
    },
    "dark": {
        "name": "тёмная", "bg": "#1E1E1E", "fg": "#E6E6E6", "field": "#2A2A2A",
        "active": "#3A3A3A", "sel_bg": "#4FC3F7", "sel_fg": "#000000", "trough": "#303030",
    },
    "sepia": {
        "name": "сепия", "bg": "#F5EBD8", "fg": "#3B2F2F", "field": "#FBF4E4",
        "active": "#E8D9BC", "sel_bg": "#D9A441", "sel_fg": "#3B2F2F", "trough": "#E0D0B0",
    },
}
THEME_ORDER = ["light", "dark", "sepia"]
ACCENT_COLD = (79, 195, 247)   # голубой
ACCENT_WARM = (255, 183, 77)   # оранжевый

VERDICTS = ["ИИ", "человек", "на разбор", "пропуск"]
VERDICT_DIRS = {
    "ИИ": LABELED_DIR / "ИИ",
    "человек": LABELED_DIR / "человек",
    "на разбор": LABELED_DIR / "на разбор",
    "пропуск": LABELED_DIR / "пропуск",
}
VERDICT_COLORS = {
    "ИИ": "#EF5350",
    "человек": "#66BB6A",
    "на разбор": "#FFB74D",
    "пропуск": "#B0BEC5",
}
VERDICT_SLUGS = {
    "ИИ": "ai",
    "человек": "human",
    "на разбор": "review",
    "пропуск": "skip",
}
# Обратная совместимость чтения: labels.csv мог быть записан скриптами
# (send_to_base.py и др.) с английскими слагами — приводим к русским вердиктам.
VERDICT_ALIASES = {
    "ai": "ИИ",
    "human": "человек",
    "review": "на разбор",
    "skip": "пропуск",
    "skipped": "пропуск",
    "на_разбор": "на разбор",
}
LEGACY_DIRS = {
    "карантин": "на разбор",
    "спорно": "на разбор",
    "na_razbor": "на разбор",
    "review": "на разбор",
    "BaseAI": "ИИ",
    "BaseHuman": "человек",
    "BaseReview": "на разбор",
}
EXT_FILTERS = re.compile(
    r"\.(txt|pdf|docx?|xlsx?|py|pyc|ps1|bat|exe|zip|rar|7z|json|csv|md|png|jpe?g|mp3|mp4|wav)$",
    re.IGNORECASE,
)

DEFAULT_CATEGORIES = [
    {"name": "Клише", "color": "#FFD54F"},
    {"name": "ИИ-маркер", "color": "#EF5350"},
    {"name": "Моветон", "color": "#FFB74D"},
    {"name": "Тупая рифма", "color": "#4FC3F7"},
    {"name": "Сбой строк", "color": "#81D4FA"},
    {"name": "Квадрат", "color": "#B39DDB"},
    {"name": "Бред", "color": "#F48FB1"},
]

PALETTE = [
    "#FFD54F", "#EF5350", "#FFB74D", "#4FC3F7", "#81D4FA", "#B39DDB",
    "#F48FB1", "#A5D6A7", "#FFF176", "#FF8A65", "#90CAF9", "#CE93D8",
]

PATH_HINT = re.compile(
    r"^(?:[a-zA-Z]:[\\/]|\\\\|/|\.{1,2}/|\~)"
)


# ---------------------------------------------------------------- утилиты

def is_path_like(text):
    """True, если в буфере оказался путь/ссылка/мелочь, а не текст песни."""
    if not text:
        return True
    t = text.strip()
    if len(t) < 4:
        return True
    if t.startswith(("http://", "https://", "www.", "file://")):
        return True
    lines = [ln for ln in t.splitlines() if ln.strip()]
    if len(lines) == 1:
        one = lines[0]
        if PATH_HINT.match(one) and ("/" in one or "\\" in one):
            return True
        if EXT_FILTERS.search(one):
            return True
    return False


def normalize_categories(raw):
    """Приводит категории из settings.json к единому формату списка словарей."""
    if raw is None:
        return [dict(c) for c in DEFAULT_CATEGORIES]
    if isinstance(raw, dict):
        raw = raw.get("categories")
    if not isinstance(raw, (list, tuple)):
        return [dict(c) for c in DEFAULT_CATEGORIES]
    out = []
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip() or "Без имени"
            color = item.get("color") or PALETTE[len(out) % len(PALETTE)]
            cat = {"name": name, "color": color}
            # стабильный технический ID категории (база маркеров): если был —
            # сохраняем, переименование не ломает связи
            if item.get("id"):
                cat["id"] = str(item["id"])
            # Задача 14: метаданные полярности/веса НЕ теряются при чтении
            # settings.json (полярность никогда не выводится из имени).
            if item.get("polarity"):
                cat["polarity"] = mb.normalize_polarity(item.get("polarity"))
            if item.get("marker_group"):
                cat["marker_group"] = str(item["marker_group"])
            if item.get("weight") is not None:
                try:
                    cat["weight"] = float(item["weight"])
                except (TypeError, ValueError):
                    pass
            if item.get("enabled_for_score") is not None:
                cat["enabled_for_score"] = mb.cat_enabled_for_score(item)
            if item.get("active") is not None:
                cat["active"] = mb.cat_active(item)
            # описание категории (desc/description/note/meaning) — для отчёта
            for key in ("desc", "description", "note", "meaning"):
                if isinstance(item.get(key), str) and item[key].strip():
                    cat[key] = item[key].strip()
                    break
            out.append(cat)
        elif isinstance(item, (list, tuple)) and item:
            name = str(item[0])
            color = str(item[1]) if len(item) > 1 else PALETTE[len(out) % len(PALETTE)]
            out.append({"name": name, "color": color})
        elif isinstance(item, str) and item.strip():
            out.append({"name": item.strip(),
                        "color": PALETTE[len(out) % len(PALETTE)]})
    return out if out else [dict(c) for c in DEFAULT_CATEGORIES]


def ensure_dirs():
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    for d in VERDICT_DIRS.values():
        d.mkdir(parents=True, exist_ok=True)
    MARKS_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("exports", "prepared", "reports"):
        (TRAINING_DIR / sub).mkdir(parents=True, exist_ok=True)
    for sub in ("datasets", "marker_bases", "training"):
        (BACKUPS_DIR / sub).mkdir(parents=True, exist_ok=True)


def migrate_legacy_folders():
    """Переносит старые папки вердиктов в актуальные имена."""
    moved = []
    if not LABELED_DIR.exists():
        return moved
    for old_name, new_verdict in LEGACY_DIRS.items():
        old = LABELED_DIR / old_name
        new = VERDICT_DIRS[new_verdict]
        if old.exists() and old.is_dir():
            new.mkdir(parents=True, exist_ok=True)
            for f in old.iterdir():
                if f.is_file():
                    target = new / f.name
                    if target.exists():
                        stem, suffix = f.stem, f.suffix
                        target = new / ("%s_%s%s" % (stem, datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), suffix))
                    shutil.move(str(f), str(target))
                    moved.append((old_name, new_verdict, f.name))
            try:
                old.rmdir()
            except OSError:
                pass
    return moved


def load_labels():
    """Читает data/labels.csv -> {имя_файла: вердикт}."""
    reg = {}
    if LABELS_CSV.exists():
        try:
            with open(LABELS_CSV, "r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    name = (row.get("filename") or row.get("file") or "").strip()
                    verdict = (row.get("verdict") or "").strip()
                    if name:
                        if verdict not in VERDICTS:
                            verdict = VERDICT_ALIASES.get(verdict, "на разбор")
                        reg[name] = verdict
        except Exception:
            reg = {}
    return reg


def save_labels(reg):
    rows = sorted(reg.items())
    with open(LABELS_CSV, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["filename", "verdict", "ts"])
        for name, verdict in rows:
            w.writerow([name, verdict, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")])


def upsert_label(name, verdict):
    reg = load_labels()
    reg[name] = verdict
    save_labels(reg)


def drop_label(name):
    reg = load_labels()
    if name in reg:
        del reg[name]
        save_labels(reg)


def read_text_file(path):
    """Читает файл с перебором кодировок utf-8 -> cp1251 -> latin-1."""
    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("не удалось определить кодировку файла: %s" % path)


def load_library():
    if LIBRARY_FILE.exists():
        try:
            data = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [str(x) for x in data if str(x).strip()]
        except Exception:
            pass
    return []


def save_library(items):
    MARKERS_DIR.mkdir(parents=True, exist_ok=True)
    LIBRARY_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def marks_path(name):
    return MARKS_DIR / (Path(name).stem + ".json")


def load_marks(name):
    p = marks_path(name)
    if p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            # старый формат {i: int} и новый {i: [int, ...]} читаются одинаково
            marks = norm_marks(d.get("marks") or {})
            pairs = [tuple(map(int, pr)) for pr in (d.get("pairs") or [])]
            return marks, pairs
        except Exception:
            pass
    return {}, []


def save_marks(name, marks, pairs, mark_meta=None, auto_exclusions=None):
    """Сохранение разметки. Формат marks — {word_index: [cat_index, ...]};
    старые файлы с {word_index: cat_index} читаются norm_marks при загрузке,
    при сохранении всегда пишется новый формат.

    mark_meta и auto_exclusions — НЕОБЯЗАТЕЛЬНЫЕ дополнительные ключи файла
    (источник метки manual/auto и ручные исключения авторазметки). Старые
    файлы без них читаются как раньше; старые версии станка просто
    игнорируют новые ключи."""
    MARKS_DIR.mkdir(parents=True, exist_ok=True)
    d = {"marks": {str(k): list(v) for k, v in norm_marks(marks).items()},
         "pairs": [list(pr) for pr in pairs]}
    if mark_meta:
        d["mark_meta"] = {"%d|%s" % (int(k[0]), k[1]): dict(v)
                          for k, v in mark_meta.items()
                          if isinstance(k, (tuple, list)) and len(k) == 2}
    if auto_exclusions:
        d["auto_exclusions"] = list(auto_exclusions)
    marks_path(name).write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")


def load_marks_extras(name):
    """Дополнительные данные разметки: {"mark_meta": {...},
    "auto_exclusions": [...]}. У старых файлов их нет — возвращаются пустые
    структуры (обратная совместимость)."""
    out = {"mark_meta": {}, "auto_exclusions": []}
    p = marks_path(name)
    if not p.exists():
        return out
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return out
    meta = {}
    for k, v in (d.get("mark_meta") or {}).items():
        try:
            wi, key = str(k).split("|", 1)
            meta[(int(wi), key)] = dict(v or {})
        except Exception:
            continue
    out["mark_meta"] = meta
    ex = d.get("auto_exclusions")
    if isinstance(ex, list):
        out["auto_exclusions"] = [dict(e) for e in ex if isinstance(e, dict)]
    return out


def drop_marks(name):
    p = marks_path(name)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass


# --- статусы произведений (задача 13.3) -----------------------------------
# Путь вычисляется ДИНАМИЧЕСКИ от MARKERS_DIR: тесты подменяют MARKERS_DIR
# на временную папку и не должны трогать реальную data/.
def statuses_file():
    return MARKERS_DIR / "statuses.json"


def load_statuses():
    """Хранилище статусов произведений: {"items": {имя: {status, ...}}}."""
    return mb.load_statuses(statuses_file())


def save_statuses_store(store):
    return mb.save_statuses(statuses_file(), store)


def marked_file_names():
    """Имена файлов, у которых есть ручные метки (marks-файл с метками)."""
    out = set()
    try:
        d = MARKS_DIR
        if d.is_dir():
            for p in d.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if isinstance(data, dict) and norm_marks(data.get("marks") or {}):
                    out.add(p.stem)
    except Exception:
        pass
    return out


def unique_name(folder, name):
    target = folder / name
    if not target.exists():
        return name
    stem, suffix = Path(name).stem, Path(name).suffix
    return "%s_%s%s" % (stem, datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), suffix)


# ---------------------------------------------------------------- дедупликация

def normalize_for_dedup(text):
    """Нормализация текста для дедупликации: lower, без пунктуации, схлопнутые
    пробелы. Та же схема, что в dedup_lyrics.py."""
    t = (text or "").lower()
    t = re.sub(r"[^\w\s]+", " ", t, flags=re.UNICODE)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def text_hash(text):
    """SHA-256 по нормализованному тексту."""
    norm = normalize_for_dedup(text)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def build_dedup_index():
    """Хэши всех .txt, уже лежащих в базе: очередь data\\texts + все вердикты."""
    idx = set()
    dirs = [QUEUE_DIR] + list(VERDICT_DIRS.values())
    for d in dirs:
        if not d.exists():
            continue
        for f in d.glob("*.txt"):
            try:
                h = text_hash(read_text_file(f))
            except Exception:
                continue
            idx.add(h)
    return idx


def import_dataset_files(src, verdict, to_queue, index=None):
    """Копирует .txt из папки src в data\\texts (очередь) или в
    data\\labeled\\<verdict>, пропуская дубли по SHA-256 нормализованного
    текста. Возвращает (скопировано, пропущено_дублей, всего_найдено)."""
    src = Path(src)
    files = sorted(src.rglob("*.txt")) if src.exists() else []
    idx = build_dedup_index() if index is None else index
    if to_queue:
        target_dir = QUEUE_DIR
    else:
        target_dir = VERDICT_DIRS[verdict]
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = skipped = 0
    for f in files:
        try:
            text = read_text_file(f)
        except Exception:
            skipped += 1
            continue
        if not text.strip():
            skipped += 1
            continue
        h = text_hash(text)
        if h in idx:
            skipped += 1
            continue
        idx.add(h)
        name = unique_name(target_dir, f.name)
        (target_dir / name).write_text(text, encoding="utf-8")
        if not to_queue:
            upsert_label(name, verdict)
        copied += 1
    return copied, skipped, len(files)


# ---------------------------------------------------------------- отчёты-рецензии

def report_slug(title, fallback="report"):
    s = re.sub(r"[^\w]+", "_", (title or fallback or "report").strip().lower(),
               flags=re.UNICODE).strip("_")
    return (s or "report")[:80]


def report_path(slug):
    return REPORTS_DIR / (slug + ".json")


def report_html_path(slug):
    return REPORTS_DIR / (slug + ".html")


def save_report_record(rec):
    """Сохраняет запись отчёта в data\\reports\\<slug>.json."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    p = report_path(rec["slug"])
    p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def save_report_html(slug, html_text):
    """Сохраняет HTML-версию рецензии в data\\reports\\<slug>.html (utf-8)."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    p = report_html_path(slug)
    p.write_text(html_text or "", encoding="utf-8")
    return p


def load_reports():
    """Список сохранённых отчётов (новые сверху)."""
    out = []
    if not REPORTS_DIR.exists():
        return out
    for p in sorted(REPORTS_DIR.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and "slug" in d:
                out.append(d)
        except Exception:
            continue
    return out


def drop_report(slug):
    p = report_path(slug)
    if p.exists():
        try:
            p.unlink()
        except OSError:
            pass
    hp = report_html_path(slug)
    if hp.exists():
        try:
            hp.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- свои вердикты

def load_custom_verdicts():
    """{имя_файла: пользовательский вердикт} из data\\markers\\custom_verdicts.json."""
    if CUSTOM_VERDICTS_FILE.exists():
        try:
            d = json.loads(CUSTOM_VERDICTS_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {str(k): str(v) for k, v in d.items() if str(v).strip()}
        except Exception:
            pass
    return {}


def save_custom_verdicts(d):
    MARKERS_DIR.mkdir(parents=True, exist_ok=True)
    CUSTOM_VERDICTS_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def set_custom_verdict(name, verdict):
    d = load_custom_verdicts()
    if verdict:
        d[name] = verdict
    else:
        d.pop(name, None)
    save_custom_verdicts(d)
    return d


# ---------------------------------------------------------------- темы и акцент

def accent_color(warmth):
    """Ползунок «теплота» 0..100: интерполяция холодный -> тёплый акцент."""
    try:
        w = max(0.0, min(100.0, float(warmth))) / 100.0
    except Exception:
        w = 0.5
    r = int(round(ACCENT_COLD[0] + (ACCENT_WARM[0] - ACCENT_COLD[0]) * w))
    g = int(round(ACCENT_COLD[1] + (ACCENT_WARM[1] - ACCENT_COLD[1]) * w))
    b = int(round(ACCENT_COLD[2] + (ACCENT_WARM[2] - ACCENT_COLD[2]) * w))
    return "#%02X%02X%02X" % (r, g, b)


def _dim_color(color, amount=0.72):
    """Бледный вариант цвета для режима «Приглушить остальные» (задача 14).
    amount 0..1 — доля смешивания с белым. Невалидный цвет → серый."""
    try:
        c = str(color or "").strip()
        if not re.match(r"^#[0-9A-Fa-f]{6}$", c):
            return "#D8D8D8"
        r = int(c[1:3], 16)
        g = int(c[3:5], 16)
        b = int(c[5:7], 16)
        k = max(0.0, min(1.0, float(amount)))
        r = int(round(r + (255 - r) * k))
        g = int(round(g + (255 - g) * k))
        b = int(round(b + (255 - b) * k))
        return "#%02X%02X%02X" % (r, g, b)
    except Exception:
        return "#D8D8D8"


def _category_label_with_polarity(cat):
    """Подпись категории для списков: «🟢 Имя» / «🔴 Имя» / «🔵 Имя».
    Полярность — из метаданных категории (не из названия)."""
    if not isinstance(cat, dict):
        return str(cat)
    pol = mb.cat_polarity(cat)
    return "%s %s" % (mb.POLARITY_ICONS.get(pol, ""), cat.get("name", "?"))


def theme_palette(name):
    return THEMES.get(name if name in THEMES else "light")


def apply_theme(root, theme_name, warmth=50):
    """Применяет тему к tkinter через tk_setPalette (влияет на существующие и
    будущие виджеты) и стили ttk. Возвращает палитру."""
    pal = theme_palette(theme_name)
    accent = accent_color(warmth)
    try:
        root.configure(bg=pal["bg"])
    except Exception:
        pass
    try:
        root.tk.call(
            "tk_setPalette",
            "background", pal["bg"], "foreground", pal["fg"],
            "activeBackground", pal["active"], "activeForeground", pal["fg"],
            "highlightBackground", pal["bg"], "highlightColor", accent,
            "selectBackground", pal["sel_bg"], "selectForeground", pal["sel_fg"],
            "troughColor", pal["trough"], "fieldBackground", pal["field"],
            "selectColor", pal["field"],
        )
    except Exception:
        pass
    try:
        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TNotebook", background=pal["bg"], borderwidth=0)
        style.configure("TNotebook.Tab", background=pal["active"],
                        foreground=pal["fg"], padding=(10, 4))
        style.map("TNotebook.Tab",
                  background=[("selected", pal["field"])],
                  foreground=[("selected", pal["fg"])])
        style.configure("TCombobox", fieldbackground=pal["field"],
                        background=pal["active"], foreground=pal["fg"])
    except Exception:
        pass
    return pal


# ---------------------------------------------------------------- рецензия
#
# ГЕНЕРАТОР РЕЦЕНЗИЙ: ТОЛЬКО ФАКТОЛОГИЧНЫЕ УТВЕРЖДЕНИЯ.
# Каждое утверждение выводится из данных: разметки (marks: слово→категория,
# pairs), категорий (имя/цвет/описание из settings), счётчиков текста (слова,
# строки, символы, уникальные словоформы, повторы строк), вердикта и ручного
# вердикта. ЗАПРЕЩЕНЫ общие оценки не из данных («ровный ритм», «читается
# гладко», «образы не шаблонные», «переписать сценарий» и т.п.) и любые
# противоречия (нельзя утверждать отсутствие отмеченного признака).

TEXT_VERDICT_COLORS = {
    "ИИ": "#E53935",
    "человек": "#2E7D32",
    "на разбор": "#EF6C00",
    "пропуск": "#757575",
}
SCORE_MIN_WORDS = 20  # меньше — формула оценки не осмысленна, оценку не выводим

# Бренд-подпись: самая последняя строка всех выгрузок и панели.
# brand_line — основная часть (пусто → остаётся только статичная подпись),
# crafted_by — СТАТИЧНАЯ вторая часть (задача 13.1): «crafted by ПараТел».
# Подпись нельзя изменить настройками, заменить данными рецензента или
# удалить очисткой полей.
DEFAULT_BRAND_LINE = 'Рецензия создана в "SLOPOBLUD"'
DEFAULT_CRAFTED_BY = "crafted by ПараТел"


def brand_signature(brand_line, crafted_by=""):
    """Итоговая строка бренд-подписи.

    «crafted by ПараТел» — статичная часть: присутствует ВСЕГДА, не зависит
    от автора, рецензента, датасета, категории и настроек. Аргумент
    crafted_by оставлен для обратной совместимости вызовов и игнорируется.
    Пустой brand_line → выводится только статичная подпись."""
    bl = (brand_line or "").strip()
    if not bl:
        return DEFAULT_CRAFTED_BY
    return "%s · %s" % (bl, DEFAULT_CRAFTED_BY)


# --- Смайлики для версии «Для соцсетей» (задача 13.1) ----------------------
# Встроенный набор Unicode-эмодзи: интернет и внешние зависимости не нужны.
SOCIAL_EMOJI = {
    "music": ["🎼", "🎵", "🎶", "🎤"],
    "positive": ["✅", "👍", "✨", "🌟"],
    "warning": ["⚠️", "🔍", "❗"],
    "analysis": ["📋", "🔍", "💭", "📝"],
    "ai": ["🤖", "🧠"],
    "human": ["👤", "✍️"],
    "comment": ["💬"],
    "result": ["⚖️", "📊"],
    "markers": ["🔴", "🔍"],
}
EMOJI_STYLE_MINIMAL = "минимальный"
EMOJI_STYLE_STANDARD = "стандартный"
EMOJI_STYLE_EXPRESSIVE = "выразительный"
EMOJI_STYLE_NONE = "без смайликов"
EMOJI_STYLES = (EMOJI_STYLE_MINIMAL, EMOJI_STYLE_STANDARD,
                EMOJI_STYLE_EXPRESSIVE, EMOJI_STYLE_NONE)


def social_emoji(key, style=EMOJI_STYLE_STANDARD, index=0):
    """Эмодзи блока для версии «Для соцсетей».

    style: минимальный (только 🎼/⚖️) / стандартный (первый эмодзи блока) /
    выразительный (два эмодзи) / без смайликов (пусто)."""
    st = str(style or EMOJI_STYLE_STANDARD).strip().lower()
    if st == EMOJI_STYLE_NONE:
        return ""
    seq = SOCIAL_EMOJI.get(key) or []
    if not seq:
        return ""
    if st == EMOJI_STYLE_MINIMAL:
        if key not in ("music", "result", "comment"):
            return ""
        return seq[0]
    if st == EMOJI_STYLE_EXPRESSIVE:
        return "".join(seq[:2])
    try:
        return seq[index % len(seq)]
    except Exception:
        return seq[0]


# --- Вид отчёта (задача 13.1): компактный / расширенный -------------------
REVIEW_VIEW_COMPACT = "compact"
REVIEW_VIEW_EXTENDED = "extended"
REVIEW_VIEWS = (REVIEW_VIEW_COMPACT, REVIEW_VIEW_EXTENDED)
REVIEW_VIEW_LABELS = {REVIEW_VIEW_COMPACT: "Компактный",
                      REVIEW_VIEW_EXTENDED: "Расширенный"}
REVIEW_VIEW_HINT = ("Компактный — короткий обзор.\n"
                    "Расширенный — полный отчёт со всеми деталями.")
REVIEW_VIEW_TOOLTIPS = {
    REVIEW_VIEW_COMPACT: ("Компактный режим — краткое представление отчёта.\n"
                          "Основные счётчики, краткий вердикт, список категорий "
                          "и краткое основание, без длинных цитат и текста с "
                          "пометками."),
    REVIEW_VIEW_EXTENDED: ("Расширенный режим — полный отчёт со всеми деталями.\n"
                           "Цитаты, мультикатегорийность, текст с пометками, "
                           "комментарий рецензента, дата и подпись."),
}

# Положение информации о рецензенте (задача 13.1).
REVIEWER_INFO_TOP = "top"
REVIEWER_INFO_BOTTOM = "bottom"
REVIEWER_INFO_POSITIONS = (REVIEWER_INFO_TOP, REVIEWER_INFO_BOTTOM)
REVIEWER_INFO_LABELS = {REVIEWER_INFO_TOP: "Сверху рецензии",
                        REVIEWER_INFO_BOTTOM: "Снизу рецензии"}


def mix_hex(color_a, color_b, t):
    """Смешивает два HEX-цвета: t=0 → a, t=1 → b (приглушённые тона для тегов)."""
    try:
        a = str(color_a).lstrip("#")
        b = str(color_b).lstrip("#")
        ra, ga, ba = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        rb, gb, bb = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
        r = int(round(ra + (rb - ra) * t))
        g = int(round(ga + (gb - ga) * t))
        bl = int(round(ba + (bb - ba) * t))
        return "#%02X%02X%02X" % (r, g, bl)
    except Exception:
        return "#888888"


def _norm_ws(s):
    """Схлопывает пробелы/переносы в один пробел — для проверки цитат в тексте."""
    return re.sub(r"\s+", " ", s or "").strip()


def _context_quote(words, idx, radius=2):
    """Цитата вокруг слова: до radius слов слева + слово + до radius справа.
    Слова токенизированы по \\S+, поэтому склейка через пробел совпадает с
    текстом, в котором схлопнуты пробелы (проверяется в review_facts)."""
    if not words or idx < 0 or idx >= len(words):
        return ""
    a = max(0, idx - radius)
    b = min(len(words), idx + radius + 1)
    return " ".join(words[a:b])


def _quote_for_word(idx, words, line_ranges):
    """Цитата размеченного слова: строка целиком (если в ней <= 10 слов),
    иначе окно ±2 слова в пределах строки. Всегда подстрока текста."""
    if not words or idx < 0 or idx >= len(words):
        return ""
    for a, b, ltext in line_ranges:
        if a <= idx < b:
            if b - a <= 10:
                return _norm_ws(ltext)
            lo = max(a, idx - 2)
            hi = min(b, idx + 3)
            return " ".join(words[lo:hi])
    return _context_quote(words, idx)


def _quote_item(i, words, wspans, line_ranges, text):
    """Цитата размеченного слова + офсеты слова внутри цитаты.
    Возвращает {"text", "start", "end", "word"}: text — подстрока текста
    (строка целиком, если в ней <= 10 слов, иначе окно ±2 слова в пределах
    строки); start/end — позиция размеченного слова внутри text (для
    подсветки фрагмента)."""
    word = words[i] if 0 <= i < len(words) else ""
    if wspans and 0 <= i < len(wspans) and line_ranges:
        for a, b, ca, cb in line_ranges:
            if a <= i < b and ca >= 0 and cb >= 0:
                if b - a <= 10:
                    qa, qb = ca, cb
                else:
                    lo, hi = max(a, i - 2), min(b, i + 3)
                    qa, qb = wspans[lo][0], wspans[hi - 1][1]
                q = _norm_ws(text[qa:qb])
                ws = wspans[i][0]
                prefix = _norm_ws(text[qa:ws])
                rel = len(prefix) + (1 if prefix else 0)
                return {"text": q, "start": rel, "end": rel + len(word), "word": word}
    q = _norm_ws(_quote_for_word(i, words, line_ranges))
    pos = q.find(word) if word else -1
    return {"text": q, "start": pos, "end": pos + len(word) if pos >= 0 else -1,
            "word": word}


WORD_CHAR_RE = re.compile(r"[0-9A-Za-z\u0400-\u04FF]")


def is_punct_token(word):
    """Токен без букв и цифр — чистая пунктуация («—», «...», ««»).

    Такая пунктуация НЕ является отдельным словом-меткой и НЕ разрывает
    логический диапазон между отмеченными словами: «меж, серых — зданий» —
    один фрагмент, хотя «—» стоит отдельным токеном."""
    return not bool(WORD_CHAR_RE.search(word or ""))


def norm_marks(raw):
    """Нормализация разметки к формату {word_index: [cat_index, ...]}.

    Старый формат {word_index: cat_index} (int) поддерживается: значение
    преобразуется в список из одного элемента. Порядок категорий в списке =
    порядок добавления (первая — основная для заливки)."""
    out = {}
    for k, v in (raw or {}).items():
        try:
            i = int(k)
        except Exception:
            continue
        vals = v if isinstance(v, (list, tuple, set)) else [v]
        cs = []
        for x in vals:
            try:
                ci = int(x)
            except Exception:
                continue
            if ci not in cs:
                cs.append(ci)
        if cs:
            out[i] = cs
    return out


def mark_cats(marks, i):
    """Список категорий слова i (пустой список, если слово не отмечено).
    Принимает и старый формат (int), и новый (list[int])."""
    v = (marks or {}).get(i)
    if v is None:
        return []
    vals = v if isinstance(v, (list, tuple, set)) else [v]
    cs = []
    for x in vals:
        try:
            ci = int(x)
        except Exception:
            continue
        if ci not in cs:
            cs.append(ci)
    return cs


def add_mark(marks, i, ci):
    """Добавить категорию к слову. Категории, уже стоящие на слове,
    сохраняются (мультикатегорийная разметка)."""
    cs = mark_cats(marks, i)
    if ci not in cs:
        cs.append(ci)
    marks[i] = cs
    return cs


def remove_mark(marks, i, ci=None):
    """Снять категорию слова (ci=None — снять все категории слова).
    Слово удаляется из разметки, если категорий не осталось."""
    cs = mark_cats(marks, i)
    if ci is None:
        cs = []
    elif ci in cs:
        cs = [x for x in cs if x != ci]
    if cs:
        marks[i] = cs
    else:
        marks.pop(i, None)
    return cs


def _punct_only_between(words, a, b):
    """Между индексами слов a и b (исключая их) нет значимых слов — только
    пробелы и пунктуация. Соседство определяется по ИНДЕКСАМ слов, а не по
    символам и не по количеству пробелов."""
    return all(is_punct_token(words[j]) for j in range(a + 1, b))


def _marked_blocks(words, marks):
    """Максимальные непрерывные диапазоны отмеченных слов (визуальные блоки).
    Разрыв — значимое слово без меток; пунктуация блок не разрывает."""
    idxs = sorted(marks)
    blocks = []
    for i in idxs:
        if blocks and _punct_only_between(words, blocks[-1][-1], i):
            blocks[-1].append(i)
        else:
            blocks.append([i])
    return blocks


def marked_groups(text, words, spans, marks, cats):
    """Объединённые непрерывные диапазоны меток (логические фрагменты).

    Одно слово может относиться к нескольким категориям (marks[i] — список),
    поэтому диапазон строится ОТДЕЛЬНО для каждой категории: слова одной
    категории, идущие подряд, — ОДИН логический фрагмент.

    Соседними считаются слова, между которыми нет другого значимого слова
    (содержащего буквы/цифры). Пробелы и пунктуация между отмеченными словами
    диапазон НЕ разрывают, но и метками не являются — счёт не увеличивают.

    Границы берутся из ИСХОДНОГО текста: start = spans[i0][0],
    end = spans[i1][1], текст = text[start:end]. Простой " ".join(words)
    не используется — пробелы и пунктуация сохраняются как в песне.

    Возвращает список словарей:
        i0, i1        — индексы первого/последнего слова диапазона
        cat           — индекс основной (первой) категории
        cats          — индексы всех категорий диапазона
        cat_names     — имена категорий
        start, end    — символьные офсеты в полном тексте
        text          — исходный фрагмент text[start:end]
        word_indexes  — индексы слов, вошедших в диапазон
    """
    text = text or ""
    marks = norm_marks(marks)
    if not text or not words or not spans or not marks:
        return []
    by_cat = {}
    for i, cs in marks.items():
        if not (0 <= i < len(words)) or i >= len(spans):
            continue
        for ci in cs:
            if 0 <= ci < len(cats):
                by_cat.setdefault(ci, []).append(i)
    groups = []
    for ci in sorted(by_cat):
        for i in sorted(by_cat[ci]):
            s, e = spans[i]
            if not (0 <= s < e <= len(text)):
                continue
            last = groups[-1] if groups and groups[-1]["cat"] == ci else None
            if last is not None and _punct_only_between(words, last["i1"], i):
                last["i1"] = i
                last["end"] = e
                last["text"] = text[last["start"]:last["end"]]
                last["word_indexes"].append(i)
            else:
                groups.append({
                    "i0": i, "i1": i, "cat": ci, "cats": [ci],
                    "cat_names": [cats[ci].get("name", "?")],
                    "start": s, "end": e, "text": text[s:e],
                    "word_indexes": [i],
                })
    return groups


def mark_segments(text, words, spans, marks, cats):
    """Минимальные ВИЗУАЛЬНЫЕ сегменты разметки.

    Сегмент — непрерывный диапазон слов с одинаковым набором категорий;
    соседние сегменты с одинаковым набором склеиваются. Это тот самый
    диапазон, который закрашивается в редакторе, в «Тексте с пометками» и в
    HTML: start/end — офсеты в полном тексте (пробелы и пунктуация внутри
    входят в заливку, но метками не считаются).

    Возвращает список словарей:
        i0, i1, word_indexes, start, end, text,
        cats — индексы категорий, cat_names — их имена,
        cat — индекс основной (первой) категории.
    """
    text = text or ""
    marks = norm_marks(marks)
    if not text or not words or not spans or not marks:
        return []
    groups = marked_groups(text, words, spans, marks, cats)
    if not groups:
        return []
    # границы категорий: категория ci «открыта» на словах [a..b]
    spans_by_cat = {}
    for g in groups:
        spans_by_cat.setdefault(g["cat"], []).append((g["i0"], g["i1"]))
    segments = []
    for block in _marked_blocks(words, marks):
        lo, hi = block[0], block[-1]
        pos = lo
        while pos <= hi:
            active = sorted(ci for ci, rng in spans_by_cat.items()
                            if any(a <= pos <= b for a, b in rng))
            if not active:
                pos += 1
                continue
            stop = pos
            while stop + 1 <= hi:
                nxt = sorted(ci for ci, rng in spans_by_cat.items()
                             if any(a <= stop + 1 <= b for a, b in rng))
                if nxt != active:
                    break
                stop += 1
            s, e = spans[pos][0], spans[stop][1]
            if 0 <= s < e <= len(text):
                segments.append({
                    "i0": pos, "i1": stop,
                    "word_indexes": list(range(pos, stop + 1)),
                    "start": s, "end": e, "text": text[s:e],
                    "cats": active,
                    "cat_names": [cats[ci].get("name", "?") for ci in active],
                    "cat": active[0],
                })
            pos = stop + 1
    return segments


def _group_quote_item(group, text, cats=None):
    """Цитата объединённого диапазона.

    text — исходный фрагмент text[start:end] (пробелы и пунктуация внутри
    сохранены); start/end — офсеты внутри цитаты (вся цитата = весь
    визуальный диапазон); source_start/source_end — офсеты в полном тексте;
    word_indexes — индексы слов диапазона; categories — имена ВСЕХ категорий,
    относящихся к тому же визуальному диапазону (мультикатегорийность не
    теряется, даже если quote_item строится для одной категории)."""
    start = int(group["start"])
    end = int(group["end"])
    fragment = text[start:end]
    cats = cats or []
    names = []
    for ci in cats:
        try:
            nm = cats[ci].get("name", "?")
        except Exception:
            continue
        if nm not in names:
            names.append(nm)
    if not names:
        names = list(group.get("cat_names") or [])
    return {
        "text": fragment,
        "start": 0,
        "end": len(fragment),
        "word": fragment,
        "source_start": start,
        "source_end": end,
        "word_indexes": list(group.get("word_indexes") or []),
        "categories": names,
    }


def text_with_marks(text, words, spans, marks, cats):
    """Полный текст с пометками: размеченные фрагменты обрамляются
    >>фрагмент<< и сразу в скобках имя(мена) категории:
        >>меж серых зданий<< (ИИ-маркер)
        >>меж серых зданий<< (ИИ-маркер; Клише; Слабая рифма)

    Подряд идущие слова ОДНОЙ категории склеиваются в один фрагмент;
    один и тот же текст не дублируется — диапазон с несколькими категориями
    выводится один раз со всеми категориями через "; ". Пробелы и пунктуация
    внутри диапазона сохраняются и метками не считаются."""
    text = text or ""
    if not text or not marks or not spans or len(spans) != len(words):
        return text
    segments = mark_segments(text, words, spans, marks, cats)
    out, pos = [], 0
    for seg in segments:
        s, e = seg["start"], seg["end"]
        if s < pos or e > len(text) or s >= e:
            continue
        names = seg.get("cat_names") or ["?"]
        out.append(text[pos:s])
        out.append(">>%s<< (%s)" % (text[s:e], "; ".join(names)))
        pos = e
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------- автоанализ

# Режимы повторного автоанализа (ТЗ раздел 6). По умолчанию — безопасный:
# добавляются только новые совпадения, ручные метки и ручные исключения
# не трогаются.
AUTO_MODE_NEW = "Добавить только новые совпадения"
AUTO_MODE_AUTO = "Пересчитать только автоматические метки"
AUTO_MODE_ALL = "Пересчитать всю разметку"
AUTO_MODES = (AUTO_MODE_NEW, AUTO_MODE_AUTO, AUTO_MODE_ALL)

# Источники метки: ручная, автоматическая, ручная отмена автоматической.
SRC_MANUAL = "manual"
SRC_AUTO = "auto"
SRC_EXCLUDED = "manual_exclusion"


def cat_key(cat):
    """Стабильный ключ категории станка: id базы маркеров, иначе имя.
    Ключом (а не индексом) помечаются источники меток, поэтому удаление
    другой категории и сдвиг индексов не ломают привязку."""
    if not isinstance(cat, dict):
        return ""
    return str(cat.get("id") or cat.get("name") or "")


def marks_to_ranges(text, words, spans, marks, cats, meta=None):
    """marks {индекс слова: [индексы категорий]} -> список mark_ranges.

    mark_ranges — представление разметки через символьные офсеты:
    [{start, end, text, category_id, category_name, category_index,
      fragment_id, source, active}]. source: 'auto' — ВСЕ слова диапазона
    помечены автоанализом, иначе 'manual'. fragments_id — id фрагмента
    базы, если метка пришла из автоанализа."""
    meta = meta or {}
    out = []
    for g in marked_groups(text, words, spans, marks, cats):
        ci = g["cat"]
        cat = cats[ci] if 0 <= ci < len(cats) else {}
        key = cat_key(cat)
        srcs, fid = set(), None
        for i in g["word_indexes"]:
            m = meta.get((i, key)) or {}
            srcs.add(m.get("source") or SRC_MANUAL)
            if m.get("fragment_id"):
                fid = m["fragment_id"]
        out.append({
            "start": g["start"], "end": g["end"], "text": g["text"],
            "category_id": cat.get("id") or "",
            "category_name": cat.get("name") or "",
            "category_index": ci,
            "fragment_id": fid,
            "source": SRC_AUTO if srcs == {SRC_AUTO} else SRC_MANUAL,
            "active": True,
        })
    return out


def ranges_to_marks(ranges, words, spans):
    """mark_ranges -> {индекс слова: [индексы категорий]} (обратное
    преобразование, совместимость с текущей разметкой по словам)."""
    out = {}
    for r in (ranges or []):
        try:
            s, e = int(r["start"]), int(r["end"])
            ci = int(r["category_index"])
        except Exception:
            continue
        for i, (ws, we) in enumerate(spans or []):
            if ws >= s and we <= e:
                cs = out.setdefault(i, [])
                if ci not in cs:
                    cs.append(ci)
    return out


def review_facts(text, words, marks, pairs, cats, meta=None, rhyme=None):
    """Факты для рецензии — только вычислимые из данных величины.

    chars, lines, words — объём; uniq, lex_ratio — уникальные словоформы;
    repeats — [(строка, сколько раз)] для строк, встречающихся > 1 раза;
    repeat_lines / repeat_max — сколько строк повторяются и максимум повторов;
    cats — отмеченные категории: [{id, name, count, color, desc, quotes,
    quote_items, idxs}]; quote_items — [{"text", "start", "end", "word"}]:
    цитата и офсеты размеченного слова внутри неё (для подсветки фрагмента);
    fragments — структура фрагментов отчёта (задача 13.1): [{text, start,
    end, category_ids, category_names, categories, source, multi,
    repeat_count}] — все категории фрагмента (мультикатегорийность),
    источник метки (manual/auto) и число повторов текста;
    unmarked — имена категорий без меток;
    marks_total, pairs_total — всего меток и пар;
    text_norm — текст со схлопнутыми пробелами (все цитаты проверены на вхождение).

    meta — необязательный mark_meta станка (источник метки по слову и
    категории); без него источник считается ручным.
    """
    text = text or ""
    text_norm = _norm_ws(text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    # офсеты слов в тексте (слова = \S+, как в App.words/spans)
    wspans = [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]
    if len(wspans) != len(words):
        wspans = []
    # границы строк: (слово_с, слово_по, символ_с, символ_по)
    line_ranges = []
    pos = 0
    for ln in text.splitlines():
        n = len(ln.split())
        if n:
            ca = wspans[pos][0] if wspans and pos < len(wspans) else -1
            cb = wspans[pos + n - 1][1] if wspans and pos + n - 1 < len(wspans) else -1
            line_ranges.append((pos, pos + n, ca, cb))
        pos += n
    clean = []
    for w in words:
        cw = w.lower().strip(".,!?;:—–-\"'«»()[]…")
        if cw:
            clean.append(cw)
    uniq = len(set(clean))
    line_counts = {}
    for ln in lines:
        key = ln.lower().strip()
        line_counts[key] = line_counts.get(key, 0) + 1
    repeats = sorted(((k, v) for k, v in line_counts.items() if v > 1),
                     key=lambda kv: (-kv[1], kv[0]))
    marks = norm_marks(marks)
    if len(wspans) != len(words):
        wspans = []
    by_cat = {}
    for i, cs in marks.items():
        if not (0 <= i < len(words)):
            continue
        for ci in cs:
            if 0 <= ci < len(cats):
                by_cat.setdefault(ci, []).append(i)
    # логические фрагменты и визуальные сегменты считаются ОДИН раз
    group_map = marked_groups(text, words, wspans, marks, cats)
    segments = mark_segments(text, words, wspans, marks, cats)
    cat_items = []
    for ci, idxs in sorted(by_cat.items(),
                           key=lambda kv: (-len(kv[1]), cats[kv[0]].get("name", ""))):
        idxs = sorted(idxs)
        cat = cats[ci]
        quotes = []
        quote_items = []
        cat_groups = [g for g in group_map if g["cat"] == ci]
        for group in cat_groups:
            # категории того же визуального диапазона (мультикатегорийность)
            same = []
            for seg in segments:
                if seg["i0"] <= group["i1"] and group["i0"] <= seg["i1"]:
                    for c2 in seg["cats"]:
                        if c2 not in same:
                            same.append(c2)
            item = _group_quote_item(group, text, cats)
            item["categories"] = [cats[c2].get("name", "?") for c2 in same] or \
                item["categories"]
            item["cat_indexes"] = same
            item["cat_colors"] = [cats[c2].get("color") or "#888888" for c2 in same]
            q = item["text"]
            if q and q not in text_norm:
                q = _norm_ws(q)
                item["text"] = q
                item["start"] = 0
                item["end"] = len(q)
            # внутри одной категории один и тот же текст не дублируется
            if q and q not in quotes:
                quotes.append(q)
                quote_items.append(item)
            if len(quotes) >= 6:
                break
        desc = ""
        for key in ("desc", "description", "note", "meaning"):
            if isinstance(cat.get(key), str) and cat.get(key).strip():
                desc = cat[key].strip()
                break
        pol = mb.cat_polarity(cat)
        cat_items.append({
            "id": cat.get("id") or "",
            "name": cat.get("name", "?"),
            # count — количество ЛОГИЧЕСКИХ ФРАГМЕНТОВ категории (не слов)
            "count": len(cat_groups),
            "word_count": len(idxs),
            "color": cat.get("color") or "#888888",
            "desc": desc,
            "quotes": quotes,
            "quote_items": quote_items,
            "idxs": idxs,
            # Задача 14: полярность/вес — ТОЛЬКО из метаданных категории
            "polarity": pol,
            "marker_group": mb.cat_marker_group(cat),
            "weight": mb.cat_weight(cat),
            "enabled_for_score": mb.cat_enabled_for_score(cat),
        })
    # Структура фрагментов отчёта (задача 13.1): один и тот же фрагмент
    # может относиться к НЕСКОЛЬКИМ категориям — сохраняем все category_ids,
    # имена категорий, позиции, источник метки и число повторов.
    fragments = []
    frag_counts = {}
    for seg in segments:
        names = [cats[c2].get("name", "?") for c2 in seg["cats"]]
        ids = [cats[c2].get("id") or "" for c2 in seg["cats"]]
        # Задача 14: полярность каждого фрагмента — из метаданных категорий
        # (один диапазон может быть одновременно positive и negative).
        pols = []
        for c2 in seg["cats"]:
            p2 = mb.cat_polarity(cats[c2])
            if p2 not in pols:
                pols.append(p2)
        src = SRC_MANUAL
        if meta:
            srcs = set()
            for i in seg["word_indexes"]:
                for c2 in seg["cats"]:
                    m = (meta.get((i, cat_key(cats[c2]))) or {})
                    srcs.add(m.get("source") or SRC_MANUAL)
            if srcs == {SRC_AUTO}:
                src = SRC_AUTO
        key = _norm_ws(seg["text"])
        frag_counts[key] = frag_counts.get(key, 0) + 1
        fragments.append({
            "text": seg["text"],
            "start": int(seg["start"]),
            "end": int(seg["end"]),
            "category_ids": ids,
            "category_names": names,
            "categories": names,
            "polarities": pols,
            "polarity": pols[0] if pols else mb.POLARITY_NEGATIVE,
            "source": src,
            "multi": len(names) > 1,
            "repeat_count": 1,
        })
    for fr in fragments:
        fr["repeat_count"] = frag_counts.get(_norm_ws(fr["text"]), 1)
    marked_names = {c["name"] for c in cat_items}
    unmarked = [c.get("name", "?") for c in cats if c.get("name") not in marked_names]
    text_marks = text_with_marks(text, words, wspans, marks, cats)
    # Задача 14: статистика по полярностям (по фрагментам, а не по именам
    # категорий) + снимок метаданных категорий для исторических отчётов.
    pol_stats = mb.polarity_stats(fragments)
    cat_meta = [mb.category_meta(c) for c in cats]
    return {
        "lines": len(lines),
        "words": len(words),
        "uniq": uniq,
        "lex_ratio": (uniq / float(len(words))) if words else 0.0,
        "repeats": repeats[:3],
        "repeat_lines": len(repeats),
        "repeat_max": repeats[0][1] if repeats else 0,
        "cats": cat_items,
        "fragments": fragments,
        "unmarked": unmarked,
        # отмеченные слова/токены (пробелы и пунктуация сюда не попадают)
        "marks_total": len(marks),
        # логические фрагменты: один диапазон с тремя категориями = 1
        "fragment_total": len(_marked_blocks(words, marks)),
        # визуальные диапазоны (столько же, сколько закрашивается в редакторе)
        "visual_ranges": len(segments),
        "pairs_total": len(pairs),
        "chars": len(text),
        "text_norm": text_norm,
        "text_marks": text_marks,
        # Задача 14: полярность маркеров
        "polarity_stats": pol_stats,
        "category_meta": cat_meta,
        # Задача 16: подтверждённые рифмовочные пары и одиночные совпадения
        # групп (только из контекстного анализа; одиночное слово — не пара)
        "rhyme_pairs": list((rhyme or {}).get("relations") or []),
        "rhyme_unpaired": list((rhyme or {}).get("unpaired") or []),
        "rhyme_mode": (rhyme or {}).get("mode") or mb.RHYME_MODE_STRICT,
    }


def filter_review_facts(facts, flt, cats=None):
    """Отфильтрованный снимок фактов отчёта (задача 14, «Сформировать отчёт
    только по выбранным маркерам»). ИСХОДНЫЕ facts НЕ меняются; marks,
    разметка и полный отчёт остаются как были.

    Фильтр — словарь {mode, category_ids, polarities}: работает по
    стабильным category_id и polarity (не по отображаемому имени)."""
    flt = flt or {}
    if str(flt.get("mode") or mb.VIEW_FILTER_ALL) == mb.VIEW_FILTER_ALL \
            and not flt.get("category_ids") and not flt.get("polarities"):
        return facts
    src = facts or {}
    frags = mb.filter_fragments(src.get("fragments") or [], flt, cats)
    by_cat = {}
    word_sets = {}
    for fr in frags:
        ids = fr.get("category_ids") or []
        names = fr.get("category_names") or []
        for n, cid in enumerate(ids):
            name = names[n] if n < len(names) else "?"
            rec = by_cat.setdefault(cid or name, {"id": cid or "",
                                                  "name": name,
                                                  "count": 0,
                                                  "words": set()})
            rec["count"] += 1
            rec["words"].update(range(int(fr.get("start", 0)),
                                      int(fr.get("end", 0))))
    old_by_id = {}
    for c in src.get("cats") or []:
        old_by_id[c.get("id") or c.get("name")] = c
    new_cats = []
    for key, rec in sorted(by_cat.items(), key=lambda kv: (-kv[1]["count"],
                                                           kv[1]["name"])):
        old = old_by_id.get(key) or old_by_id.get(rec["id"]) or {}
        nc = dict(old) if old else {}
        nc.update({
            "id": rec["id"], "name": rec["name"],
            "count": rec["count"], "word_count": len(rec["words"]),
            "quotes": list(old.get("quotes") or [])[:rec["count"]],
            "quote_items": list(old.get("quote_items") or [])[:rec["count"]],
        })
        new_cats.append(nc)
    out = dict(src)
    out["cats"] = new_cats
    out["fragments"] = frags
    out["polarity_stats"] = mb.polarity_stats(frags)
    # marks_total — слова отфильтрованных фрагментов (для формулы оценки)
    out["marks_total"] = sum(int(c.get("word_count", 0)) for c in new_cats)
    out["filter"] = dict(flt)
    return out


def _review_score(facts, verdict=None):
    """Оценка 1..10 строго по формуле из данных (вердикт НЕ участвует).

    Задача 14 — формула расширена положительными маркерами:
        оценка = 10 + positive_score − negative_score − repeat_penalty
      positive_score = min(5, 0.5 × взвешенная плотность положительных);
      negative_score = min(5, 0.5 × взвешенная плотность негативных);
      repeat_penalty = min(3, 10 × доля повторов) — как раньше.
    Плотность = Σ(вес категории × число фрагментов) / слова × 100.
    Вес и полярность берутся из МЕТАДАННЫХ категории (не из имени).
    Категории с enabled_for_score=false в оценку не входят.
    ОБРАТНАЯ СОВМЕСТИМОСТЬ: без положительных маркеров и с весом 1.0
    результат совпадает со старой формулой
        10 − min(5, 0.5×метки_на_100_слов) − min(3, 10×доля_повторов).
    Малый объём (< SCORE_MIN_WORDS слов) — оценка не выводится (None).
    Аргумент verdict оставлен для совместимости и на оценку не влияет.
    """
    return mb.review_score(facts, min_words=SCORE_MIN_WORDS)


def _verdict_tone(verdict):
    """Тон заголовка: генерация / человек / нейтральный (на факты не влияет)."""
    v = (verdict or "").lower()
    if v == "ии" or "ии" in v or "ai" in v:
        return "ai"
    if v == "человек" or "человек" in v:
        return "human"
    return "neutral"


def build_review_sections(facts, verdict, title, author, reviewer, comment="",
                          attach_text=True, reviewer_info="",
                          reviewer_info_pos=REVIEWER_INFO_BOTTOM,
                          view=REVIEW_VIEW_EXTENDED):
    """Секции рецензии строго из фактов (facts = review_facts(...)).

    Секция: {heading, emoji, social_title, paragraphs, blocks, unmarked}.
    paragraphs — плоский текст (полная рецензия, соцсети);
    blocks — структура для HTML и правой панели:
      {"kind": "text", "text": ...}       — факт-строка;
      {"kind": "cat", name, color, count, desc, quotes, quote_items, text}
                                          — категория с метками (quote_items
                                            несут офсеты размеченного слова);
      {"kind": "unmarked", "text": ...}   — категории без меток;
      {"kind": "verdict", "text": ..., "verdict": ...} — строка вердикта;
      {"kind": "comment", "text": ..., "signature": ...} — комментарий
                                          рецензента (только если непустой).
    comment — необязательный комментарий рецензента: если пуст, блока нет.

    view: «extended» (расширенный, по умолчанию) / «compact» (компактный:
    основные счётчики, список категорий, краткое основание; без цитат,
    описаний категорий и полного текста с пометками).
    reviewer_info — необязательная информация о рецензенте (многострочная);
    reviewer_info_pos — «top» (сверху рецензии) / «bottom» (снизу, перед
    подписью crafted by). Пустой текст — секции нет нигде.
    """
    secs = []
    words = facts["words"]
    lines = facts["lines"]
    compact = str(view or REVIEW_VIEW_EXTENDED).strip().lower() == REVIEW_VIEW_COMPACT

    # 1) Общая характеристика — ТОЛЬКО числа
    p1 = [
        "Объём: %d слов, %d символов, %d строк." % (words, facts["chars"], lines),
        "Уникальных словоформ: %d (%.0f%% от объёма)." % (
            facts["uniq"], facts["lex_ratio"] * 100),
    ]
    if not compact:
        if facts["repeat_lines"]:
            p1.append("Повторяющихся строк: %d, максимум повторов одной строки: %d." % (
                facts["repeat_lines"], facts["repeat_max"]))
        else:
            p1.append("Повторяющихся строк нет.")
    if facts["marks_total"]:
        detail = ", ".join("%s — %d" % (c["name"], c["count"]) for c in facts["cats"])
        p1.append("Меток разметки: %d (%s); пар: %d." % (
            facts["marks_total"], detail, facts["pairs_total"]))
    else:
        p1.append("Меток разметки: 0; пар: %d." % facts["pairs_total"])
    # Задача 14: счётчики по полярностям (из metadata категорий, а не из имён).
    # В компактном отчёте это главные числа; в расширенном — дополнение.
    pst = facts.get("polarity_stats") or mb.polarity_stats(facts.get("fragments"))
    pos_n = int((pst.get(mb.POLARITY_POSITIVE) or {}).get("unique", 0))
    neg_n = int((pst.get(mb.POLARITY_NEGATIVE) or {}).get("unique", 0))
    neu_n = int((pst.get(mb.POLARITY_NEUTRAL) or {}).get("unique", 0))
    p1.append("Положительные маркеры: %d" % pos_n)
    p1.append("Негативные маркеры: %d" % neg_n)
    if neu_n:
        p1.append("Нейтральные маркеры: %d" % neu_n)
    secs.append({"heading": "Общая характеристика", "emoji": "📋",
                 "social_title": "СЧЁТЧИКИ", "paragraphs": p1,
                 "blocks": [{"kind": "text", "text": x} for x in p1]})

    # 2) Разбор по категориям — по каждой категории с метками
    paras, blocks = [], []
    seen_quotes = set()
    if facts["cats"]:
        for c in facts["cats"]:
            head = "%s — %d фрагм." % (c["name"], c["count"])
            paras.append(head)
            q_items = list(c.get("quote_items") or [])
            blocks.append({"kind": "cat", "name": c["name"], "color": c["color"],
                           "count": c["count"],
                           "desc": "" if compact else c["desc"],
                           "quotes": [] if compact else list(c["quotes"]),
                           "quote_items": [] if compact else q_items,
                           "text": head})
            if c["desc"] and not compact:
                paras.append("    %s" % c["desc"])
                blocks.append({"kind": "desc", "text": c["desc"]})
            if compact:
                continue
            # Цитаты. Мультикатегорийный фрагмент относится к нескольким
            # категориям: в общем отчёте он не повторяется «молча» — при
            # первом появлении перечисляются ВСЕ категории, при повторе в
            # другой категории стоит пояснение «тот же фрагмент».
            for it in q_items:
                q = it.get("text", "")
                names = [x for x in (it.get("categories") or []) if x]
                note = ""
                if len(names) > 1:
                    if _norm_ws(q) in seen_quotes:
                        note = " — тот же фрагмент: %s" % ", ".join(names)
                    else:
                        note = " — %s" % ", ".join(names)
                seen_quotes.add(_norm_ws(q))
                paras.append("    «%s»%s" % (q, note))
    else:
        paras.append("Отмеченных категорий нет.")
        blocks.append({"kind": "unmarked", "text": "Отмеченных категорий нет."})
    unmarked = list(facts["unmarked"])
    if unmarked:
        if len(unmarked) == 1:
            un = "Категория %s не отмечена." % unmarked[0]
        else:
            un = "Категории %s не отмечены." % ", ".join(unmarked)
        paras.append(un)
        blocks.append({"kind": "unmarked", "text": un})
    secs.append({"heading": "Разбор по категориям", "emoji": "🔍",
                 "social_title": "МАРКЕРЫ", "paragraphs": paras, "blocks": blocks,
                 "unmarked": unmarked})

    # 2.1) Рифмовочные пары (задача 16) — ТОЛЬКО подтверждённые контекстом
    # пары; одиночные совпадения группы перечисляются отдельно и НЕ
    # показываются как рифмовочная пара. Секции нет, если связей нет.
    rhyme_pairs = list(facts.get("rhyme_pairs") or [])
    rhyme_unpaired = list(facts.get("rhyme_unpaired") or [])
    if rhyme_pairs or rhyme_unpaired:
        rparas, rblocks = [], []
        if rhyme_pairs:
            rparas.append("Рифмовочные пары:")
            rblocks.append({"kind": "text", "text": "Рифмовочные пары:"})
            for i, rel in enumerate(rhyme_pairs, start=1):
                left, right = rel.get("left") or {}, rel.get("right") or {}
                line1 = "%d. %s ↔ %s" % (i, left.get("text", ""),
                                         right.get("text", ""))
                rparas.append(line1)
                rblocks.append({"kind": "text", "text": line1})
                if not compact:
                    det = ("    Строки: %d–%d; группа: %s; уверенность: %d%%"
                           % (int(left.get("line_index", 0)) + 1,
                              int(right.get("line_index", 0)) + 1,
                              rel.get("group_name") or "",
                              round(float(rel.get("confidence") or 0) * 100)))
                    rparas.append(det)
                    rblocks.append({"kind": "text", "text": det})
        if rhyme_unpaired:
            rparas.append("Отдельные совпадения группы (без подтверждённой "
                          "пары):")
            rblocks.append({"kind": "text",
                            "text": "Отдельные совпадения группы (без "
                                    "подтверждённой пары):"})
            for u in rhyme_unpaired:
                line = "- %s (%s)" % (u.get("text", ""),
                                      u.get("group_name") or "")
                rparas.append(line)
                rblocks.append({"kind": "text", "text": line})
        secs.append({"heading": "Рифмовочные пары", "emoji": "🎵",
                     "social_title": "РИФМЫ", "paragraphs": rparas,
                     "blocks": rblocks})

    # 2.2) Сильные стороны и зоны для внимания (задача 14) — ТОЛЬКО по
    # полярности категории из метаданных (не по названию). Секция есть,
    # только если есть положительные или негативные категории с метками.
    pos_cats = [c for c in facts["cats"]
                if mb.cat_polarity(c) == mb.POLARITY_POSITIVE]
    neg_cats = [c for c in facts["cats"]
                if mb.cat_polarity(c) == mb.POLARITY_NEGATIVE]
    neu_cats = [c for c in facts["cats"]
                if mb.cat_polarity(c) == mb.POLARITY_NEUTRAL]
    if pos_cats or neg_cats:
        comp = mb.score_components(facts)
        p2, b2 = [], []
        if pos_cats:
            if neg_cats:
                p2.append("Сильные стороны:")
            else:
                p2.append("В тексте обнаружены сильные стороны:")
            b2.append({"kind": "text", "text": p2[-1]})
            for c in pos_cats:
                line = "- %s — %d" % (c["name"], c["count"])
                p2.append(line)
                b2.append({"kind": "text", "text": line})
                if not compact:
                    w = mb.cat_weight(c)
                    contrib = abs(w) * float(c.get("word_count", c["count"]))
                    wl = ("    вес: %+.1f, вклад в формулу: +%.1f"
                          % (w, contrib))
                    p2.append(wl)
                    b2.append({"kind": "text", "text": wl})
        if neg_cats:
            if pos_cats:
                p2.append("Зоны для внимания:")
            else:
                p2.append("В тексте обнаружены проблемные признаки:")
            b2.append({"kind": "text", "text": p2[-1]})
            for c in neg_cats:
                line = "- %s — %d" % (c["name"], c["count"])
                p2.append(line)
                b2.append({"kind": "text", "text": line})
                if not compact:
                    w = mb.cat_weight(c)
                    contrib = abs(w) * float(c.get("word_count", c["count"]))
                    wl = ("    вес: %+.1f, вклад в формулу: -%.1f"
                          % (w, contrib))
                    p2.append(wl)
                    b2.append({"kind": "text", "text": wl})
        if not compact and neu_cats:
            p2.append("Нейтральные маркеры:")
            b2.append({"kind": "text", "text": p2[-1]})
            for c in neu_cats:
                line = "- %s — %d" % (c["name"], c["count"])
                p2.append(line)
                b2.append({"kind": "text", "text": line})
        if pos_cats and neg_cats:
            p2.append("Итоговая оценка учитывает положительные и "
                      "отрицательные признаки.")
        elif pos_cats:
            p2.append("Негативные маркеры не обнаружены.")
        else:
            p2.append("Положительные маркеры не обнаружены.")
        b2.append({"kind": "text", "text": p2[-1]})
        if not compact:
            expl = ("Формула: 10 + %.1f (положительные) − %.1f (негативные) "
                    "− %.1f (повторы)."
                    % (comp.get("positive_score", 0.0),
                       comp.get("negative_score", 0.0),
                       comp.get("repeat_penalty", 0.0)))
            p2.append(expl)
            b2.append({"kind": "text", "text": expl})
        secs.append({"heading": "Сильные стороны и зоны для внимания",
                     "emoji": "⚖️", "social_title": "БАЛАНС",
                     "paragraphs": p2, "blocks": b2,
                     "is_polarity": True})

    # 2.5) Текст с пометками — ПОСЛЕ разбора по категориям, ПЕРЕД «Выводом».
    # Полный текст произведения; размеченные фрагменты: >>фрагмент<< (Категория).
    # Управляется галочкой «Приложить текст с пометками» (attach_text).
    # В «Для соцсетей» не выводится (is_textmarks — пропуск в render_review_social).
    # В компактном виде отчёта не выводится.
    if attach_text and not compact and facts.get("text_marks"):
        tm_text = facts["text_marks"]
        secs.append({"heading": "Текст с пометками", "emoji": "📝",
                     "social_title": "ТЕКСТ", "paragraphs": [tm_text],
                     "blocks": [{"kind": "textmarks", "text": tm_text}],
                     "is_textmarks": True})

    # 3) Вывод — строка-обоснование вердикта + оценка по формуле
    p3, b3 = [], []
    if facts["marks_total"]:
        basis = "Основание: %s." % "; ".join(
            "%s — %d фрагм." % (c["name"], c["count"]) for c in facts["cats"]).rstrip(".")
    else:
        basis = "Машинные маркеры не найдены; вердикт выставлен вручную."
    p3.append(basis)
    b3.append({"kind": "text", "text": basis})
    vline = "Вердикт: %s." % (verdict or "не задан")
    p3.append(vline)
    b3.append({"kind": "verdict", "text": vline, "verdict": verdict or ""})
    score = _review_score(facts)
    if score is not None:
        comp3 = mb.score_components(facts)
        if comp3.get("positive_score", 0.0) > 0:
            # Задача 14: положительные маркеры учитываются в оценке
            sline = ("Оценка: %d/10 (формула: 10 + положительные − "
                     "негативные − повторы)." % score)
        else:
            sline = ("Оценка: %d/10 (формула: 10 − 0.5 × метки на 100 слов − "
                     "10 × доля повторов)." % score)
        p3.append(sline)
        b3.append({"kind": "text", "text": sline})
    secs.append({"heading": "Вывод", "emoji": "💭", "social_title": "ОСНОВАНИЕ",
                 "paragraphs": p3, "blocks": b3})

    # 4) Комментарий рецензента — только если непустой (после «Вывода»).
    # Комментарий и вердикт — разные сущности: вердикт в блоке «Вывод»,
    # комментарий — отдельный блок с подписью рецензента.
    comment = (comment or "").strip()
    if comment:
        secs.append({"heading": "Комментарий рецензента", "emoji": "💬",
                     "social_title": "КОММЕНТАРИЙ", "paragraphs": [comment],
                     "blocks": [{"kind": "comment", "text": comment,
                                 "signature": reviewer or ""}],
                     "is_comment": True})

    # 5) Информация о рецензенте (необязательная настройка). Не заменяет
    # вердикт и не заменяет статичную подпись crafted by ПараТел.
    info = str(reviewer_info or "").strip()
    if info:
        info_lines = [ln.rstrip() for ln in info.splitlines()]
        while info_lines and not info_lines[0].strip():
            info_lines.pop(0)
        while info_lines and not info_lines[-1].strip():
            info_lines.pop()
        info_sec = {
            "heading": "Информация о рецензенте", "emoji": "👤",
            "social_title": "РЕЦЕНЗЕНТ", "paragraphs": info_lines,
            "blocks": [{"kind": "text", "text": ln} for ln in info_lines],
            "is_reviewer_info": True,
        }
        if str(reviewer_info_pos or REVIEWER_INFO_BOTTOM).strip().lower() \
                == REVIEWER_INFO_TOP:
            secs.insert(0, info_sec)
        else:
            secs.append(info_sec)
    return secs


def _wrap_social(paragraph, limit=300):
    """Режет абзац на куски <= limit символов по границам предложений/слов."""
    paragraph = re.sub(r"\s+", " ", paragraph or "").strip()
    if len(paragraph) <= limit:
        return [paragraph] if paragraph else []
    chunks, cur = [], ""
    for sent in re.split(r"(?<=[.!?…])\s+", paragraph):
        if len(cur) + len(sent) + 1 <= limit:
            cur = (cur + " " + sent).strip()
        else:
            if cur:
                chunks.append(cur)
            while len(sent) > limit:
                cut = sent.rfind(" ", 0, limit)
                if cut <= 0:
                    cut = limit
                chunks.append(sent[:cut].strip())
                sent = sent[cut:].strip()
            cur = sent
    if cur:
        chunks.append(cur)
    return chunks


def render_review_md(sections, title, author, reviewer, verdict, brand=""):
    """Формат «Рецензия» — полный текст строго из фактов (секции + цитаты).
    brand — бренд-подпись: самая последняя строка; статичная часть
    «crafted by ПараТел» выводится ВСЕГДА (даже при пустом brand)."""
    brand = (brand or "").strip() or DEFAULT_CRAFTED_BY
    out = []
    out.append("Рецензия: «%s»" % (title or "без названия"))
    meta = []
    if author:
        meta.append("Автор: %s" % author)
    meta.append("Вердикт: %s" % (verdict or "не задан"))
    if reviewer:
        meta.append("Рецензент: %s" % reviewer)
    out.append(" · ".join(meta))
    sep = "─" * 40
    for sec in sections:
        out.append("")
        out.append(sec["heading"])
        out.append(sep)
        out.extend(sec["paragraphs"])
        if sec.get("is_comment") and reviewer:
            out.append("— %s" % reviewer)
    last = sections[-1] if sections else {}
    if reviewer and not (last.get("is_comment") or last.get("is_reviewer_info")):
        out.append("")
        out.append("— %s" % reviewer)
    out.append("")
    out.append(brand)
    return "\n".join(out).strip() + "\n"


def render_review_social(sections, title, author, reviewer, verdict, length="средний",
                         include_comment=False, brand="",
                         emoji_style=EMOJI_STYLE_STANDARD, use_emoji=True):
    """Формат «Для соцсетей»: та же фактология, компактно; без markdown.

    Эмодзи-маркеры блоков (🎼 название, ⚖️ вердикт, 📋 счётчики, 🔴 маркеры,
    ✅ не отмечены, 💭 основание), юникод-разделители «─────», заголовки
    заглавными, пустые строки между блоками, абзацы <= ~300 символов.
    length: короткий (без цитат) / средний (по 1 цитате) / полный (все цитаты).
    Цитаты: «фрагмент» (Имя категории) — имя категории у первой цитаты
    группы; несколько фрагментов одной категории подряд — под одним упоминанием.
    include_comment: блок «Комментарий рецензента» только по галочке (по умолч.
    ВЫКЛ); комментарий и вердикт не смешиваются.
    Ни одного утверждения сверх полной рецензии: те же блоки и числа.
    emoji_style / use_emoji: смайлики версии для соцсетей (задача 13.1) —
    «минимальный» / «стандартный» / «выразительный» / «без смайликов»;
    отключение убирает эмодзи ТОЛЬКО из social-версии, факты не меняются.
    """
    short = length == "короткий"
    full = length == "полный"
    sep = "─────"
    tone = _verdict_tone(verdict)
    style = emoji_style if use_emoji else EMOJI_STYLE_NONE

    def _em(key, index=0):
        return social_emoji(key, style, index)

    def _line(emoji, text):
        return ("%s %s" % (emoji, text)) if emoji else text

    out = []
    head = _line(_em("music"), "«%s»" % (title or "без названия"))
    if author:
        head += " — %s" % author
    out.append(head)
    out.append(_line(_em("result"), "ВЕРДИКТ: %s" % (verdict or "не задан")))
    for sec in sections:
        heading = sec["heading"]
        blocks = []
        if sec.get("is_textmarks") or sec.get("is_reviewer_info"):
            continue  # «Текст с пометками» и «О рецензенте» — не для соцсетей
        if sec.get("is_comment"):
            if not include_comment:
                continue
            paras = list(sec["paragraphs"])
            if short:
                paras = paras[:1]
            blocks.append((_em("comment"), "КОММЕНТАРИЙ", paras))
        elif heading == "Общая характеристика":
            paras = list(sec["paragraphs"])
            if short:
                paras = paras[:3]
            blocks.append((_em("analysis"), "СЧЁТЧИКИ", paras))
        elif sec.get("is_polarity"):
            # Задача 14: «БАЛАНС» — сильные стороны и зоны для внимания.
            paras = list(sec["paragraphs"])
            if short:
                paras = paras[:3]
            blocks.append((_em("analysis", 1), "БАЛАНС", paras))
        elif heading == "Разбор по категориям":
            marked = []
            for b in sec["blocks"]:
                if b["kind"] == "cat":
                    marked.append("%s — %d фрагм." % (b["name"], b["count"]))
                    if not short:
                        qs = b["quotes"] if full else b["quotes"][:1]
                        for j, q in enumerate(qs):
                            if j == 0:
                                marked.append("«%s» (%s)" % (q, b["name"]))
                            else:
                                marked.append("«%s»" % q)
                    if full and b.get("desc"):
                        marked.append(b["desc"])
            if marked:
                blocks.append((_em("markers"),
                               "ИИ-МАРКЕРЫ" if tone == "ai" else "МАРКЕРЫ", marked))
            unmarked = [b["text"] for b in sec["blocks"] if b["kind"] == "unmarked"]
            if unmarked:
                blocks.append((_em("positive"), "НЕ ОТМЕЧЕНЫ", unmarked))
        else:  # Вывод
            paras = list(sec["paragraphs"])
            if short:
                paras = paras[:1]
            blocks.append((_em("analysis", 2), "ОСНОВАНИЕ", paras))
        for emoji, btitle, paras in blocks:
            body = []
            for p in paras:
                body.extend(_wrap_social(p, 300))
            if not body:
                continue
            out.append("")
            out.append(sep)
            out.append(_line(emoji, btitle))
            out.extend(body)
    if reviewer:
        out.append("")
        out.append(_line(_em("human", 1), reviewer))
    out.append("")
    out.append((brand or "").strip() or DEFAULT_CRAFTED_BY)
    return "\n".join(out).strip() + "\n"


def _iter_quote_items(b):
    """Единый вид цитат блока категории: quote_items (с офсетами) или,
    для совместимости со старыми записями, quotes без офсетов."""
    items = b.get("quote_items") or []
    if items:
        return items
    return [{"text": q, "start": -1, "end": -1} for q in b.get("quotes", [])]


def _html_mark_style(colors):
    """Inline-стиль визуального диапазона с НЕСКОЛЬКИМИ категориями.

    Tkinter Text и HTML не умеют несколько background у одного диапазона,
    поэтому style одинаковый в редакторе и в HTML:
      1-я категория — основной background (заливка, включая пробелы и
                      пунктуацию внутри диапазона);
      2-я категория — цветная нижняя граница (border-bottom);
      3-я категория — inset-полоса снизу (box-shadow);
      4-я и далее    — ещё одна inset-полоса со смещением.
    Так ни одна категория не теряется и текст остаётся читаемым."""
    colors = [c for c in (colors or []) if c]
    if not colors:
        return "background:#888888;color:#111111;padding:0 2px"
    style = ["background:%s" % colors[0], "color:#111111", "padding:0 2px"]
    if len(colors) > 1:
        style.append("border-bottom:3px solid %s" % colors[1])
    n = 2
    for c in colors[2:]:
        style.append("box-shadow:inset 0 -%dpx 0 %s" % (3 + n, c))
        n += 1
    return ";".join(style)


def _html_quote(it, color, extra_colors=None):
    """HTML-цитата: визуальный диапазон окрашен как в редакторе — один span
    на весь фрагмент (пробелы и пунктуация внутри крашеные, отдельных span
    для пробелов нет). Дополнительные категории диапазона показаны границей
    и inset-полосами. Текст экранируется."""
    e = _html_escape
    q = it.get("text", "")
    a, z = it.get("start", -1), it.get("end", -1)
    colors = [color] + [c for c in (extra_colors or []) if c and c != color]
    if 0 <= a < z <= len(q):
        frag = '<span style="%s">%s</span>' % (
            _html_mark_style(colors), e(q[a:z]))
        return "«%s%s%s»" % (e(q[:a]), frag, e(q[z:]))
    return "«%s»" % e(q)


def _html_escape(s):
    return (str(s if s is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def render_review_html(sections, title, author, reviewer, verdict, date="", brand=""):
    """Формат «Рецензия» в HTML: самодостаточный файл, inline-стили, utf-8.
    Тот же сборщик данных (sections/facts), другая обёртка — строго факты.
    brand — бренд-подпись: футер мелким приглушённым шрифтом; статичная
    часть «crafted by ПараТел» выводится ВСЕГДА (даже при пустом brand)."""
    brand = (brand or "").strip() or DEFAULT_CRAFTED_BY
    v = verdict or "не задан"
    vcolor = TEXT_VERDICT_COLORS.get(v, "#607D8B")
    e = _html_escape
    parts = []
    parts.append("<!DOCTYPE html>")
    parts.append('<html lang="ru">')
    parts.append("<head>")
    parts.append('<meta charset="utf-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1">')
    parts.append("<title>Рецензия: «%s»</title>" % e(title or "без названия"))
    parts.append("</head>")
    parts.append('<body style="margin:0;padding:24px;background:#f2f2f2;color:#222;'
                 "font-family:Georgia,'Times New Roman',serif;line-height:1.55\">")
    parts.append('<div style="max-width:760px;margin:0 auto;background:#ffffff;'
                 'padding:32px 40px;border-radius:10px;box-shadow:0 2px 12px rgba(0,0,0,0.08)">')
    parts.append('<h1 style="margin:0 0 6px;font-size:26px;line-height:1.25">'
                 "Рецензия: «%s»</h1>" % e(title or "без названия"))
    if author:
        parts.append('<p style="margin:0 0 10px;color:#555;font-size:15px">Автор: %s</p>'
                     % e(author))
    parts.append('<p style="margin:0 0 6px"><span style="display:inline-block;padding:4px 12px;'
                 "border-radius:999px;background:%s;color:#ffffff;font-family:system-ui,"
                 'Arial,sans-serif;font-size:13px;font-weight:bold">Вердикт: %s</span></p>'
                 % (vcolor, e(v)))
    for sec in sections:
        parts.append('<hr style="border:none;border-top:1px solid #e0e0e0;margin:20px 0">')
        parts.append('<h2 style="margin:0 0 10px;font-size:15px;letter-spacing:0.06em;'
                     "text-transform:uppercase;color:#777;font-family:system-ui,Arial,"
                     'sans-serif">%s</h2>' % e(sec["heading"]))
        for b in sec.get("blocks", []):
            kind = b.get("kind")
            if kind == "cat":
                ccolor = e(b.get("color") or "#888888")
                parts.append('<div style="margin:14px 0;padding:10px 14px;border-left:4px solid %s;'
                             'background:#fafafa">' % ccolor)
                parts.append('<div style="font-weight:bold;font-size:16px;color:#222">%s '
                             '<span style="color:%s">— %d фрагм.</span></div>'
                             % (e(b["name"]), ccolor, b["count"]))
                if b.get("desc"):
                    parts.append('<div style="margin:4px 0 0;color:#555;font-size:14px;'
                                 'font-family:system-ui,Arial,sans-serif">%s</div>'
                                 % e(b["desc"]))
                for it in _iter_quote_items(b):
                    parts.append('<blockquote style="margin:8px 0 0;padding:2px 0 2px 12px;'
                                 'border-left:2px solid #d0d0d0;font-style:italic;'
                                 'color:#444">%s</blockquote>'
                                 % _html_quote(it, ccolor, it.get("cat_colors")))
                    # мультикатегорийный фрагмент: перечисляем ВСЕ категории
                    qcats = [x for x in (it.get("categories") or []) if x]
                    if len(qcats) > 1:
                        parts.append('<div style="margin:2px 0 0 12px;color:#777;'
                                     'font-size:12px;font-family:system-ui,Arial,'
                                     'sans-serif">Категории: %s</div>'
                                     % e(", ".join(qcats)))
                parts.append("</div>")
            elif kind == "textmarks":
                parts.append('<div style="margin:14px 0;padding:12px 14px;background:#fafafa;'
                             'border:1px solid #e0e0e0;border-radius:6px;white-space:pre-wrap;'
                             "font-family:Consolas,'Courier New',monospace;font-size:14px;"
                             'line-height:1.5;color:#222">%s</div>' % e(b.get("text", "")))
            elif kind == "quote":
                parts.append('<blockquote style="margin:8px 0 0;padding:2px 0 2px 12px;'
                             'border-left:2px solid #d0d0d0;font-style:italic;'
                             'color:#444">«%s»</blockquote>' % e(b["text"]))
            elif kind == "comment":
                parts.append('<div style="margin:14px 0;padding:12px 16px;background:#f0f0f0;'
                             'border-radius:6px;font-style:italic;color:#333">%s</div>'
                             % e(b["text"]))
                if b.get("signature"):
                    parts.append('<p style="margin:4px 0 0;text-align:right;font-style:italic;'
                                 'color:#555">— %s</p>' % e(b["signature"]))
            elif kind == "verdict":
                parts.append('<p style="margin:8px 0;font-weight:bold;color:%s">%s</p>'
                             % (vcolor, e(b["text"])))
            elif kind == "desc":
                parts.append('<p style="margin:4px 0;color:#555;font-size:14px;'
                             'font-family:system-ui,Arial,sans-serif">%s</p>' % e(b["text"]))
            else:
                parts.append('<p style="margin:8px 0">%s</p>' % e(b.get("text", "")))
    parts.append('<hr style="border:none;border-top:1px solid #e0e0e0;margin:24px 0 14px">')
    sig = "— %s" % e(reviewer) if reviewer else "— рецензент не указан"
    # если последняя секция — комментарий или информация о рецензенте,
    # отдельная подпись не нужна (она уже есть в блоке)
    last_sec = sections[-1] if sections else {}
    if not (last_sec.get("is_comment") or last_sec.get("is_reviewer_info")):
        parts.append('<p style="margin:0;text-align:right;font-style:italic">%s</p>' % sig)
    if date:
        parts.append('<p style="margin:2px 0 0;text-align:right;color:#888;font-size:13px;'
                     'font-family:system-ui,Arial,sans-serif">%s</p>' % e(date))
    parts.append('<p style="margin:8px 0 0;text-align:right;color:#999;font-size:11px;'
                 'font-family:system-ui,Arial,sans-serif">%s</p>' % e(brand))
    parts.append("</div>")
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts) + "\n"


def build_review_all(text, words, marks, pairs, cats, verdict, title, author,
                     reviewer, length="средний", date="", comment="",
                     include_comment=False, attach_text=True, brand="",
                     reviewer_info="", reviewer_info_pos=REVIEWER_INFO_BOTTOM,
                     view=REVIEW_VIEW_EXTENDED,
                     emoji_style=EMOJI_STYLE_STANDARD, use_emoji=True,
                     meta=None, mark_filter=None, rhyme=None):
    """Все формы отчёта из ОДНОГО набора фактов: review / social / html.
    comment — необязательный комментарий рецензента (пусто → блока нет);
    в «Рецензию» и HTML вставляется после «Вывода» с подписью рецензента,
    в «Для соцсетей» — только при include_comment=True.
    attach_text — блок «Текст с пометками» в «Рецензии» и HTML (между
    «Разбором» и «Выводом»); в соцсети не выводится.
    brand — бренд-подпись (последняя строка во всех форматах); статичная
    часть «crafted by ПараТел» присутствует всегда.
    reviewer_info / reviewer_info_pos — необязательная информация о
    рецензенте (сверху/снизу рецензии, перед crafted by ПараТел).
    view — «extended» (расширенный) / «compact» (компактный).
    emoji_style / use_emoji — смайлики версии для соцсетей.
    meta — mark_meta станка (источник метки в структуре фрагментов).
    """
    facts = review_facts(text, words, marks, pairs, cats, meta=meta,
                         rhyme=rhyme)
    if mark_filter:
        # Задача 14: «Сформировать отчёт только по выбранным маркерам».
        # Исходная разметка (marks) и полный отчёт НЕ меняются — это
        # отдельный снимок фактов; выбранный фильтр сохраняется в отчёте.
        facts = filter_review_facts(facts, mark_filter, cats)
    sections = build_review_sections(facts, verdict, title, author, reviewer,
                                     comment=comment, attach_text=attach_text,
                                     reviewer_info=reviewer_info,
                                     reviewer_info_pos=reviewer_info_pos,
                                     view=view)
    return {
        "facts": facts,
        "filter": dict(mark_filter or {}),
        "sections": sections,
        "review": render_review_md(sections, title, author, reviewer, verdict,
                                   brand=brand),
        "social": render_review_social(sections, title, author, reviewer, verdict,
                                       length, include_comment=include_comment,
                                       brand=brand, emoji_style=emoji_style,
                                       use_emoji=use_emoji),
        "html": render_review_html(sections, title, author, reviewer, verdict, date,
                                   brand=brand),
    }


def build_review_texts(text, words, marks, pairs, cats, verdict, title, author,
                       reviewer, length="средний", comment="", include_comment=False,
                       attach_text=True, brand="", **kwargs):
    """Возвращает (рецензия_текст, соцсети_текст) из одного набора фактов."""
    bundle = build_review_all(text, words, marks, pairs, cats, verdict, title,
                              author, reviewer, length, comment=comment,
                              include_comment=include_comment,
                              attach_text=attach_text, brand=brand, **kwargs)
    return bundle["review"], bundle["social"]


def add_comment_history(history, comment, limit=10):
    """История непустых комментариев рецензента: дедупликация (повтор
    переносится в начало), пустые не хранятся, максимум limit записей."""
    c = (comment or "").strip()
    out = []
    for x in (history or []):
        x = str(x or "").strip()
        if x and x != c and x not in out:
            out.append(x)
    if c:
        out.insert(0, c)
    return out[:limit]


# ---------------------------------------------------------------- подсказки,
# placeholder-поля и активация окон (задача «FAQ, подсказки, активация»)

_TOOLTIP = {"enabled": True, "delay": 450, "win": None, "after": None,
            "owner": None, "text": ""}


def tooltips_enabled():
    """Показывать ли подсказки интерфейса (настройка settings.json)."""
    return bool(_TOOLTIP.get("enabled", True))


def set_tooltips_enabled(flag):
    """Включает/отключает подсказки. Выключение закрывает уже показанную
    подсказку и отменяет запланированные показы (ТЗ раздел 8)."""
    _TOOLTIP["enabled"] = bool(flag)
    if not flag:
        hide_tooltip()


def hide_tooltip():
    """Скрыть подсказку и отменить отложенный показ."""
    owner = _TOOLTIP.get("owner")
    after = _TOOLTIP.get("after")
    if after is not None and owner is not None:
        try:
            owner.after_cancel(after)
        except Exception:
            pass
    _TOOLTIP["after"] = None
    win = _TOOLTIP.get("win")
    if win is not None:
        try:
            win.destroy()
        except Exception:
            pass
        _TOOLTIP["win"] = None
    _TOOLTIP["text"] = ""


def _tooltip_show(widget, text):
    """Показать подсказку рядом с виджетом (единый переиспользуемый
    контейнер — не десятки независимых окон)."""
    if not _TOOLTIP.get("enabled") or not text:
        return
    try:
        if not widget.winfo_exists():
            return
        top = widget.winfo_toplevel()
        x = widget.winfo_rootx() + 12
        y = widget.winfo_rooty() + widget.winfo_height() + 6
        tip = tk.Toplevel(top)
        tip.wm_overrideredirect(True)
        tip.wm_geometry("+%d+%d" % (int(x), int(y)))
        tk.Label(tip, text=text, justify="left", background="#FFFFE0",
                 foreground="#000000", relief="solid", borderwidth=1,
                 padx=6, pady=3, wraplength=420).pack()
        _TOOLTIP["win"] = tip
        _TOOLTIP["text"] = text
    except Exception:
        _TOOLTIP["win"] = None


def add_tooltip(widget, text, delay=None):
    """Подсказка при наведении на виджет (задержка ~400 мс). Текст также
    сохраняется в widget._tooltip_text — для тестов и документации."""
    if widget is None:
        return widget
    text = str(text or "").strip()
    if not text:
        return widget
    try:
        widget._tooltip_text = text
    except Exception:
        pass

    def _schedule(_e=None):
        hide_tooltip()
        if not _TOOLTIP.get("enabled"):
            return
        try:
            owner = widget.winfo_toplevel()
        except Exception:
            return
        d = int(_TOOLTIP.get("delay", 450) if delay is None else delay)

        def _fire():
            _TOOLTIP["after"] = None
            try:
                if not widget.winfo_exists():
                    return
            except Exception:
                return
            _tooltip_show(widget, text)
        try:
            _TOOLTIP["owner"] = owner
            _TOOLTIP["after"] = owner.after(d, _fire)
        except Exception:
            _TOOLTIP["after"] = None

    def _leave(_e=None):
        hide_tooltip()

    try:
        widget.bind("<Enter>", _schedule, add="+")
        widget.bind("<Leave>", _leave, add="+")
        widget.bind("<ButtonPress>", _leave, add="+")
        widget.bind("<Destroy>", _leave, add="+")
    except Exception:
        pass
    return widget


def get_tooltip_text(widget):
    """Текст подсказки виджета ('' — подсказки нет)."""
    return getattr(widget, "_tooltip_text", "") or ""


def set_help_text(widget, title, description):
    """Единая подсказка «Заголовок — описание» для кнопок, вкладок, полей
    и функциональных областей интерфейса."""
    t = str(title or "").strip()
    d = str(description or "").strip()
    text = ("%s — %s" % (t, d)) if (t and d) else (t or d)
    return add_tooltip(widget, text)


def set_placeholder(widget, text, color="#9A9A9A"):
    """Placeholder для Entry/ttk.Entry: серый текст в пустом поле.
    Исчезает при фокусе, возвращается при потере фокуса (если поле пусто),
    НЕ попадает в StringVar и не сохраняется как значение."""
    if widget is None or not str(text or "").strip():
        return widget
    ph = str(text).strip()
    state = {"text": ph, "var": "", "shown": False, "fg": None}
    try:
        state["fg"] = widget.cget("fg")
    except Exception:
        state["fg"] = None
    try:
        if "textvariable" in widget.keys():
            state["var"] = str(widget.cget("textvariable") or "")
    except Exception:
        state["var"] = ""
    try:
        widget._placeholder = ph
    except Exception:
        pass

    def _show(_e=None):
        if state["shown"]:
            return
        try:
            cur = widget.get()
        except Exception:
            return
        if str(cur or "").strip():
            return
        try:
            if state["var"]:
                widget.configure(textvariable="")  # не трогаем StringVar
            widget.delete(0, "end")
            widget.insert(0, ph)
            widget.configure(fg=color)
            state["shown"] = True
        except Exception:
            state["shown"] = False

    def _hide(_e=None):
        if not state["shown"]:
            return
        try:
            widget.delete(0, "end")
            if state["fg"] is not None:
                widget.configure(fg=state["fg"])
            if state["var"]:
                widget.configure(textvariable=state["var"])
        except Exception:
            pass
        state["shown"] = False

    def _focus_in(_e=None):
        _hide()

    def _focus_out(_e=None):
        _show()

    try:
        widget.bind("<FocusIn>", _focus_in, add="+")
        widget.bind("<FocusOut>", _focus_out, add="+")
        widget.bind("<Destroy>", lambda e: hide_tooltip(), add="+")
    except Exception:
        pass
    try:
        widget._placeholder_show = _show
        widget._placeholder_hide = _hide
    except Exception:
        pass
    return widget


def set_placeholder_overlay(text_widget, text, color="#9A9A9A"):
    """Placeholder для поля Text: подсказка рисуется поверх поля отдельным
    Label — содержимое Text (слова, метки) не меняется. Возвращает функцию
    обновления (её вызывают после загрузки/очистки текста)."""
    if text_widget is None or not str(text or "").strip():
        return None
    ph = str(text).strip()
    state = {"lbl": None, "shown": False}
    try:
        lbl = tk.Label(text_widget, text=ph, fg=color,
                       bg=text_widget.cget("bg"))
        lbl.bind("<Button-1>", lambda e: text_widget.focus_set())
        state["lbl"] = lbl
    except Exception:
        return None
    try:
        text_widget._placeholder = ph
    except Exception:
        pass

    def update(_e=None):
        try:
            empty = text_widget.get("1.0", "end-1c").strip() == ""
        except Exception:
            return
        focused = False
        try:
            focused = text_widget.focus_get() is text_widget
        except Exception:
            focused = False
        lbl = state["lbl"]
        if lbl is None:
            return
        if empty and not focused:
            if not state["shown"]:
                try:
                    lbl.configure(bg=text_widget.cget("bg"), fg=color)
                    lbl.place(x=8, y=6)
                    state["shown"] = True
                except Exception:
                    state["shown"] = False
        elif state["shown"]:
            try:
                lbl.place_forget()
            except Exception:
                pass
            state["shown"] = False

    try:
        text_widget.bind("<FocusIn>", update, add="+")
        text_widget.bind("<FocusOut>", update, add="+")
        text_widget.bind("<KeyRelease>", update, add="+")
        text_widget.bind("<Configure>", update, add="+")
    except Exception:
        pass
    return update


def import_fragment_summary(plan, cat_name=""):
    """Текст предпросмотра импорта фрагментов (задача 13.1).

    Дубликат — только одинаковый фрагмент ВНУТРИ одной категории. Тот же
    фрагмент в другой категории — НЕ дубликат (мультикатегорийность):
    показывается отдельно с пояснением."""
    plan = plan or {}
    cat_name = cat_name or "?"
    summary = ("Файл содержит: %d значений\n"
               "Новых фрагментов: %d\n"
               "Уже существующих в категории «%s»: %d\n"
               "Совпадений с другими категориями: %d\n"
               "Дубликатов внутри файла: %d\n"
               "Пустых значений: %d\n"
               "Разделитель: %s" % (
                   plan.get("total", 0), len(plan.get("new") or []), cat_name,
                   len(plan.get("existing") or []),
                   len(plan.get("other_categories") or []),
                   len(plan.get("duplicates_inside") or []),
                   plan.get("empty", 0), plan.get("separator", "none")))
    if plan.get("other_categories"):
        lines = []
        for item in plan["other_categories"][:10]:
            lines.append("«%s» также есть в категории «%s»." % (
                item.get("text", ""), "», «".join(item.get("categories") or [])))
        lines.append("Это не считается дубликатом: одинаковый фрагмент в "
                     "разных категориях — допустимое состояние.")
        lines.append("Межкатегорийные совпадения не удаляются автоматически.")
        summary += "\n\n" + "\n".join(lines)
    return summary


def _drop_topmost(win):
    """Снять временный topmost (окно не должно оставаться поверх навсегда)."""
    try:
        if win.winfo_exists():
            win.attributes("-topmost", False)
    except Exception:
        pass


def activate_window(win, parent=None, modal=False):
    """Показать/поднять окно и сделать его активным (ТЗ раздел 9).
    modal=True — grab_set ТОЛЬКО для модальных диалогов; большие рабочие
    окна (База, статистика, настройки) главное окно не блокируют."""
    if win is None:
        return None
    try:
        if not win.winfo_exists():
            return win
    except Exception:
        return win
    if parent is not None:
        try:
            # transient только для видимого родителя: у скрытого (withdrawn)
            # мастера Tk прячет и дочернее окно.
            if parent.winfo_viewable():
                win.transient(parent)
        except Exception:
            pass
    for fn in ("deiconify", "lift", "focus_force"):
        try:
            getattr(win, fn)()
        except Exception:
            pass
    try:
        win.attributes("-topmost", True)
        win.after(120, lambda: _drop_topmost(win))
    except Exception:
        pass
    if modal:
        try:
            win.grab_set()
        except Exception:
            pass
    try:
        win._activated = True
    except Exception:
        pass
    return win


# Подсказки для кнопок раздела «Источники текстов» (текст кнопки → подсказка).
SRC_BUTTON_TIPS = {
    "Добавить источник…": "Подключить папку или файл с текстами как источник датасета.",
    "Добавить папку…": "Подключить папку с .txt — все файлы рекурсивно станут источником.",
    "Добавить файлы…": "Подключить выбранные .txt-файлы как один источник.",
    "Подключить JSONL…": "Подключить файл .jsonl: одна строка — один текст.",
    "Подключить CSV…": "Подключить файл .csv с колонкой текста.",
    "Подключить SQLite…": "Подключить базу .sqlite/.db с таблицей текстов.",
    "Изменить источник…": "Переименовать источник или изменить путь к нему.",
    "Включить/выключить": "Включённый источник участвует в поиске и счётчиках, "
                          "выключенный — нет (файлы не удаляются).",
    "Удалить подключение": "Убрать источник из датасета. Файлы на диске остаются.",
    "Открыть папку": "Открыть папку источника в проводнике Windows.",
    "Сканировать источник": "Пересчитать число произведений в источнике.",
    "Переиндексировать выбранный": "Пересобрать вхождения только по выбранному источнику.",
    "Переиндексировать все": "Пересобрать индекс по всем включённым источникам.",
}


# ---------------------------------------------------------------- документация

DOCS_DIR = BASE_DIR / "docs"

# Документы, доступные из окна «Справка» (файл → подпись кнопки).
DOCS_LINKS = (
    ("FAQ.md", "Открыть FAQ"),
    ("USER_GUIDE.md", "Руководство пользователя"),
    ("DATASETS.md", "Датасеты и источники"),
    ("TROUBLESHOOTING.md", "Решение проблем"),
)


def docs_file(name="FAQ.md"):
    """Путь к файлу документации (или None, если файла нет)."""
    p = DOCS_DIR / str(name or "FAQ.md")
    try:
        return p if p.exists() else None
    except Exception:
        return None


def read_docs(name="FAQ.md"):
    """Текст документа из docs/ ('' — если файла нет или он не читается)."""
    p = docs_file(name)
    if p is None:
        return ""
    for enc in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
        try:
            return p.read_text(encoding=enc)
        except Exception:
            continue
    return ""


def open_docs(name="FAQ.md", external=False):
    """Открыть документ из docs/.

    external=False (по умолчанию) — ничего не делает и возвращает True, если
    файл существует: документацию показывает сама программа (окно App._open_docs).
    external=True — отдать файл внешнему просмотрщику: Блокнот (notepad.exe),
    затем os.startfile, затем webbrowser. На чистой Windows .md ни с чем не
    ассоциирован, поэтому первым идёт именно Блокнот."""
    p = docs_file(name)
    if p is None:
        try:
            messagebox.showinfo(
                "Документация",
                "Файл docs\\%s не найден. Ожидается папка docs рядом с "
                "marker_tool.py." % name)
        except Exception:
            pass
        return False
    if not external:
        return True
    try:
        import subprocess
        subprocess.Popen(["notepad.exe", str(p)])
        return True
    except Exception:
        pass
    try:
        if hasattr(os, "startfile"):
            os.startfile(str(p))
            return True
    except Exception:
        pass
    try:
        import webbrowser
        webbrowser.open(p.as_uri())
        return True
    except Exception:
        pass
    try:
        messagebox.showinfo("Документация", "Файл: %s" % p)
    except Exception:
        pass
    return False


# ---------------------------------------------------------------- приложение

class App:
    def __init__(self, root):
        self.root = root
        root.title("Станок разметки — детектор ИИ-песен")
        root.geometry("1280x760")
        root.minsize(1100, 700)
        ensure_dirs()
        migrate_legacy_folders()

        st = self._raw_settings()
        self.cats = normalize_categories(st.get("categories"))
        # Задача 14: безопасная миграция полярности. Старые категории без
        # polarity получают negative (так работала прежняя формула) и
        # результат ФИКСИРУЕТСЯ в settings.json (не угадывается по имени).
        self.cats, _pol_migrated = mb.migrate_categories_polarity(self.cats)
        # миграция фиксируется в settings.json при следующем сохранении
        # настроек (до построения интерфейса _save_settings не вызываем)
        self.polarity_migrated = list(_pol_migrated)

        def _int(key, default, lo, hi):
            try:
                return max(lo, min(hi, int(st.get(key, default))))
            except Exception:
                return default

        theme = st.get("theme")
        if theme not in THEMES:
            theme = "light"
        self.var_theme = tk.StringVar(value=theme)
        self.var_font_family = tk.StringVar(value=str(st.get("font_family") or "Consolas"))
        self.var_font_size = tk.IntVar(value=_int("font_size", 12, 8, 28))
        self.var_warmth = tk.IntVar(value=_int("warmth", 50, 0, 100))
        self.var_reviewer = tk.StringVar(value=str(st.get("reviewer") or ""))
        # бренд-подпись: brand_line (пусто → только статичная часть) +
        # СТАТИЧНАЯ часть «crafted by ПараТел» (не изменяется настройками)
        self.var_brand_line = tk.StringVar(
            value=str(st.get("brand_line") if st.get("brand_line") is not None
                      else DEFAULT_BRAND_LINE))
        self.var_crafted_by = tk.StringVar(value=DEFAULT_CRAFTED_BY)
        # Информация о рецензенте (многострочная, необязательная) и её
        # положение в рецензии (сверху / снизу, перед crafted by ПараТел).
        self.var_reviewer_info = tk.StringVar(value=str(st.get("reviewer_info") or ""))
        _ri_pos = str(st.get("reviewer_info_pos") or "").strip().lower()
        if _ri_pos not in REVIEWER_INFO_POSITIONS:
            _ri_pos = REVIEWER_INFO_BOTTOM
        self.var_reviewer_info_pos = tk.StringVar(value=_ri_pos)
        # Вид отчёта: компактный / расширенный (совместимость: «короткий»,
        # «средний», «полный» — это длина версии для соцсетей, она сохранена).
        _view = str(st.get("report_view") or "").strip().lower()
        if _view not in REVIEW_VIEWS:
            _view = REVIEW_VIEW_EXTENDED
        self.var_report_view = tk.StringVar(value=_view)
        # Смайлики версии для соцсетей: вкл/выкл + стиль.
        self.var_social_emoji = tk.BooleanVar(value=bool(st.get("social_emoji", True)))
        _emoji_style = str(st.get("social_emoji_style") or "").strip().lower()
        if _emoji_style not in EMOJI_STYLES:
            _emoji_style = EMOJI_STYLE_STANDARD
        self.var_social_emoji_style = tk.StringVar(value=_emoji_style)
        self.var_dataset_dir = tk.StringVar(
            value=str(st.get("dataset_dir") or DEFAULT_DATASET_DIR))
        self.var_tray = tk.BooleanVar(value=bool(st.get("tray", False)))
        # Автоматически добавлять размеченные фрагменты в активную базу
        # маркеров (без дубликатов, в категорию разметки). По умолчанию ВКЛ.
        self.var_auto_add_fragments = tk.BooleanVar(
            value=bool(st.get("auto_add_fragments", True)))
        # Режим повторного автоанализа (по умолчанию — безопасный: только
        # новые совпадения, ручные метки и ручные исключения не трогаются).
        _auto_mode = str(st.get("autoanalysis_mode") or "").strip()
        if _auto_mode not in AUTO_MODES:
            _auto_mode = AUTO_MODE_NEW
        self.var_auto_mode = tk.StringVar(value=_auto_mode)
        # Разделение данных и синхронизация (ТЗ 11): проверка изменений при
        # запуске (по умолчанию ВКЛ), авто-переиндексация после синхронизации
        # (по умолчанию ВЫКЛ — тяжёлая операция только по настройке), состояние
        # активной базы фрагментов и подпись последнего показанного уведомления.
        self.var_check_changes_on_start = tk.BooleanVar(
            value=bool(st.get("check_changes_on_start", True)))
        self.var_auto_reindex = tk.BooleanVar(
            value=bool(st.get("auto_reindex_after_sync", False)))
        self.var_base_enabled = tk.BooleanVar(
            value=bool(st.get("marker_base_enabled", True)))
        self._sync_notice_seen = str(st.get("sync_notice_seen") or "")
        self._sync_report = None
        self._sync_busy = False
        # Подсказки интерфейса (tooltip при наведении). По умолчанию ВКЛ.
        self.var_show_tooltips = tk.BooleanVar(
            value=bool(st.get("show_tooltips", True)))
        set_tooltips_enabled(self.var_show_tooltips.get())
        self.custom_verdicts = [str(x) for x in (st.get("custom_verdicts") or [])
                                if str(x).strip()]
        self.last_title = str(st.get("last_title") or "")
        self.last_author = str(st.get("last_author") or "")
        # комментарий рецензента: последний введённый + история последних 10
        self.last_comment = str(st.get("last_comment") or "")
        self.reviewer_comments = add_comment_history(
            st.get("reviewer_comments") if isinstance(st.get("reviewer_comments"), list) else [],
            "", limit=10)
        self.review_panel_mode = tk.StringVar(value="review")

        self.opt_click_word = tk.BooleanVar(value=bool(st.get("click_word", True)))
        self.opt_topmost = tk.BooleanVar(value=bool(st.get("topmost", False)))
        self.opt_hints = tk.BooleanVar(value=bool(st.get("hints", True)))
        self.opt_clip = tk.BooleanVar(value=bool(st.get("clip", True)))
        self.opt_alpha = tk.DoubleVar(value=float(st.get("alpha", 1.0)))
        self.active_cat = 0
        # Режим «категория → выделение» (задача 13.2): после нажатия
        # категории без выделения она становится АКТИВНОЙ, и следующее
        # выделение мышью автоматически окрашивается ею (ButtonRelease-1).
        self.active_cat_mode = False

        # Тема применяется ДО построения интерфейса.
        self.palette = apply_theme(root, self.var_theme.get(), self.var_warmth.get())

        self.words = []
        self.spans = []
        self.marks = {}
        self.pairs = []
        self.undo_stack = []
        # Redo-стек (задача 13.2): снимки, снятые кнопкой «Снять последнее»
        # (Ctrl+Z). Любое новое действие очищает redo.
        self.redo_stack = []
        # Задача 13.3: статусы произведений, пакетный разбор, навигация.
        # _statuses_cache — загруженное хранилище статусов (statuses.json);
        # batch_nav — список выбранных произведений и текущий индекс;
        # session_reviewed — сколько произведений разобрано в этой сессии;
        # _loading — идёт загрузка текста (не ставить статус in_progress);
        # _saved_snapshot — снимок разметки на момент загрузки/сохранения.
        self._statuses_cache = None
        self.batch_nav = mb.BatchNavigator([])
        self.session_reviewed = 0
        self._loading = False
        self._saved_snapshot = None
        self.batch_win = None
        self.batch_list = None
        self.batch_entries = []
        self.batch_source_var = None
        self.batch_filter_var = None
        self.batch_counts_label = None
        self.batch_open_btn = None
        self.batch_prev_btn = None
        self.batch_next_btn = None
        self.batch_status_label = None
        self.review_banner = None
        self.work_queue_labels = {}
        self.work_queue_title = None
        self.base_stats_label = None
        self.base_stats_btn = None
        self.base_row_info = None
        self.base_stats_data = {}
        # Задача 14: фильтр просмотра разметки (ТОЛЬКО отображение — marks,
        # отчёт и сохранённые файлы не меняются) и режим визуализации.
        self.view_filter = {"mode": mb.VIEW_FILTER_ALL, "category_ids": [],
                            "polarities": []}
        self.view_mode = mb.VIEW_MODE_ALL
        self.view_filter_label = None
        self.view_legend = None
        self.view_filter_combo = None
        self.view_cat_combo = None
        self.view_mode_combo = None
        self.view_matches = []
        self.view_matches_win = None
        self.view_report_scope = "display"
        # Источник каждой метки: (индекс слова, ключ категории) -> {"source",
        # "fragment_id", "category_id"}. Ключ категории — её стабильный id,
        # поэтому сдвиг индексов категорий привязку не рвёт.
        self.mark_meta = {}
        # Ручные исключения авторазметки для ТЕКУЩЕГО текста: автоанализ не
        # возвращает их при обычном повторном запуске (ТЗ раздел 7).
        self.auto_exclusions = []
        # Флаг «автоанализ уже идёт» — второй запуск не стартует.
        self._auto_busy = False
        self.report_items = []
        self.report_labels = []
        self.pending_pair = None
        self.current_path = None
        self.current_verdict = None
        self.library = load_library()
        self.last_clip = ""
        self.clip_pending = None
        self.clip_popup = None
        self.base_win = None
        self.settings_win = None
        self.export_win = None
        self._pair_first = None
        self._accent_widgets = []
        self._base_text_cache = {}
        self._clip_after = None
        self._counter_after = None
        self._hint_after = None
        self.base_search_var = None
        self.base_reports_list = None
        self.base_report_view = None
        self.base_reports_entries = []
        self.tray_icon = None
        self.tray_available = bool(_TRAY_OK)

        # --- база маркеров и датасеты (задача «база фрагментов») ------------
        # self.mb_base — активная база маркеров (MarkerBase),
        # self.mb_dataset — активный датасет (DatasetStore).
        # Ошибки инициализации не должны ронять станок — деградируем тихо.
        self.mb_base = None
        self.mb_dataset = None
        self._mb_init_error = None
        self._mb_migration_report = {}
        try:
            self.mb_base = self._ensure_marker_base(st)
            self.mb_dataset = self._ensure_dataset(st)
        except Exception as exc:  # noqa: BLE001
            self._mb_init_error = str(exc)
        # состояние вкладок «Датасеты» и «База маркеров» окна «База»
        self.mb_cat_sel = None        # id выбранной категории базы
        self.mb_frag_sel = None       # id выбранного фрагмента
        self.mb_cat_filter = "активные"   # активные/архивные/все
        self.mb_search_var = None     # поиск по произведениям (вкладка «Файлы»)
        self.mb_frag_search_var = None  # поиск по фрагментам
        self.mb_verdict_filter = "все"   # фильтр вхождений по вердикту
        self.mb_exact_var = None      # точное совпадение при поиске фрагментов
        self.mb_sort_var = "alpha"    # alpha/uses/works/updated
        self.mb_stats_win = None      # окно статистики фрагмента
        self.search_hits = []         # [(start, end)] текущей подсветки поиска
        self.search_hit_idx = -1      # индекс текущего совпадения
        self.search_nav = None        # панель навигации (счётчик + кнопки)
        # виджеты вкладок «Датасеты»/«База маркеров» (создаются в _open_base)
        self.mb_ds_list = None
        self.mb_ds_view = None
        self.mb_ds_entries = []
        self.mb_ds_info = None
        self.mb_tr_fmt = None
        self.mb_tr_verdict = None
        self.mb_tr_cat = None
        self.mb_tr_cat_box = None
        self.mb_tr_balance = None
        self.mb_tr_info = None
        self.mb_base_box = None
        self.mb_base_var = None
        self.mb_cat_list = None
        self.mb_cat_entries = []
        self.mb_cat_filter_var = None
        self.mb_cat_search_var = None
        self.mb_frag_list = None
        self.mb_frag_entries = []
        self.mb_frag_search_var = None
        self.mb_exact_var = None
        self.mb_verdict_var = None
        self.mb_sort_combo = None
        self.mb_frag_count_label = None
        self.mb_frag_text = None
        self.mb_kind_var = None
        self.mb_source_entry = None
        self.mb_note = None
        self.mb_stats_label = None
        self._mb_stats_tabs = {}
        self._mb_nav_label = None
        self._mb_index_dirty = False
        self._mb_last_export_report = None
        self._mb_tooltip = None
        self.mb_src_list = None
        self.mb_src_entries = []
        self.mb_src_info = None
        self.current_dataset_id = None
        self._mb_stats_filter = "Все"
        # --- производительность (задача 15) ---------------------------------
        # Кэши на уровне приложения (инвалидируются по ключу) и отложенные
        # обновления (debounce) с отменой при закрытии окна.
        self._mb_usage_cache = None       # (key, (usage, cats_usage))
        self._mb_usage_key = None
        self._debounce_handles = {}       # name -> after id
        self._debounce_last = {}          # name -> time (throttle)
        self._bg_tasks = {}               # name -> {"thread", "cancel"}
        self._bg_sync = False             # тесты/оффлайн: выполнять синхронно
        self._auto_running = False        # защита от второго автоанализа
        self._ui_batch_depth = 0          # пакетная перерисовка
        self.mb_frag_status_var = None    # фильтр статуса фрагментов
        self.mb_frag_menu = None
        self._mb_last_save_prompt = False
        # --- рифмовочные группы (задача 16) ----------------------------------
        # Группа — справочник возможных участников; подтверждённая связь
        # (relation) появляется только после контекстной проверки.
        self.rhyme_mode = mb.RHYME_MODE_STRICT
        self.rhyme_relations = []      # подтверждённые пары текущего текста
        self.rhyme_unpaired = []       # одиночные совпадения группы
        self.rhyme_exclusions = []     # ручные разрывы (manual_exclusion)
        self.rhyme_manual = []         # ручные связи (source=manual)
        self.rhyme_selected = None     # {"relation_id", "side", "word"}
        self.rhyme_nav_index = 0
        self._rhyme_link_first = None  # первое слово для ручной связи
        self._rhyme_words = {}         # word_index -> [relation, ...]
        self._rhyme_structure = None
        self.rhyme_info_var = None     # строка «связанный фрагмент» (панель)
        self.rhyme_groups_win = None
        # задача 17: синхронизация имён категорий и папок
        self._cat_sync_win = None
        self._cat_sync_mode_var = None
        self._cat_sync_preview_box = None
        self._cat_sync_last = None
        self._cat_sync_notified = False
        self._cat_scan_win = None
        self._cat_scan_preview_box = None
        self._cat_scan_last = None
        self._cat_light_scan = None
        # профилирование: только диагностика, пользователю не показывается
        try:
            perf.configure(enabled_flag=bool(st.get("profile_enabled", False))
                           or perf.enabled())
        except Exception:
            pass

        self._build()
        self._apply_alpha()
        self._apply_accent()
        self._apply_fonts()
        self._update_counters()
        self._clip_loop()
        self._counter_loop()
        self._setup_hotkeys()
        if self.tray_available and self.var_tray.get():
            self._setup_tray()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        # Проверка изменений в подключённых источниках при запуске (ТЗ 11):
        # быстрый scan без изменения данных, окно — только если есть изменения.
        try:
            self._sync_start_after = self.root.after(900, self._sync_check_on_start)
        except Exception:
            self._sync_start_after = None

    # --- база маркеров и датасеты: инициализация -------------------------

    def _ensure_marker_base(self, st):
        """Активная база маркеров: создать при отсутствии, мигрировать
        категории settings.json и library.json (идемпотентно; при ошибке —
        резервные копии файлов). Пути относительные: data/marker_bases/<id>."""
        base_id = str(st.get("active_marker_base") or "default").strip() or "default"
        root = MARKER_BASES_DIR / base_id
        if (root / "base.json").exists():
            base = mb.MarkerBase(root)
        else:
            base = mb.MarkerBase.create(root, name=base_id)
        self._mb_migration_report = mb.migrate_legacy(
            self.cats, self.library, base,
            backup_paths=[SETTINGS_FILE, LIBRARY_FILE])
        try:
            # задача 17: переименования папок не принимаем молча — при
            # открытии «Базы» показывается уведомление с подтверждением
            base.sync_from_disk(adopt_renames=False)
        except Exception:
            pass
        self._mb_sync_cat_ids(base)
        return base

    def _mb_sync_cat_ids(self, base):
        """У каждой категории станка (self.cats) появляется стабильный
        category_id базы маркеров (по id, иначе по имени). Разметка ссылается
        на category_id, а не только на отображаемое имя (ТЗ раздел 14):
        переименование категории не рвёт связи со фрагментами и отчётами."""
        if base is None:
            return
        changed = False
        for c in self.cats:
            cat = base.get_category(c.get("id")) if c.get("id") else None
            if cat is None:
                cat = base.find_category_by_name(c.get("name", ""))
            if cat is None:
                try:
                    cat = base.add_category(c.get("name", "Без имени"),
                                            c.get("color", "#CCCCCC"),
                                            cat_id=c.get("id"))
                except Exception:
                    continue
            if cat is not None and c.get("id") != cat.get("id"):
                c["id"] = cat.get("id")
                changed = True
        if changed:
            try:
                self._save_settings()
            except Exception:
                pass

    def _ensure_dataset(self, st):
        """Активный датасет: «default» связывается с data/labeled (данные НЕ
        копируются — индекс строится по существующим вердикт-папкам);
        остальные — по dataset.json в data/datasets/<id>."""
        ds_id = str(st.get("active_dataset") or "default").strip() or "default"
        root = DATASETS_DIR / ds_id
        if (root / "dataset.json").exists():
            return mb.DatasetStore(root)
        return mb.DatasetStore.link(root, LABELED_DIR, name=ds_id)

    # --- настройки -----------------------------------------------------

    def _raw_settings(self):
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_settings(self):
        MARKERS_DIR.mkdir(parents=True, exist_ok=True)
        data = self._raw_settings()  # не терять чужие ключи (clipboard/tips и т.п.)
        data.update({
            "categories": self.cats,
            "click_word": self.opt_click_word.get(),
            "topmost": self.opt_topmost.get(),
            "hints": self.opt_hints.get(),
            "clip": self.opt_clip.get(),
            "alpha": self.opt_alpha.get(),
            "theme": self.var_theme.get(),
            "font_family": self.var_font_family.get(),
            "font_size": int(self.var_font_size.get()),
            "warmth": int(self.var_warmth.get()),
            "reviewer": self.var_reviewer.get(),
            "brand_line": self.var_brand_line.get(),
            # статичная часть бренд-подписи: не читается из настроек
            "crafted_by": DEFAULT_CRAFTED_BY,
            "reviewer_info": self.var_reviewer_info.get(),
            "reviewer_info_pos": self.var_reviewer_info_pos.get(),
            "report_view": self.var_report_view.get(),
            "social_emoji": bool(self.var_social_emoji.get()),
            "social_emoji_style": self.var_social_emoji_style.get(),
            "dataset_dir": self.var_dataset_dir.get(),
            "tray": bool(self.var_tray.get()),
            "auto_add_fragments": bool(self.var_auto_add_fragments.get()),
            "autoanalysis_mode": self.var_auto_mode.get(),
            "check_changes_on_start": bool(self.var_check_changes_on_start.get()),
            "auto_reindex_after_sync": bool(self.var_auto_reindex.get()),
            "marker_base_enabled": bool(self.var_base_enabled.get()),
            "sync_notice_seen": self._sync_notice_seen,
            "show_tooltips": bool(self.var_show_tooltips.get()),
            "custom_verdicts": self.custom_verdicts,
            "last_title": self.last_title,
            "last_author": self.last_author,
            "last_comment": self.last_comment,
            "reviewer_comments": self.reviewer_comments,
            # активные датасет и база маркеров (ID, не абсолютные пути)
            "active_dataset": (self.mb_dataset.meta.get("id")
                               if self.mb_dataset else "default"),
            "active_marker_base": (self.mb_base.meta.get("id")
                                   if self.mb_base else "default"),
        })
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    # --- шрифты / акцент --------------------------------------------------

    def _text_font(self):
        try:
            fam = self.var_font_family.get() or "Consolas"
            size = int(self.var_font_size.get())
        except Exception:
            fam, size = "Consolas", 12
        return (fam, max(8, min(28, size)))

    def _list_font(self):
        fam, size = self._text_font()
        return (fam, max(8, size - 1))

    def _panel_font(self):
        """Шрифт правой панели отчёта: на 1–2 пункта меньше основного."""
        fam, size = self._text_font()
        return (fam, max(8, size - 2))

    def _brand(self):
        """Текущая бренд-подпись. Статичная часть «crafted by ПараТел»
        присутствует всегда; пустой brand_line её не убирает."""
        try:
            return brand_signature(self.var_brand_line.get(), DEFAULT_CRAFTED_BY)
        except Exception:
            return DEFAULT_CRAFTED_BY

    def _reviewer_info(self):
        """Информация о рецензенте (настройка, может быть пустой)."""
        try:
            return str(self.var_reviewer_info.get() or "")
        except Exception:
            return ""

    def _reviewer_info_pos(self):
        try:
            v = str(self.var_reviewer_info_pos.get() or "").strip().lower()
        except Exception:
            v = REVIEWER_INFO_BOTTOM
        return v if v in REVIEWER_INFO_POSITIONS else REVIEWER_INFO_BOTTOM

    def _report_view(self):
        try:
            v = str(self.var_report_view.get() or "").strip().lower()
        except Exception:
            v = REVIEW_VIEW_EXTENDED
        return v if v in REVIEW_VIEWS else REVIEW_VIEW_EXTENDED

    def _social_emoji_opts(self):
        """(стиль, использовать ли смайлики) из настроек."""
        try:
            style = str(self.var_social_emoji_style.get() or "").strip().lower()
        except Exception:
            style = EMOJI_STYLE_STANDARD
        if style not in EMOJI_STYLES:
            style = EMOJI_STYLE_STANDARD
        try:
            use = bool(self.var_social_emoji.get())
        except Exception:
            use = True
        return style, use

    def _pdf_available(self):
        """(доступен ли PDF-экспорт, причина/путь к шрифту)."""
        if _pdf is None:
            return False, ("PDF недоступен: модуль pdf_export не загружен. "
                           "Используйте «Сохранить HTML» и печать в PDF (Ctrl+P).")
        try:
            return _pdf.pdf_backend_info()
        except Exception as exc:  # noqa: BLE001
            return False, "PDF недоступен: %s" % exc

    def _build_pdf_bytes(self, content, title=""):
        """PDF (bytes) из текста отчёта: A4, поля, перенос строк, кириллица."""
        if _pdf is None:
            raise RuntimeError("модуль pdf_export недоступен")
        return _pdf.build_pdf(content, title=title)

    def _apply_fonts(self):
        f, lf = self._text_font(), self._list_font()
        pf = self._panel_font()
        for w, font in ((getattr(self, "text", None), f),
                        (getattr(self, "report", None), lf),
                        (getattr(self, "base_text", None), f),
                        (getattr(self, "base_list", None), lf),
                        (getattr(self, "review_view", None), pf),
                        (getattr(self, "text_marks_view", None), pf)):
            if w is not None:
                try:
                    w.configure(font=font)
                except Exception:
                    pass
        self._style_review_tags()

    def _accent(self, widget):
        """Регистрирует виджет как акцентный (перекрашивается «теплотой»)."""
        self._accent_widgets.append(widget)
        try:
            widget.configure(bg=accent_color(self.var_warmth.get()))
        except Exception:
            pass
        return widget

    def _apply_accent(self):
        accent = accent_color(self.var_warmth.get())
        for w in list(self._accent_widgets):
            try:
                w.configure(bg=accent)
            except Exception:
                pass
        try:
            self.palette = apply_theme(self.root, self.var_theme.get(), self.var_warmth.get())
        except Exception:
            pass
        self._apply_widget_theme()
        return accent

    def _style_review_tags(self):
        """Теги оформления правой панели «Рецензия» (тема + шрифт из настроек)."""
        rv = getattr(self, "review_view", None)
        if rv is None:
            return
        pal = getattr(self, "palette", None) or theme_palette("light")
        fam, size = self._panel_font()
        muted = mix_hex(pal["fg"], pal["bg"], 0.45)
        try:
            rv.configure(bg=pal["field"], fg=pal["fg"], insertbackground=pal["fg"],
                         selectbackground=pal["sel_bg"], selectforeground=pal["sel_fg"],
                         font=(fam, size))
            rv.tag_configure("rv_title", font=(fam, size + 2, "bold"),
                             spacing3=1)
            rv.tag_configure("rv_meta", foreground=muted)
            rv.tag_configure("rv_head", foreground=muted,
                             font=(fam, max(8, size - 1), "bold"),
                             spacing1=5, spacing3=0)
            rv.tag_configure("rv_sep", foreground=muted)
            rv.tag_configure("rv_catname", font=(fam, size, "bold"),
                             spacing1=3, spacing3=0)
            rv.tag_configure("rv_quote", font=(fam, size, "italic"),
                             lmargin1=12, lmargin2=12, spacing3=1)
            rv.tag_configure("rv_desc", foreground=muted, spacing3=1)
            rv.tag_configure("rv_verdict", font=(fam, size, "bold"))
            rv.tag_configure("rv_comment", font=(fam, size, "italic"),
                             lmargin1=8, lmargin2=8, spacing3=1)
            rv.tag_configure("rv_brand", foreground=muted,
                             font=(fam, max(8, size - 2)), spacing1=6)
            rv.tag_configure("rv_found", background=pal.get("active") or "#DDE6F0")
            for v, col in TEXT_VERDICT_COLORS.items():
                rv.tag_configure("rv_v_%s" % v.replace(" ", "_"), foreground=col)
            for k, c in enumerate(self.cats):
                rv.tag_configure("rv_cat_%d" % k,
                                 foreground=c.get("color") or pal["fg"])
                # подсветка размеченного фрагмента внутри цитаты (тег на фрагменте)
                rv.tag_configure("rv_hl_%d" % k,
                                 background=c.get("color") or "#888888",
                                 foreground="#111111")
            tm = getattr(self, "text_marks_view", None)
            if tm is not None:
                tm.configure(bg=pal["field"], fg=pal["fg"],
                             insertbackground=pal["fg"],
                             selectbackground=pal["sel_bg"],
                             selectforeground=pal["sel_fg"],
                             font=(fam, size))
                for k, c in enumerate(self.cats):
                    tm.tag_configure("tm_cat_%d" % k,
                                     background=c.get("color") or "#888888",
                                     foreground="#111111")
        except Exception:
            pass

    def _review_verdict(self):
        """Вердикт для предпросмотра рецензии: свой → текущий → «на разбор»."""
        if self.current_path is not None:
            try:
                custom = load_custom_verdicts().get(self.current_path.name)
            except Exception:
                custom = None
            if custom:
                return custom
        return self.current_verdict or "на разбор"

    def _switch_review_panel(self):
        """Переключатель панели: «Рецензия» ↔ «Текст с пометками».
        Оба поля — wrap="word", только вертикальная прокрутка."""
        rv = getattr(self, "review_view", None)
        tm = getattr(self, "text_marks_view", None)
        if rv is None or tm is None:
            return
        mode = self.review_panel_mode.get()
        try:
            if mode == "marks":
                rv.pack_forget()
                tm.pack(side="left", fill="both", expand=True)
                self._panel_ysb.configure(command=tm.yview)
            else:
                tm.pack_forget()
                rv.pack(side="left", fill="both", expand=True)
                self._panel_ysb.configure(command=rv.yview)
        except Exception:
            pass
        self._refresh_review_view()

    def _on_panel_resize(self, event=None):
        """Пересчёт отступов цитат панели при сжатии/растяжении окна:
        узкая панель — меньше левый отступ (длинные строки переносятся
        по словам, wrap="word")."""
        rv = getattr(self, "review_view", None)
        if rv is None:
            return
        try:
            w = rv.winfo_width()
        except Exception:
            return
        lm = 8 if w < 320 else 12
        try:
            rv.tag_configure("rv_quote", lmargin1=lm, lmargin2=lm)
        except Exception:
            pass

    def _copy_panel_view(self):
        """Кнопка «Копировать» над панелью: кладёт в буфер текущий
        показанный вид — рецензию или текст с пометками в текстовом виде
        >>фрагмент<< (Категория)."""
        if self.review_panel_mode.get() == "marks":
            content = text_with_marks(self.text.get("1.0", "end-1c"),
                                      self.words, self.spans, self.marks, self.cats)
        else:
            rv = getattr(self, "review_view", None)
            content = rv.get("1.0", "end-1c") if rv is not None else ""
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
        except Exception:
            pass
        self._flash_status("Панель скопирована в буфер (%d симв.)" % len(content))
        return content

    def _refresh_text_marks_view(self):
        """«Текст с пометками»: полный текст произведения + подсветка
        размеченных фрагментов цветами категорий (теги tm_cat_<N>)."""
        tm = getattr(self, "text_marks_view", None)
        if tm is None:
            return
        try:
            tm.configure(state="normal")
            tm.delete("1.0", "end")
        except Exception:
            return
        text = self.text.get("1.0", "end-1c")
        try:
            if text:
                tm.insert("1.0", text)
                for k, c in enumerate(self.cats):
                    tm.tag_configure("tm_cat_%d" % k,
                                     background=c.get("color") or "#888888",
                                     foreground="#111111")
                    tm.tag_configure("tm_catu_%d" % k, underline=True,
                                     foreground=c.get("color") or "#888888")
                    tm.tag_configure("tm_catv_%d" % k, overstrike=True,
                                     foreground=c.get("color") or "#888888")
                # тот же стиль, что и в редакторе (_render_marks): сегменты
                # mark_segments, заливка включает пробелы внутри диапазона
                for seg in mark_segments(text, self.words, self.spans,
                                         self.marks, self.cats):
                    s_idx = "1.0 + %dc" % seg["start"]
                    e_idx = "1.0 + %dc" % seg["end"]
                    cats = seg["cats"]
                    tm.tag_add("tm_cat_%d" % cats[0], s_idx, e_idx)
                    for j, ci in enumerate(cats[1:], start=1):
                        t = "tm_catu_%d" % ci if j == 1 else "tm_catv_%d" % ci
                        tm.tag_add(t, s_idx, e_idx)
            tm.configure(state="disabled")
        except Exception:
            pass

    def _marks_panel_click(self, event):
        """Клик по пометке в «Тексте с пометками» — прыжок к записи этой
        категории в «Рецензии» (переключает панель и прокручивает к строке)."""
        tm = getattr(self, "text_marks_view", None)
        if tm is None:
            return
        try:
            idx = int(tm.count("1.0", "@%d,%d" % (event.x, event.y))[0])
        except Exception:
            return
        w = bisect_right([s for s, e in self.spans], idx) - 1
        if not (0 <= w < len(self.spans)):
            return
        s, e = self.spans[w]
        if not (s <= idx < e) or w not in self.marks:
            return
        cs = mark_cats(self.marks, w)
        if not cs:
            return
        ci = cs[0]
        if not (0 <= ci < len(self.cats)):
            return
        name = self.cats[ci]["name"]
        self.review_panel_mode.set("review")
        self._switch_review_panel()
        rv = self.review_view
        try:
            total = int(rv.index("end-1c").split(".")[0])
            for ln in range(1, total + 1):
                if rv.get("%d.0" % ln, "%d.0 lineend" % ln).startswith(name + " — "):
                    rv.see("%d.0" % ln)
                    rv.tag_remove("rv_found", "1.0", "end")
                    rv.tag_add("rv_found", "%d.0" % ln, "%d.0 lineend" % ln)
                    break
        except Exception:
            pass

    def _refresh_review_view(self):
        """Правая панель: форматированная рецензия строго по текущей разметке.
        wrap="word" (перенос по словам), только вертикальная прокрутка;
        каждая запись (заголовок, категория, цитата, строка чисел) — отдельный
        абзац, между записями — отступ (spacing тегов). Полный «Текст с
        пометками» в панели — отдельным режимом (attach_text=False).
        В цитатах размеченный фрагмент подсвечен цветом категории (rv_hl_<N>).
        Комментарий рецензента показывается, только если заполнен.
        Бренд-подпись — самой последней строкой (если brand_line не пуст)."""
        rv = getattr(self, "review_view", None)
        if rv is None:
            return
        try:
            rv.configure(state="normal")
            rv.delete("1.0", "end")
        except Exception:
            return
        text = self.text.get("1.0", "end-1c")
        if not text.strip():
            try:
                rv.configure(state="disabled")
            except Exception:
                pass
            self._refresh_text_marks_view()
            return
        verdict = self._review_verdict()
        title = self.current_path.stem if self.current_path else "без названия"
        author = self.last_author or ""
        reviewer = self.var_reviewer.get()
        facts = review_facts(text, self.words, self.marks, self.pairs, self.cats,
                             meta=getattr(self, "mark_meta", None),
                             rhyme=self._rhyme_current())
        sections = build_review_sections(facts, verdict, title, author, reviewer,
                                         comment=self.last_comment, attach_text=False,
                                         reviewer_info=self._reviewer_info(),
                                         reviewer_info_pos=self._reviewer_info_pos(),
                                         view=self._report_view())
        cat_tag = {c.get("name"): "rv_cat_%d" % k for k, c in enumerate(self.cats)}
        cat_hl = {c.get("name"): "rv_hl_%d" % k for k, c in enumerate(self.cats)}
        try:
            rv.insert("end", "Рецензия: «%s»" % title, "rv_title")
            rv.insert("end", "\n")
            meta = []
            if author:
                meta.append("Автор: %s" % author)
            if reviewer:
                meta.append("Рецензент: %s" % reviewer)
            if meta:
                rv.insert("end", " · ".join(meta), "rv_meta")
                rv.insert("end", "\n")
            vtag = "rv_v_%s" % (verdict or "").replace(" ", "_")
            rv.insert("end", "Вердикт: %s" % (verdict or "не задан"),
                      ("rv_verdict", vtag))
            rv.insert("end", "\n")
            for sec in sections:
                rv.insert("end", "\n")
                rv.insert("end", sec["heading"].upper(), "rv_head")
                rv.insert("end", "\n")
                for b in sec.get("blocks", []):
                    kind = b.get("kind")
                    if kind == "cat":
                        t = cat_tag.get(b["name"])
                        rv.insert("end", "%s — %d фрагм." % (b["name"], b["count"]),
                                  ("rv_catname", t) if t else ("rv_catname",))
                        rv.insert("end", "\n")
                        hl = cat_hl.get(b["name"])
                        for it in _iter_quote_items(b):
                            q = it.get("text", "")
                            line_start = rv.index("end-1c")
                            rv.insert("end", "«%s»" % q, "rv_quote")
                            a, z = it.get("start", -1), it.get("end", -1)
                            if hl and 0 <= a < z <= len(q):
                                rv.tag_add(hl, "%s + %dc" % (line_start, 1 + a),
                                           "%s + %dc" % (line_start, 1 + z))
                            # мультикатегорийный фрагмент: все категории рядом
                            qcats = [x for x in (it.get("categories") or []) if x]
                            if len(qcats) > 1:
                                rv.insert("end", " — %s" % ", ".join(qcats), "rv_meta")
                            rv.insert("end", "\n")
                    elif kind == "quote":
                        rv.insert("end", "«%s»" % b["text"], "rv_quote")
                        rv.insert("end", "\n")
                    elif kind == "desc":
                        rv.insert("end", b["text"], "rv_desc")
                        rv.insert("end", "\n")
                    elif kind == "verdict":
                        vt = "rv_v_%s" % (b.get("verdict") or "").replace(" ", "_")
                        rv.insert("end", b["text"], ("rv_verdict", vt))
                        rv.insert("end", "\n")
                    elif kind == "comment":
                        rv.insert("end", b["text"], "rv_comment")
                        rv.insert("end", "\n")
                        if b.get("signature"):
                            rv.insert("end", "— %s" % b["signature"], "rv_meta")
                            rv.insert("end", "\n")
                    else:
                        rv.insert("end", b.get("text", ""))
                        rv.insert("end", "\n")
            brand = self._brand()
            if brand:
                rv.insert("end", "\n")
                rv.insert("end", brand, "rv_brand")
                rv.insert("end", "\n")
            rv.configure(state="disabled")
        except Exception:
            pass
        self._refresh_text_marks_view()

    def _apply_widget_theme(self):
        """Явные bg/fg для текстовых полей и списков (tk_setPalette их не всегда
        перекрашивает). Категории и вердикт-кнопки не трогаем — у них свои цвета."""
        pal = getattr(self, "palette", None) or theme_palette("light")
        try:
            self.hint_bar.configure(bg=pal["bg"], fg=pal["fg"])
        except Exception:
            pass
        for w in (getattr(self, "text", None), getattr(self, "base_text", None),
                  getattr(self, "base_report_view", None),
                  getattr(self, "text_marks_view", None)):
            if w is not None:
                try:
                    w.configure(bg=pal["field"], fg=pal["fg"],
                                insertbackground=pal["fg"],
                                selectbackground=pal["sel_bg"],
                                selectforeground=pal["sel_fg"])
                except Exception:
                    pass
        for w in (getattr(self, "report", None), getattr(self, "base_list", None),
                  getattr(self, "base_reports_list", None), getattr(self, "lib_list", None),
                  getattr(self, "phrase_list", None)):
            if w is not None:
                try:
                    w.configure(bg=pal["field"], fg=pal["fg"],
                                selectbackground=pal["sel_bg"],
                                selectforeground=pal["sel_fg"])
                except Exception:
                    pass
        rv = getattr(self, "review_view", None)
        if rv is not None:
            try:
                rv.configure(bg=pal["field"], fg=pal["fg"],
                             insertbackground=pal["fg"],
                             selectbackground=pal["sel_bg"],
                             selectforeground=pal["sel_fg"])
            except Exception:
                pass
        self._style_review_tags()

    # --- постройка интерфейса -----------------------------------------

    def _build(self):
        # Строка-подсказка создаётся ПЕРВОЙ: _build_tab_mark сразу вызывает
        # _toggle_hints, а pack(side="bottom") до раскручивающегося блокнота
        # гарантирует, что статус-строка останется внизу и не схлопнется.
        self.hint_bar = tk.Label(self.root, anchor="w", bg="#F2F2F2", text=(
            "Ctrl+V вставить текст · 1–9 категория · клик — метка · Ctrl+клик — снять · правый клик — пара · "
            "Esc — снять пару · Ctrl+Z откат · Ctrl+S сохранить · Ctrl+1–4 — вердикт · Ctrl+Alt+1–4 — буфер в базу · "
            "2x клик по отчёту — удалить метку"))
        self.hint_bar.pack(side="bottom", fill="x")
        # Нижняя информационная панель «Очередь работы» (задача 13.3)
        try:
            self._build_work_queue_panel()
        except Exception:
            pass

        top = tk.Frame(self.root)
        top.pack(side="top", fill="x", padx=4, pady=3)
        self.top_bar = top

        b_open = tk.Button(top, text="Открыть файл…", command=self._open_file)
        b_open.pack(side="left", padx=2)
        add_tooltip(b_open, "Открыть .txt с текстом для разбора.")
        b_paste = tk.Button(top, text="Вставить текст…", command=self._paste_text)
        b_paste.pack(side="left", padx=2)
        add_tooltip(b_paste, "Вставить текст из буфера обмена в поле редактора.")
        cb_cw = tk.Checkbutton(top, text="клик = слово", variable=self.opt_click_word,
                               command=self._save_settings)
        cb_cw.pack(side="left", padx=2)
        add_tooltip(cb_cw, "Клик по слову ставит метку активной категорией.")
        cb_top = tk.Checkbutton(top, text="поверх всех окон", variable=self.opt_topmost,
                                command=self._toggle_topmost)
        cb_top.pack(side="left", padx=2)
        add_tooltip(cb_top, "Держать окно станка поверх остальных программ.")
        cb_hints = tk.Checkbutton(top, text="подсказки", variable=self.opt_hints,
                                  command=self._toggle_hints)
        cb_hints.pack(side="left", padx=2)
        add_tooltip(cb_hints, "Показывать строку подсказок внизу окна.")
        cb_clip = tk.Checkbutton(top, text="буфер", variable=self.opt_clip,
                                 command=self._save_settings)
        cb_clip.pack(side="left", padx=2)
        add_tooltip(cb_clip, "Следить за буфером обмена: новый текст открывает "
                             "окно сортировки.")
        b_manual_clip = self._accent(tk.Button(top, text="↯ буфер", width=8,
                                               command=self._manual_clip))
        b_manual_clip.pack(side="left", padx=2)
        add_tooltip(b_manual_clip, "Открыть окно сортировки для текста, "
                                   "который сейчас в буфере.")

        tk.Label(top, text="прозрачность").pack(side="left", padx=(8, 2))
        self.alpha_scale = tk.Scale(top, from_=30, to=100, orient="horizontal",
                                    showvalue=False, length=90,
                                    command=self._on_alpha)
        self.alpha_scale.set(int(self.opt_alpha.get() * 100))
        self.alpha_scale.pack(side="left")

        # Справа — только справка и настройки: вердикты уехали вниз,
        # «База» — в левую панель, поэтому наложения исключены.
        b_help = tk.Button(top, text="Справка (F1)", command=self._help)
        b_help.pack(side="right", padx=2)
        add_tooltip(b_help, "Горячие клавиши, куда сохраняются файлы и что нового.")
        b_faq = tk.Button(top, text="FAQ", command=lambda: self._open_docs("FAQ.md"))
        b_faq.pack(side="right", padx=2)
        add_tooltip(b_faq, "Открыть FAQ (docs\\FAQ.md) в окне программы.")
        b_settings = self._accent(tk.Button(top, text="Настройки", command=self._open_settings))
        b_settings.pack(side="right", padx=2)
        add_tooltip(b_settings, "Тема, шрифт, подсказки, папка датасетов и "
                                "автодобавление фрагментов.")

        self.nb = ttk.Notebook(self.root)
        self.nb.pack(side="top", fill="both", expand=True, padx=4, pady=2)
        add_tooltip(self.nb, "Вкладки станка: «Разметка» — работа с текстом, "
                             "«Вставить фразу» и «Библиотека» — фразы.")

        self._build_tab_mark()
        self._build_tab_phrase()
        self._build_tab_lib()

    def _build_tab_mark(self):
        frame = tk.Frame(self.nb)
        self.nb.add(frame, text="Разметка")

        left = tk.Frame(frame)
        left.pack(side="left", fill="y", padx=4, pady=4)
        tk.Label(left, text="Категории (правый клик — меню)").pack(anchor="w")
        self.cat_frame = tk.Frame(left)
        self.cat_frame.pack(fill="x")
        self.cat_btns = []
        # Показ активного режима «категория → выделение» (задача 13.2):
        # «Активная категория: Клише» / «Активная категория: нет».
        self.active_cat_label = tk.Label(left, text="Активная категория: нет",
                                         anchor="w")
        self.active_cat_label.pack(fill="x", pady=(2, 0))
        add_tooltip(self.active_cat_label,
                    "Категория, которая применяется к следующему выделению "
                    "мышью. Нажмите категорию без выделения, чтобы включить "
                    "режим; нажмите её ещё раз — чтобы выключить.")

        self.left_btns = tk.Frame(left)
        self.left_btns.pack(side="bottom", fill="x", pady=4)
        for text, cmd, tip in (
            ("+ Новая категория", self._new_category,
             "Добавить свою категорию разметки."),
            ("⇄ Связать пару", self._link_pair_btn,
             "Связать два отмеченных слова в пару (например, рифму)."),
            ("Целая строка", self._mark_line,
             "Отметить всю строку активной категорией."),
            ("Целая строфа", self._mark_stanza,
             "Отметить всю строфу (абзац) активной категорией."),
            ("Снять последнее (Ctrl+Z)", self._undo,
             "Откатить последнюю метку или пару."),
            ("Разорвать последнюю пару", self._unlink_last_pair,
             "Удалить последнюю созданную пару."),
            ("Сохранить разметку (Ctrl+S)", self._save_marks,
             "Сохранить метки в файл разметки и фразы в библиотеку."),
            ("Экспорт отчёта", self._export_report,
             "Сформировать рецензию, текст для соцсетей или HTML."),
            ("След. из очереди", self._next_queue,
             "Взять следующий текст из очереди data\\texts."),
        ):
            b = tk.Button(self.left_btns, text=text, anchor="w", command=cmd)
            b.pack(fill="x", pady=1)
            add_tooltip(b, tip)
            if text in ("+ Новая категория", "Сохранить разметку (Ctrl+S)", "Экспорт отчёта"):
                self._accent(b)

        # «База» — в левой панели, по центру по вертикали, крупная кнопка.
        # expand=True центрирует её в свободном пространстве между
        # категориями (сверху) и кнопками действий (снизу).
        self.base_btn = tk.Button(left, text="База", bg="#FFFFFF",
                                  font=("TkDefaultFont", 13, "bold"), height=2,
                                  command=self._open_base)
        self.base_btn.pack(side="top", expand=True, fill="x", padx=2, pady=6)
        add_tooltip(self.base_btn,
                    "База маркеров и статистика их использования в "
                    "подключённых датасетах.")

        mid = tk.Frame(frame)
        mid.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self.queue_label = tk.Label(mid, text="")
        self.queue_label.pack(anchor="w")
        # Автоанализ: кнопка + выбор режима повторного запуска. Кнопка
        # доступна всегда; при пустом тексте она просто сообщает, что
        # сначала нужно вставить или открыть текст (ТЗ раздел 1).
        auto_row = tk.Frame(mid)
        auto_row.pack(side="top", fill="x", pady=(2, 2))
        self.auto_btn = self._accent(tk.Button(
            auto_row, text="Автоанализ", font=("TkDefaultFont", 10, "bold"),
            command=self._run_autoanalysis))
        self.auto_btn.pack(side="left")
        add_tooltip(self.auto_btn,
                    "Найти в текущем тексте слова и фразы из активной базы "
                    "маркеров и подсветить их по соответствующим категориям.")
        tk.Label(auto_row, text="режим:").pack(side="left", padx=(8, 2))
        self.auto_mode_combo = ttk.Combobox(
            auto_row, textvariable=self.var_auto_mode, width=36,
            state="readonly", values=list(AUTO_MODES))
        self.auto_mode_combo.pack(side="left")
        self.auto_mode_combo.bind("<<ComboboxSelected>>",
                                  lambda e: self._save_settings())
        add_tooltip(self.auto_mode_combo,
                    "Что делать при повторном автоанализе: добавить только "
                    "новые совпадения (безопасно), пересчитать только "
                    "автоматические метки или пересчитать всю разметку.")
        # Навигация по пакету текстов (задача 13.3): «◀ Предыдущий текст» /
        # «Следующий текст ▶» + строка состояния «Текст 1 из 5».
        nav_row = tk.Frame(mid)
        nav_row.pack(side="top", fill="x", pady=(0, 2))
        self.nav_prev_btn = tk.Button(nav_row, text="◀ Предыдущий текст",
                                      command=self._batch_prev, state="disabled")
        self.nav_prev_btn.pack(side="left")
        add_tooltip(self.nav_prev_btn,
                    "Открыть предыдущий текст из пакета (выбранного списка "
                    "произведений). На первом тексте кнопка недоступна.")
        self.nav_next_btn = tk.Button(nav_row, text="Следующий текст ▶",
                                      command=self._batch_next, state="disabled")
        self.nav_next_btn.pack(side="left", padx=(4, 0))
        add_tooltip(self.nav_next_btn,
                    "Открыть следующий текст из пакета (выбранного списка "
                    "произведений). На последнем тексте кнопка недоступна.")
        self.nav_status_label = tk.Label(nav_row, text="Текст 0 из 0", anchor="w")
        self.nav_status_label.pack(side="left", padx=(10, 0))
        add_tooltip(self.nav_status_label,
                    "Положение в пакете, количество произведений на разбор и "
                    "сколько разобрано в этой сессии.")
        self.batch_btn = tk.Button(nav_row, text="Пакетный разбор…",
                                   command=self._open_batch_window)
        self.batch_btn.pack(side="right")
        add_tooltip(self.batch_btn,
                    "Выбрать папку, датасет, источник или несколько файлов и "
                    "открыть их в редакторе для последовательного разбора.")

        # Задача 14: «Просмотр разметки» — фильтр ТОЛЬКО отображения (marks
        # не меняются) + режим визуализации (все окраски / только выбранные /
        # приглушить остальные / только контуры / без подсветки).
        view_row = tk.Frame(mid)
        view_row.pack(side="top", fill="x", pady=(0, 2))
        tk.Label(view_row, text="Просмотр разметки:").pack(side="left")
        self.var_view_filter = tk.StringVar(value=mb.VIEW_FILTER_LABELS[mb.VIEW_FILTER_ALL])
        self.view_filter_combo = ttk.Combobox(
            view_row, textvariable=self.var_view_filter, width=30,
            state="readonly",
            values=[mb.VIEW_FILTER_LABELS[k] for k in mb.VIEW_FILTERS])
        self.view_filter_combo.pack(side="left", padx=(4, 4))
        self.view_filter_combo.bind("<<ComboboxSelected>>",
                                    lambda e: self._apply_view_filter())
        add_tooltip(self.view_filter_combo,
                    "Фильтр отображения разметки: все маркеры, только "
                    "положительные/негативные/нейтральные, выбранная "
                    "категория, мультикатегорийные фрагменты, авто- или "
                    "ручная разметка. Разметка текста не изменяется.")
        self.var_view_cat = tk.StringVar(value="")
        self.view_cat_combo = ttk.Combobox(
            view_row, textvariable=self.var_view_cat, width=22,
            state="readonly", values=[])
        self.view_cat_combo.pack(side="left", padx=(0, 4))
        self.view_cat_combo.bind("<<ComboboxSelected>>",
                                 lambda e: self._apply_view_filter())
        add_tooltip(self.view_cat_combo,
                    "Категория для фильтра «Только выбранная категория». "
                    "Фильтр работает по стабильному ID категории — "
                    "переименование категории его не ломает.")
        self.var_view_mode = tk.StringVar(value=mb.VIEW_MODE_LABELS[mb.VIEW_MODE_ALL])
        self.view_mode_combo = ttk.Combobox(
            view_row, textvariable=self.var_view_mode, width=20,
            state="readonly",
            values=[mb.VIEW_MODE_LABELS[k] for k in mb.VIEW_MODES])
        self.view_mode_combo.pack(side="left", padx=(0, 4))
        self.view_mode_combo.bind("<<ComboboxSelected>>",
                                  lambda e: self._apply_view_filter())
        add_tooltip(self.view_mode_combo,
                    "Режим визуализации: все окраски / только выбранные / "
                    "приглушить остальные / только контуры / без подсветки. "
                    "Метки при этом не удаляются.")
        self.view_reset_btn = tk.Button(view_row, text="Сбросить фильтры",
                                        command=self._reset_view_filter)
        self.view_reset_btn.pack(side="left")
        add_tooltip(self.view_reset_btn,
                    "Вернуть режим «Все маркеры» и «Все окраски».")
        self.view_matches_btn = tk.Button(view_row,
                                          text="Показать список совпадений",
                                          command=self._show_view_matches)
        self.view_matches_btn.pack(side="left", padx=(4, 0))
        add_tooltip(self.view_matches_btn,
                    "Открыть список фрагментов, подходящих под текущий "
                    "фильтр. Клик по строке прокручивает текст к фрагменту.")
        self.view_legend = tk.Label(mid, text="", anchor="w", justify="left")
        self.view_legend.pack(side="top", fill="x")
        add_tooltip(self.view_legend,
                    "Текущий просмотр и легенда полярностей: 🟢 положительные, "
                    "🔴 негативные, 🔵 нейтральные, 🟣 мультикатегорийный "
                    "фрагмент.")

        # Баннер очереди «На разбор» (задача 13.3): кликабельный, с иконкой,
        # текстом и полужирным начертанием (цвет — не единственный носитель).
        self.review_banner = tk.Button(
            mid, text="", anchor="w", bg="#FDECEA", fg="#B71C1C",
            font=("TkDefaultFont", 10, "bold"), relief="ridge", bd=2,
            command=self._open_review_queue)
        add_tooltip(self.review_banner,
                    "Открыть очередь произведений, которые ещё нужно разобрать.")
        self.review_banner.pack_forget()

        self.text = tk.Text(mid, wrap="word", font=self._text_font(), undo=False)
        self.text.pack(fill="both", expand=True)
        self.text.bind("<Button-1>", self._on_click)
        # ButtonRelease-1 — завершение выделения мышью (сценарий B задачи 13.2)
        self.text.bind("<ButtonRelease-1>", self._on_text_release)
        self.text.bind("<Control-Button-1>", self._on_ctrl_click)
        self.text.bind("<Button-3>", self._on_right_click)
        self.text.bind("<Escape>", self._on_escape)
        add_tooltip(self.text, "Вставьте сюда текст для разбора.")
        # Placeholder рисуется поверх пустого поля (содержимое Text не меняется)
        self._text_placeholder_update = set_placeholder_overlay(
            self.text, "Вставьте сюда текст для разбора")

        # Вердикты и счётчики — горизонтальный ряд сразу под полем текста.
        self.verdict_row = tk.Frame(mid)
        self.verdict_row.pack(side="top", fill="x", pady=(4, 2))
        self.verdict_btns = {}
        self.verdict_counts = {}
        for v in VERDICTS:
            cell = tk.Frame(self.verdict_row)
            cell.pack(side="left", expand=True, fill="x", padx=3)
            b = tk.Button(cell, text=v, bg=VERDICT_COLORS[v],
                          command=lambda vv=v: self._set_verdict(vv))
            b.pack(side="left", fill="x", expand=True)
            add_tooltip(b, "Вердикт текущего текста: %s (Ctrl+%d)."
                        % (v, VERDICTS.index(v) + 1))
            lbl = tk.Label(cell, text="0 %s" % v, anchor="w")
            lbl.pack(side="left", padx=(4, 0))
            self.verdict_btns[v] = b
            self.verdict_counts[v] = lbl

        right = tk.Frame(frame)
        right.pack(side="right", fill="y", padx=4, pady=4)
        tk.Label(right, text="Отчёт (клик — прыжок, 2x клик — удалить)").pack(anchor="w")
        self.report = tk.Listbox(right, width=42, exportselection=False,
                                 font=self._list_font())
        self.report.pack(fill="both", expand=True)
        self.report.bind("<Button-1>", self._report_jump)
        self.report.bind("<Double-Button-1>", self._report_del)
        tk.Button(right, text="Удалить выбранное", command=self._clear_selected_report).pack(fill="x", pady=2)

        # Панель отчёта: переключатель «Рецензия» / «Текст с пометками».
        # Оба поля — Tk Text с wrap="word": перенос по словам, только
        # вертикальная прокрутка (горизонтальной быть не должно). Каждая
        # запись — отдельный абзац, между записями — отступ (spacing тегов).
        tk.Label(right, text="ПАНЕЛЬ ОТЧЁТА").pack(anchor="w", pady=(6, 0))
        pm_row = tk.Frame(right)
        pm_row.pack(anchor="w", fill="x")
        tk.Radiobutton(pm_row, text="Рецензия", value="review",
                       variable=self.review_panel_mode,
                       command=self._switch_review_panel).pack(side="left")
        tk.Radiobutton(pm_row, text="Текст с пометками", value="marks",
                       variable=self.review_panel_mode,
                       command=self._switch_review_panel).pack(side="left", padx=(4, 0))
        # «Копировать» — над предпросмотром: кладёт в буфер текущий вид
        # панели (рецензию или текст с пометками >>фрагмент<< (Категория)).
        self.panel_copy_btn = tk.Button(right, text="Копировать",
                                        command=self._copy_panel_view)
        self.panel_copy_btn.pack(fill="x", pady=(2, 2))
        # задача 16: режим контекстного анализа рифм (строгий по умолчанию)
        self.rhyme_info_var = tk.StringVar(value="")
        self.rhyme_info_label = tk.Label(right, textvariable=self.rhyme_info_var,
                                         anchor="w", justify="left",
                                         wraplength=260)
        self.rhyme_info_label.pack(fill="x")
        self.var_rhyme_mode = tk.StringVar(
            value=mb.RHYME_MODE_LABELS[mb.RHYME_MODE_STRICT])
        self.rhyme_mode_combo = ttk.Combobox(
            right, textvariable=self.var_rhyme_mode, width=14,
            state="readonly",
            values=[mb.RHYME_MODE_LABELS[k] for k in
                    (mb.RHYME_MODE_STRICT, mb.RHYME_MODE_NORMAL,
                     mb.RHYME_MODE_EXTENDED)])
        self.rhyme_mode_combo.pack(anchor="w")
        self.rhyme_mode_combo.bind("<<ComboboxSelected>>",
                                   lambda e: self._rhyme_mode_selected())
        add_tooltip(self.rhyme_mode_combo,
                    "Режим анализа рифмовочных групп: Строгий (конец строки, "
                    "соседние строки, одна строфа), Обычный (до 2–3 строк), "
                    "Расширенный (дальше и внутри строки — больше ложных "
                    "срабатываний).")
        rv_wrap = tk.Frame(right)
        rv_wrap.pack(fill="both", expand=True)
        rv_ysb = tk.Scrollbar(rv_wrap, orient="vertical")
        rv_ysb.pack(side="right", fill="y")
        self._panel_ysb = rv_ysb
        self._panel_xsb = None
        self.review_view = tk.Text(rv_wrap, width=40, height=16, wrap="word",
                                   font=self._panel_font(), state="disabled",
                                   padx=3, pady=2,
                                   yscrollcommand=rv_ysb.set)
        self.review_view.pack(side="left", fill="both", expand=True)
        self.review_view.bind("<Configure>", self._on_panel_resize)
        # «Текст с пометками»: полный текст с подсветкой размеченных фрагментов
        # цветами категорий (теги как в основном поле). Создан, но скрыт.
        self.text_marks_view = tk.Text(rv_wrap, width=40, height=16, wrap="word",
                                       font=self._panel_font(), state="disabled",
                                       padx=3, pady=2,
                                       yscrollcommand=rv_ysb.set)
        self.text_marks_view.bind("<Button-1>", self._marks_panel_click)
        rv_ysb.configure(command=self.review_view.yview)

        self._refresh_categories()
        self._toggle_hints()

    def _build_tab_phrase(self):
        frame = tk.Frame(self.nb)
        self.nb.add(frame, text="Вставить фразу")
        tk.Label(frame, text="Новая фраза в библиотеку:").pack(anchor="w", padx=6, pady=4)
        self.phrase_entry = tk.Entry(frame)
        self.phrase_entry.pack(fill="x", padx=6)
        self.phrase_entry.bind("<Return>", lambda e: self._add_phrase())
        tk.Button(frame, text="Добавить в библиотеку", command=self._add_phrase).pack(pady=4)
        tk.Label(frame, text="Клик по фразе — вставить в текст на место курсора.").pack(anchor="w", padx=6)
        self.phrase_list = tk.Listbox(frame, height=14)
        self.phrase_list.pack(fill="both", expand=True, padx=6, pady=4)
        self.phrase_list.bind("<Double-Button-1>", lambda e: self._insert_phrase())
        self._refresh_phrase_list()

    def _build_tab_lib(self):
        frame = tk.Frame(self.nb)
        self.nb.add(frame, text="Библиотека")
        tk.Label(frame, text="Библиотека фраз (2x клик — правка, кнопка — удалить)").pack(anchor="w", padx=6, pady=4)
        self.lib_list = tk.Listbox(frame, exportselection=False)
        self.lib_list.pack(fill="both", expand=True, padx=6, pady=4)
        self.lib_list.bind("<Double-Button-1>", self._edit_lib_item)
        tk.Button(frame, text="Удалить выбранное", command=self._del_lib_item).pack(pady=2)
        self._refresh_lib_list()

    # --- категории ------------------------------------------------------

    def _refresh_categories(self):
        for b in self.cat_btns:
            b.destroy()
        self.cat_btns = []
        counts = {}
        for idx, cs in norm_marks(self.marks).items():
            for ci in cs:
                cname = self.cats[ci]["name"] if ci < len(self.cats) else "?"
                counts[cname] = counts.get(cname, 0) + 1
        mode_on = bool(getattr(self, "active_cat_mode", False))
        for i, c in enumerate(self.cats):
            hot = str(i + 1) if i < 9 else ""
            # Задача 14: иконка полярности из МЕТАДАННЫХ категории
            pol_icon = mb.POLARITY_ICONS.get(mb.cat_polarity(c), "")
            label = "%s%s%s [%d]" % (("%s. " % hot) if hot else "",
                                     (pol_icon + " ") if pol_icon else "",
                                     c["name"], counts.get(c["name"], 0))
            active_now = (i == self.active_cat and mode_on)
            if active_now:
                label = "▶ " + label + " — Активна"
            elif i == self.active_cat:
                label = "> " + label
            b = tk.Button(self.cat_frame, text=label, bg=c["color"],
                          anchor="w", command=lambda k=i: self._select_cat(k))
            if active_now:
                # визуальное выделение активной категории: рамка + фон
                b.configure(relief="sunken", bd=3,
                            highlightthickness=2, highlightbackground="#111111")
                add_tooltip(b, "Категория активна. Выделяйте слова и фразы "
                               "мышью.\nНажмите кнопку ещё раз, чтобы "
                               "выключить режим.")
            else:
                add_tooltip(b, "Выделите текст мышью и нажмите категорию — "
                               "диапазон получит метку (выделение → категория).\n"
                               "Или нажмите категорию без выделения — она станет "
                               "активной, и следующее выделение окрасится ею "
                               "(категория → выделение).\nПравый клик — меню "
                               "категории.")
            b.bind("<Button-3>", lambda e, k=i: self._cat_menu(e, k))
            b.pack(fill="x", pady=1)
            self.cat_btns.append(b)
        lbl = getattr(self, "active_cat_label", None)
        if lbl is not None:
            if mode_on and 0 <= self.active_cat < len(self.cats):
                lbl.config(text="Активная категория: %s"
                                % self.cats[self.active_cat]["name"])
            else:
                lbl.config(text="Активная категория: нет")
        # Задача 14: список категорий в фильтре просмотра — по стабильному ID
        try:
            self._refresh_view_cats()
        except Exception:
            pass

    def _select_cat(self, k):
        """Нажатие категории в левой панели (задача 13.2).

        Сценарий A (выделение → категория): если в тексте есть выделение,
        категория применяется к выделенному диапазону сразу; повторное
        нажатие той же категории снимает ТОЛЬКО её (остальные остаются).
        Сценарий B (категория → выделение): выделения нет — категория
        становится активной, и следующее выделение мышью окрашивается ею.
        Повторное нажатие активной категории отключает режим."""
        if not (0 <= k < len(self.cats)):
            return
        sel = self._selected_span()
        if sel is not None:
            self.active_cat = k
            self.active_cat_mode = False
            n = self._apply_cat_to_span(sel, k, toggle=True)
            if n == 0:
                self._flash_status("Выделены только пробелы или знаки — "
                                   "метка не создана")
            self._refresh_categories()
            return
        if self.active_cat == k and self.active_cat_mode:
            self.active_cat_mode = False
            self._flash_status("Категория отключена. Выделения больше не "
                               "окрашиваются автоматически.")
        else:
            self.active_cat = k
            self.active_cat_mode = True
            self._flash_status("Категория активна: %s. Выделяйте слова и "
                               "фразы мышью." % self.cats[k]["name"])
        self._refresh_categories()

    def _apply_cat_to_span(self, sel, ci, toggle=True):
        """Применить категорию ci к словам выделенного диапазона sel
        ({start, end, text}). Пробелы/пунктуация отдельными фрагментами не
        считаются: метка ставится только на слова, пересекающие диапазон.

        toggle=True: если категория уже стоит у ВСЕХ слов диапазона — снять
        ТОЛЬКО её (остальные категории остаются); иначе добавить её к словам,
        у которых её нет. Возвращает число затронутых слов."""
        if not sel or not (0 <= ci < len(self.cats)):
            return 0
        s, e = sel.get("start"), sel.get("end")
        try:
            s, e = int(s), int(e)
        except Exception:
            return 0
        idxs = [i for i, (ws, we) in enumerate(self.spans) if ws < e and we > s]
        if not idxs:
            return 0
        present = [i for i in idxs if ci in mark_cats(self.marks, i)]
        if toggle and len(present) == len(idxs):
            self._push_undo()
            for i in idxs:
                self._record_auto_exclusion([i], ci)
                remove_mark(self.marks, i, ci)
                self._drop_mark_meta(i, ci)
                if i not in self.marks:
                    self.pairs = [pr for pr in self.pairs if i not in pr]
            self._render_marks()
            self._refresh_report()
            return len(idxs)
        new = [i for i in idxs if ci not in mark_cats(self.marks, i)]
        if not new:
            return 0
        self._push_undo()
        for i in new:
            add_mark(self.marks, i, ci)
            self._set_mark_meta(i, ci, SRC_MANUAL)
        self._render_marks()
        self._refresh_report()
        return len(idxs)

    def _on_text_release(self, event=None):
        """ButtonRelease-1 в тексте: сценарий B (категория → выделение).
        Если категория активна — применить её к выделенному диапазону.
        Клик без выделения ничего не меняет: пустых меток не создаём."""
        if not getattr(self, "active_cat_mode", False):
            return
        sel = self._selected_span()
        if sel is None:
            return
        if self._apply_cat_to_span(sel, self.active_cat, toggle=False) == 0:
            self._flash_status("Выделены только пробелы или знаки — "
                               "метка не создана")
        return

    def _cat_menu(self, event, k):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Переименовать", command=lambda: self._rename_category(k))
        menu.add_command(label="Сменить цвет", command=lambda: self._set_cat_color(k))
        # Задача 14: тип маркера (полярность) и вес в формуле оценки
        pol_now = mb.cat_polarity(self.cats[k]) if 0 <= k < len(self.cats) else ""
        pol_menu = tk.Menu(menu, tearoff=0)
        for pol in (mb.POLARITY_POSITIVE, mb.POLARITY_NEGATIVE, mb.POLARITY_NEUTRAL):
            mark = "• " if pol == pol_now else "  "
            pol_menu.add_command(
                label="%s%s %s" % (mark, mb.POLARITY_ICONS.get(pol, ""),
                                   mb.POLARITY_LABELS.get(pol, pol)),
                command=lambda p=pol: self._set_cat_polarity(k, p))
        menu.add_cascade(label="Тип маркера", menu=pol_menu)
        menu.add_command(label="Вес в оценке…",
                         command=lambda: self._set_cat_weight(k))
        enabled = (mb.cat_enabled_for_score(self.cats[k])
                   if 0 <= k < len(self.cats) else True)
        menu.add_command(
            label=("Учитывать в оценке: %s" % ("Да" if enabled else "Нет")),
            command=lambda: self._toggle_cat_score(k))
        menu.add_command(label="Восстановить рекомендуемые веса",
                         command=self._restore_recommended_weights)
        menu.add_separator()
        menu.add_command(label="Удалить категорию", command=lambda: self._remove_category(k))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_cat_polarity(self, k, polarity):
        """Изменить тип маркера (полярность) категории k.

        Полярность хранится в метаданных категории (не выводится из имени).
        Исторические отчёты не меняются: они сохраняют снимок категорий."""
        if not (0 <= k < len(self.cats)):
            return
        pol = mb.normalize_polarity(polarity)
        old = mb.cat_polarity(self.cats[k])
        self.cats[k]["polarity"] = pol
        self.cats[k]["marker_group"] = mb.cat_marker_group(self.cats[k])
        if pol != old:
            # рекомендуемый вес меняем только если пользователь его не задавал
            if self.cats[k].get("weight") is None:
                self.cats[k]["weight"] = mb.DEFAULT_WEIGHT_BY_POLARITY.get(pol, 1.0)
            self.cats[k]["enabled_for_score"] = (pol != mb.POLARITY_NEUTRAL)
        self._save_settings()
        self._refresh_categories()
        try:
            self._render_marks()
            self._refresh_report()
        except Exception:
            pass

    def _set_cat_weight(self, k):
        """Вес категории в формуле оценки (настраивается, не зашит в код)."""
        if not (0 <= k < len(self.cats)):
            return
        cur = mb.cat_weight(self.cats[k])
        val = simpledialog.askstring(
            "Вес категории",
            "Вес «%s» в формуле оценки (например 1.5):" % self.cats[k].get("name"),
            initialvalue=str(cur), parent=self.root)
        if val is None or not str(val).strip():
            return
        try:
            w = float(str(val).strip().replace(",", "."))
        except ValueError:
            messagebox.showerror("Вес", "Нужно число, например 1.5.", parent=self.root)
            return
        pol = mb.cat_polarity(self.cats[k])
        # Предупреждения о «неправильном» знаке веса (без блокировки)
        if pol == mb.POLARITY_POSITIVE and w < 0:
            if not messagebox.askyesno(
                    "Вес", "Для положительной категории указан отрицательный "
                           "вес.\nПродолжить?", parent=self.root):
                return
        if pol == mb.POLARITY_NEGATIVE and w > 0:
            if not messagebox.askyesno(
                    "Вес", "Для негативной категории указан положительный "
                           "вес.\nПродолжить?", parent=self.root):
                return
        self.cats[k]["weight"] = w
        self._save_settings()
        try:
            self._refresh_report()
        except Exception:
            pass

    def _toggle_cat_score(self, k):
        """Включить/выключить участие категории в формуле оценки."""
        if not (0 <= k < len(self.cats)):
            return
        cur = mb.cat_enabled_for_score(self.cats[k])
        self.cats[k]["enabled_for_score"] = not cur
        self._save_settings()
        try:
            self._refresh_report()
        except Exception:
            pass

    def _restore_recommended_weights(self):
        """«Восстановить рекомендуемые веса»: веса по полярности для всех
        категорий. Исторические отчёты не меняются (они хранят снимок)."""
        for c in self.cats:
            pol = mb.cat_polarity(c)
            c["weight"] = mb.DEFAULT_WEIGHT_BY_POLARITY.get(pol, 1.0)
            c["enabled_for_score"] = (pol != mb.POLARITY_NEUTRAL)
        self._save_settings()
        try:
            self._refresh_report()
        except Exception:
            pass

    def _new_category(self):
        name = simpledialog.askstring("Новая категория", "Название:", parent=self.root)
        if not name or not name.strip():
            return
        cat = {"name": name.strip(),
               "color": PALETTE[len(self.cats) % len(PALETTE)],
               # стабильный ID — связь со базой маркеров переживает переименования
               "id": mb.new_id("cat"),
               # Задача 14: тип маркера (полярность) в МЕТАДАННЫХ категории.
               # Новая категория по умолчанию — негативная (как старые);
               # тип меняется в меню категории «Тип маркера».
               "polarity": mb.POLARITY_NEGATIVE,
               "marker_group": mb.MARKER_GROUP_NEGATIVE,
               "weight": mb.DEFAULT_WEIGHT_BY_POLARITY[mb.POLARITY_NEGATIVE],
               "enabled_for_score": True}
        self.cats.append(cat)
        self._mb_mirror_new_category(cat)
        self._save_settings()
        self._refresh_categories()

    def _mb_after_markup_saved(self):
        """После сохранения разметки/отчёта: если включена настройка
        «Добавлять новые фрагменты в активную базу автоматически» —
        добавить размеченные фрагменты в базу маркеров и обновить индекс."""
        try:
            if self.var_auto_add_fragments.get():
                self._mb_save_marked_fragments()
        except Exception:
            pass

    def _mb_save_marked_fragments(self, silent=False):
        """Сохранить размеченные фрагменты текущего текста в активную базу
        маркеров (кнопка «Сохранить фрагменты в базу» во вкладке «БАЗА»).

        Для каждого размеченного фрагмента: точный текст, category_id,
        category_name, normalized, kind (word/phrase). Дубликаты не
        создаются; если фрагмент уже есть в другой категории — добавляется
        связь с ней (мультикатегорийность). После сохранения индекс
        помечается устаревшим (тяжёлая переиндексация не запускается).

        Возвращает {"added": N, "skipped": M, "messages": [...]}."""
        if self.mb_base is None or not self.marks or not self.words:
            return {"added": 0, "skipped": 0, "messages": []}
        text = self.text.get("1.0", "end-1c")
        try:
            groups = marked_groups(text, self.words, self.spans,
                                   self.marks, self.cats)
        except Exception:
            groups = []
        added = skipped = 0
        messages = []
        for g in groups:
            frag_text = (g.get("text") or "").strip()
            if not frag_text:
                continue
            for ci in (g.get("cats") or [g.get("cat")]):
                if not isinstance(ci, int) or not (0 <= ci < len(self.cats)):
                    continue
                res = self._save_fragment_to_base(frag_text, ci, ask=False,
                                                  quiet=True)
                if res.get("status") == "added":
                    added += 1
                elif res.get("status") in ("exists_same", "exists_other"):
                    skipped += 1
                if res.get("message"):
                    messages.append(res["message"])
        if not silent and messages:
            try:
                messagebox.showinfo("Фрагменты в базу",
                                    chr(10).join(messages),
                                    parent=self.root)
            except Exception:
                pass
        if not silent and (added or skipped):
            try:
                self._flash_status("В базу маркеров: +%d фрагм., дублей %d"
                                   % (added, skipped))
            except Exception:
                pass
        return {"added": added, "skipped": skipped, "messages": messages}

    def _mb_mirror_new_category(self, cat):
        """Создать категорию в активной базе маркеров с тем же ID."""
        if self.mb_base is None:
            return
        try:
            self.mb_base.add_category(cat["name"], cat.get("color", "#CCCCCC"),
                                      cat_id=cat.get("id"))
        except Exception:
            pass

    def _mb_mirror_rename_category(self, old_name, new_name):
        """Переименование категории в базе маркеров: находим по стабильному ID
        (или по старому имени), переименовываем — ID и фрагменты сохраняются."""
        if self.mb_base is None:
            return
        try:
            cat = None
            for c in self.cats:
                if c.get("name") == new_name and c.get("id"):
                    cat = self.mb_base.get_category(c["id"])
                    break
            if cat is None:
                cat = self.mb_base.find_category_by_name(old_name)
            if cat is not None:
                self.mb_base.rename_category(cat["id"], new_name)
        except Exception:
            pass

    def _mb_mirror_category_color(self, name, color):
        if self.mb_base is None:
            return
        try:
            cat = self.mb_base.find_category_by_name(name)
            if cat is not None:
                cat["color"] = color
                self.mb_base._write_category(cat)
        except Exception:
            pass

    def _mb_archive_category(self, name):
        """Мягкое удаление в базе: active=false, данные на диске целы."""
        if self.mb_base is None:
            return
        try:
            cat = self.mb_base.find_category_by_name(name)
            if cat is not None:
                self.mb_base.archive_category(cat["id"])
        except Exception:
            pass

    def _rename_category(self, k):
        old_name = self.cats[k]["name"]
        name = simpledialog.askstring("Переименовать", "Новое название:",
                                      initialvalue=old_name, parent=self.root)
        if name and name.strip():
            new_name = name.strip()
            self.cats[k]["name"] = new_name
            self._mb_mirror_rename_category(old_name, new_name)
            self._save_settings()
            self._refresh_categories()

    def _set_cat_color(self, k):
        color = simpledialog.askstring("Цвет", "HEX-код цвета:",
                                       initialvalue=self.cats[k]["color"], parent=self.root)
        if not color or not color.strip():
            return
        color = color.strip()
        if not re.match(r"^#[0-9A-Fa-f]{6}$", color):
            # Невалидный цвет уронил бы tag_configure при отрисовке меток.
            messagebox.showerror("Цвет", "Нужен HEX-код вида #RRGGBB.", parent=self.root)
            return
        old_name = self.cats[k]["name"]
        self.cats[k]["color"] = color
        self._mb_mirror_category_color(old_name, color)
        self._save_settings()
        self._refresh_categories()

    def _remove_category(self, k):
        if len(self.cats) <= 1:
            messagebox.showinfo("Категории", "Последнюю категорию удалить нельзя.", parent=self.root)
            return
        name = self.cats[k]["name"]
        if not messagebox.askyesno("Удалить категорию", "Удалить «%s»? Все её метки снимутся." % name,
                                   parent=self.root):
            return
        rem = [i for i, cs in norm_marks(self.marks).items() if k in cs]
        for i in rem:
            del self.marks[i]
        self.pairs = [pr for pr in self.pairs if pr[0] not in rem and pr[1] not in rem]
        # у оставшихся слов снимаем удаляемую категорию и сдвигаем индексы
        new_marks = {}
        for i, cs in norm_marks(self.marks).items():
            cs2 = [ci for ci in cs if ci != k]
            if cs2:
                new_marks[i] = [ci if ci < k else ci - 1 for ci in cs2]
        self.marks = new_marks
        # в базе маркеров — мягкое удаление (архив): папка и фрагменты целы
        self._mb_archive_category(name)
        del self.cats[k]
        if self.active_cat >= len(self.cats):
            self.active_cat = max(0, len(self.cats) - 1)
        self._save_settings()
        self._render_marks()
        self._refresh_report()
        self._refresh_categories()

    # --- загрузка текста -------------------------------------------------

    def _open_file(self):
        path = filedialog.askopenfilename(title="Открыть .txt",
                                          filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")],
                                          initialdir=str(QUEUE_DIR if QUEUE_DIR.exists() else BASE_DIR))
        if not path:
            return
        try:
            text = read_text_file(path)
        except Exception as exc:
            messagebox.showerror("Открыть файл", str(exc), parent=self.root)
            return
        self._load_text(text, Path(path))

    def _paste_text(self):
        try:
            text = self.root.clipboard_get()
        except Exception:
            messagebox.showinfo("Вставить текст", "Буфер пуст.", parent=self.root)
            return
        if not text.strip():
            messagebox.showinfo("Вставить текст", "Буфер пуст.", parent=self.root)
            return
        self._load_text(text, None)

    def _next_queue(self):
        files = sorted(p for p in QUEUE_DIR.glob("*.txt")) if QUEUE_DIR.exists() else []
        if not files:
            messagebox.showinfo("Очередь", "data\\texts пуст — положите туда .txt файлы.", parent=self.root)
            return
        path = files[0]
        try:
            text = read_text_file(path)
        except Exception as exc:
            messagebox.showerror("Очередь", str(exc), parent=self.root)
            return
        self._load_text(text, path)

    def _load_text(self, text, path):
        self._loading = True
        try:
            self._load_text_inner(text, path)
        finally:
            self._loading = False
        # снимок «сохранённого» состояния: по нему проверяются несохранённые
        # изменения при пакетном переходе (задача 13.3)
        self._mark_saved()
        self._sync_batch_index_for(path)
        self._update_nav_ui()

    def _load_text_inner(self, text, path):
        self._push_undo()
        self.words, self.spans = [], []
        for m in re.finditer(r"\S+", text):
            self.words.append(m.group(0))
            self.spans.append((m.start(), m.end()))
        self.marks, self.pairs = {}, []
        self.mark_meta, self.auto_exclusions = {}, []
        self.undo_stack = []
        self.redo_stack = []
        self.pending_pair = None
        self.current_path = path
        self.current_verdict = None
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.tag_configure("pair", underline=True)
        if path is not None:
            m, p = load_marks(path.name)
            if m or p:
                self.marks, self.pairs = m, p
                extras = load_marks_extras(path.name)
                self.mark_meta = extras.get("mark_meta") or {}
                self.auto_exclusions = extras.get("auto_exclusions") or []
                verdict = load_labels().get(path.name)
                self.current_verdict = verdict
        self._render_marks()
        self._refresh_report()
        self._refresh_categories()
        self._update_queue_label()
        self.nb.select(0)
        try:
            if getattr(self, "_text_placeholder_update", None):
                self._text_placeholder_update()
        except Exception:
            pass

    def _update_queue_label(self):
        n = len(list(QUEUE_DIR.glob("*.txt"))) if QUEUE_DIR.exists() else 0
        name = self.current_path.name if self.current_path else "—"
        self.queue_label.config(text="%d файлов в очереди (положите .txt в data\\texts) · сейчас: %s%s" % (
            n, name, (" [%s]" % self.current_verdict) if self.current_verdict else ""))

    # --- статусы произведений и пакетный разбор (задача 13.3) -------------

    def _statuses_store(self):
        """Хранилище статусов произведений (ленивая загрузка)."""
        if getattr(self, "_statuses_cache", None) is None:
            self._statuses_cache = load_statuses()
        return self._statuses_cache

    def _statuses_reload(self):
        self._statuses_cache = load_statuses()
        return self._statuses_cache

    def _product_status(self, name, verdict=None):
        """Отображаемый статус произведения (с учётом очереди «На разбор»)."""
        return mb.effective_status(name, verdict, self._statuses_store())

    def _set_status(self, name, status, **extra):
        """Установить и СОХРАНИТЬ статус произведения в statuses.json."""
        if not name:
            return None
        store = self._statuses_store()
        rec = mb.set_product_status(name, store, status, **extra)
        try:
            save_statuses_store(store)
        except Exception:
            pass
        self._refresh_status_ui()
        return rec

    def _mark_in_progress(self):
        """Любое изменение разметки текущего текста → статус in_progress.
        Разобранный текст (reviewed) не понижается."""
        if self.current_path is None:
            return
        name = self.current_path.name
        cur = mb.get_product_status(name, self._statuses_store())
        if cur == mb.STATUS_REVIEWED:
            return
        if cur != mb.STATUS_IN_PROGRESS:
            self._set_status(name, mb.STATUS_IN_PROGRESS,
                             last_saved=self._now_str())

    @staticmethod
    def _now_str():
        return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _refresh_status_ui(self):
        """Обновить индикаторы статусов в открытых окнах и панелях."""
        self._update_review_banner()
        self._update_work_queue_panel()
        self._update_nav_ui()
        if self._base_alive():
            try:
                self._base_fill_list()
            except Exception:
                pass

    # --- несохранённые изменения ------------------------------------------

    def _current_snapshot(self):
        return (self.current_path.name if self.current_path else None,
                {i: sorted(cs) for i, cs in norm_marks(self.marks).items()},
                [tuple(pr) for pr in self.pairs])

    def _mark_saved(self):
        self._saved_snapshot = self._current_snapshot()

    def _has_unsaved_changes(self):
        """Есть ли несохранённые изменения разметки текущего текста."""
        if self.current_path is None:
            return False
        if self._saved_snapshot is None:
            return bool(self.marks or self.pairs)
        return self._current_snapshot() != self._saved_snapshot

    def _ask_save_on_switch(self):
        """Диалог при переходе к другому тексту.

        True — сохранить и перейти; False — перейти без сохранения;
        None — отменить переход (остаться на текущем тексте)."""
        msg = ("В текущем тексте есть несохранённые изменения.\n\n"
               "«Да» — сохранить и перейти.\n"
               "«Нет» — перейти без сохранения.\n"
               "«Отмена» — остаться на текущем тексте.")
        fn = getattr(messagebox, "askyesnocancel", None)
        if fn is not None:
            return fn("Несохранённые изменения", msg, parent=self.root)
        if messagebox.askyesno("Несохранённые изменения", msg, parent=self.root):
            return True
        return False

    def _switch_to(self, path, force=False):
        """Перейти к тексту path (с проверкой несохранённых изменений).

        Недоступный текст не удаляется молча: предупреждение + False.
        Возвращает True, если текст открыт."""
        path = Path(path)
        if not path.exists():
            self._flash_status("Источник недоступен: %s" % path.name)
            try:
                messagebox.showwarning(
                    "Источник недоступен",
                    "Текст недоступен: %s\nЗапись не удалена." % path,
                    parent=self.root)
            except Exception:
                pass
            return False
        if not force and self._has_unsaved_changes():
            ans = self._ask_save_on_switch()
            if ans is None:
                return False
            if ans:
                old_path = self.current_path
                self._save_marks()
                self._batch_sync_item_path(old_path, self.current_path)
        try:
            text = read_text_file(path)
        except Exception as exc:
            messagebox.showerror("Открыть текст", str(exc), parent=self.root)
            return False
        self._load_text(text, path)
        return True

    # --- пакетный разбор и навигация --------------------------------------

    def _batch_start(self, items, index=0):
        """Запустить пакетный разбор по выбранному списку произведений."""
        items = [dict(it) for it in (items or [])]
        self.batch_nav = mb.BatchNavigator(items).set_items(items, index)
        self._update_nav_ui()
        if not items:
            self._flash_status("Список текстов пуст")
            return False
        return self._batch_open_index(self.batch_nav.index)

    def _batch_sync_item_path(self, old_path, new_path):
        """После сохранения разметки файл мог переехать (вердикт «на
        разбор») — обновить путь элемента пакета, чтобы переход не сломался."""
        nav = getattr(self, "batch_nav", None)
        if nav is None or not nav.items or old_path is None or new_path is None:
            return
        try:
            old_p, new_p = Path(old_path), Path(new_path)
        except Exception:
            return
        for it in nav.items:
            try:
                if Path(it.get("path")) == old_p:
                    it["path"] = new_p
                    it["name"] = new_p.name
                    it["verdict"] = self.current_verdict or it.get("verdict")
                    break
            except Exception:
                continue

    def _batch_find_available(self, start, tried=None):
        """Следующий доступный индекс (по кругу) или None."""
        nav = self.batch_nav
        tried = set(tried or ())
        for j in range(start + 1, len(nav.items)):
            if j in tried:
                continue
            try:
                if Path(nav.items[j].get("path")).exists():
                    return j
            except Exception:
                continue
        for j in range(0, start):
            if j in tried:
                continue
            try:
                if Path(nav.items[j].get("path")).exists():
                    return j
            except Exception:
                continue
        return None

    def _batch_open_index(self, i, force=False):
        """Открыть элемент пакета по индексу. Недоступные тексты пропускаются
        с предупреждением (запись НЕ удаляется молча)."""
        nav = self.batch_nav
        if not nav.items:
            return False
        i = max(0, min(int(i), len(nav.items) - 1))
        tried = set()
        while i not in tried:
            tried.add(i)
            item = nav.items[i]
            path = Path(item.get("path"))
            if path.exists():
                ok = self._switch_to(path, force=force)
                # индекс меняем только при успешном переходе: при «Отмене»
                # в диалоге сохранения остаёмся на текущем тексте
                if ok:
                    nav.index = i
                self._update_nav_ui()
                return ok
            # недоступный текст: предупреждение, запись остаётся в списке
            self._flash_status("Источник недоступен: %s" % path.name)
            item["unavailable"] = True
            try:
                messagebox.showwarning(
                    "Источник недоступен",
                    "Текст недоступен: %s\nЗапись не удалена, переход к "
                    "следующему доступному." % path.name,
                    parent=self.root)
            except Exception:
                pass
            nxt = self._batch_find_available(i, tried)
            if nxt is None:
                nav.index = i
                self._update_nav_ui()
                return False
            i = nxt
        return False

    def _batch_next(self):
        nav = self.batch_nav
        if not nav.has_next():
            return False
        return self._batch_open_index(nav.index + 1)

    def _batch_prev(self):
        nav = self.batch_nav
        if not nav.has_prev():
            return False
        return self._batch_open_index(nav.index - 1)

    def _sync_batch_index_for(self, path):
        """Если открытый текст есть в пакете — обновить текущий индекс."""
        nav = getattr(self, "batch_nav", None)
        if nav is None or not nav.items or path is None:
            return
        try:
            target = Path(path)
        except Exception:
            return
        for i, it in enumerate(nav.items):
            try:
                if Path(it.get("path")) == target:
                    nav.index = i
                    break
            except Exception:
                continue

    def _update_nav_ui(self):
        """Кнопки Previous/Next и строка «Текст N из M»."""
        nav = getattr(self, "batch_nav", None) or mb.BatchNavigator([])
        if getattr(self, "nav_prev_btn", None) is not None:
            try:
                self.nav_prev_btn.config(
                    state="normal" if nav.has_prev() else "disabled")
            except Exception:
                pass
        if getattr(self, "nav_next_btn", None) is not None:
            try:
                self.nav_next_btn.config(
                    state="normal" if nav.has_next() else "disabled")
            except Exception:
                pass
        if getattr(self, "nav_status_label", None) is not None:
            try:
                self.nav_status_label.config(
                    text="%s · На разбор: %d · Разобрано в этой сессии: %d"
                         % (nav.position_text(), self._count_dir("на разбор"),
                            getattr(self, "session_reviewed", 0)))
            except Exception:
                pass

    # --- очередь «На разбор» и панель «Очередь работы» ---------------------

    def _review_queue_items(self):
        """Произведения из очереди «На разбор» (папка вердикта «на разбор»)."""
        out = []
        d = VERDICT_DIRS.get("на разбор")
        if d is not None and Path(d).is_dir():
            for p in sorted(Path(d).glob("*.txt")):
                out.append({"name": p.name, "path": p, "verdict": "на разбор",
                            "source_name": "База вердиктов"})
        return out

    def _open_review_queue(self):
        """Клик по баннеру: открыть список «На разбор», первое произведение
        и пакетный режим по очереди."""
        items = self._review_queue_items()
        if not items:
            self._flash_status("Очередь «На разбор» пуста")
            self._update_review_banner()
            return
        self._open_base()
        try:
            if getattr(self, "base_filter", None) is not None:
                self.base_filter.set("на разбор")
                self._base_fill_list()
        except Exception:
            pass
        self._batch_start(items, 0)

    def _update_review_banner(self):
        """Баннер «У вас N произведений на разбор» (скрыт при N = 0)."""
        lbl = getattr(self, "review_banner", None)
        if lbl is None:
            return
        n = self._count_dir("на разбор")
        try:
            if n > 0:
                lbl.config(text="🔴 У вас %d %s на разбор"
                                % (n, self._plural(n, "произведение",
                                                   "произведения",
                                                   "произведений")))
                lbl.pack(side="top", fill="x", pady=(0, 2))
            else:
                lbl.pack_forget()
        except Exception:
            pass

    @staticmethod
    def _plural(n, one, few, many):
        n = abs(int(n))
        if n % 10 == 1 and n % 100 != 11:
            return one
        if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
            return few
        return many

    def _build_work_queue_panel(self):
        """Нижняя информационная панель «Очередь работы» (задача 13.3)."""
        panel = tk.Frame(self.root, bd=1, relief="groove")
        self.work_queue_frame = panel
        self.work_queue_title = tk.Label(panel, text="Очередь работы:",
                                         anchor="w",
                                         font=("TkDefaultFont", 9, "bold"))
        self.work_queue_title.pack(side="left", padx=(6, 4))
        add_tooltip(self.work_queue_title,
                    "Сводка очереди работы по активному датасету. Клик по "
                    "строке открывает соответствующий фильтр.")
        self.work_queue_labels = {}
        for key, text, tip in (
                ("review", "🔴 На разбор: 0",
                 "Клик — открыть список «На разбор» и пакетный режим."),
                ("in_progress", "🟡 В процессе: 0",
                 "Клик — открыть тексты, которые уже разбирались."),
                ("reviewed", "🟢 Разобрано: 0",
                 "Клик — открыть разобранные тексты.")):
            lbl = tk.Label(panel, text=text, anchor="w", cursor="hand2")
            lbl.pack(side="left", padx=8)
            lbl.bind("<Button-1>", lambda e, k=key: self._open_status_filter(k))
            add_tooltip(lbl, tip)
            self.work_queue_labels[key] = lbl
        try:
            panel.pack(side="bottom", fill="x", before=self.hint_bar)
        except Exception:
            panel.pack(side="bottom", fill="x")
        self._update_work_queue_panel()

    def _work_queue_stats(self):
        """Лёгкие счётчики для нижней панели: на разбор / в процессе /
        разобрано (по активному датасету и статусам)."""
        store = self._statuses_store()
        items = mb.statuses_items(store)
        in_prog = sum(1 for rec in items.values()
                      if (rec or {}).get("status") == mb.STATUS_IN_PROGRESS)
        reviewed = sum(1 for rec in items.values()
                       if (rec or {}).get("status") == mb.STATUS_REVIEWED)
        return {"review": self._count_dir("на разбор"),
                "in_progress": in_prog, "reviewed": reviewed}

    def _update_work_queue_panel(self):
        labels = getattr(self, "work_queue_labels", None) or {}
        if not labels:
            return
        stats = self._work_queue_stats()
        ds_name = ""
        try:
            if self.mb_dataset is not None:
                ds_name = self.mb_dataset.meta.get("name") or ""
        except Exception:
            ds_name = ""
        title = getattr(self, "work_queue_title", None)
        if title is not None:
            try:
                title.config(text=("Очередь работы (%s):" % ds_name) if ds_name
                             else "Очередь работы:")
            except Exception:
                pass
        for key, icon, name in (("review", "🔴", "На разбор"),
                                ("in_progress", "🟡", "В процессе"),
                                ("reviewed", "🟢", "Разобрано")):
            lbl = labels.get(key)
            if lbl is None:
                continue
            try:
                lbl.config(text="%s %s: %d" % (icon, name, stats.get(key, 0)))
            except Exception:
                pass

    def _open_status_filter(self, key):
        """Клик по строке панели «Очередь работы»: открыть фильтр и пакет."""
        self._open_base()
        try:
            if key == "review":
                self.base_filter.set("на разбор")
                items = self._review_queue_items()
            else:
                self.base_filter.set("все")
                want = (mb.STATUS_IN_PROGRESS if key == "in_progress"
                        else mb.STATUS_REVIEWED)
                store = self._statuses_store()
                items = [p for p in mb.collect_products(self.mb_dataset,
                                                        VERDICT_DIRS)
                         if mb.get_product_status(p["name"], store) == want]
            self._base_fill_list()
        except Exception:
            items = []
        if items:
            self._batch_start(items, 0)
        return items

    # --- разметка ---------------------------------------------------------

    def _char_index(self, widget_index):
        try:
            n = int(self.text.count("1.0", widget_index)[0])
        except Exception:
            n = 0
        return n

    def _word_at(self, x, y):
        try:
            idx = self._char_index(self.text.index("@%d,%d" % (x, y)))
        except Exception:
            return None
        pos = bisect_right([s for s, e in self.spans], idx) - 1
        if 0 <= pos < len(self.spans):
            s, e = self.spans[pos]
            if s <= idx < e:
                return pos
        return None

    def _snapshot_state(self):
        """Снимок разметки для undo/redo (глубокая копия)."""
        return ({i: list(cs) for i, cs in norm_marks(self.marks).items()},
                list(self.pairs),
                {k: dict(v) for k, v in self.mark_meta.items()},
                [dict(e) for e in self.auto_exclusions])

    def _restore_state(self, entry):
        if len(entry) >= 4:
            self.marks, self.pairs, self.mark_meta, self.auto_exclusions = entry[:4]
        else:
            self.marks, self.pairs = entry[:2]
        self._render_marks()
        self._refresh_report()

    def _push_undo(self):
        # marks теперь {индекс: [категории]} — нужна ГЛУБОКАЯ копия списков,
        # иначе откат затрёт изменения тех же слов. Вместе с метками в снимок
        # идут источник меток (mark_meta) и ручные исключения авторазметки:
        # автоанализ должен откатываться ОДНОЙ операцией Ctrl+Z.
        self.undo_stack.append(self._snapshot_state())
        if len(self.undo_stack) > 200:
            self.undo_stack.pop(0)
        # новое действие обнуляет redo (задача 13.2)
        if hasattr(self, "redo_stack"):
            self.redo_stack = []

    def _on_click(self, event):
        self.text.mark_set("insert", "@%d,%d" % (event.x, event.y))
        if getattr(self, "active_cat_mode", False):
            # Категория активна: разметка идёт ТОЛЬКО по выделению
            # (ButtonRelease-1). Клик без выделения ничего не окрашивает
            # и существующие метки не снимает.
            return
        w = self._word_at(event.x, event.y)
        if w is None:
            return
        # задача 16: клик по участнику подтверждённой рифмовочной пары
        # показывает связь и подсвечивает связанный фрагмент (related_hit)
        if self._rhyme_relations_for_word(w):
            self._rhyme_click_word(w)
            return
        if self.opt_click_word.get():
            self._toggle_mark(w)

    def _on_ctrl_click(self, event):
        w = self._word_at(event.x, event.y)
        if w is None:
            return
        self._unmark_word(w)
        return "break"

    def _on_right_click(self, event):
        """ПКМ по тексту: контекстное меню (сохранение фрагмента в базу,
        удаление метки из ТЕКУЩЕГО текста, поиск в базе и т.п.).

        Связывание пары переехало на Ctrl+ПКМ и кнопку «⇄ Связать пару»."""
        if getattr(event, "state", 0) & 0x0004:  # Control нажат
            return self._on_ctrl_right_click(event)
        menu = self._build_text_menu(event.x, event.y)
        if menu is None:
            return
        try:
            menu.tk_popup(event.x_root, event.y_root)
        except Exception:
            pass
        return "break"

    def _on_ctrl_right_click(self, event):
        """Ctrl+ПКМ — прежнее поведение: связать два отмеченных слова в пару."""
        w = self._word_at(event.x, event.y)
        if w is None or w not in self.marks:
            return
        if self._pair_first is None:
            self._pair_first = w
            self._flash_status("Выбрано 1-е слово пары: «%s» — Ctrl+ПКМ по второму"
                               % self.words[w])
        else:
            self._push_undo()
            a, b = sorted((self._pair_first, w))
            if a != b and (a, b) not in self.pairs:
                self.pairs.append((a, b))
            self._pair_first = None
            self._render_marks()
            self._refresh_report()

    def _on_escape(self, event=None):
        self._pair_first = None

    def _toggle_mark(self, w):
        """Клик по слову: добавить активную категорию / снять ТОЛЬКО её.
        Остальные категории слова сохраняются (мультикатегорийность);
        если категорий не осталось — ключ удаляется из разметки.

        Ручное снятие АВТОМАТИЧЕСКОЙ метки запоминается как исключение
        этого текста: повторный автоанализ её не вернёт."""
        self._push_undo()
        cs = mark_cats(self.marks, w)
        if self.active_cat in cs:
            self._record_auto_exclusion([w], self.active_cat)
            remove_mark(self.marks, w, self.active_cat)
            self._drop_mark_meta(w, self.active_cat)
            if w not in self.marks:
                self.pairs = [pr for pr in self.pairs if w not in pr]
        else:
            add_mark(self.marks, w, self.active_cat)
            self._set_mark_meta(w, self.active_cat, SRC_MANUAL)
        self._render_marks()
        self._refresh_report()

    def _unmark_word(self, w):
        """Ctrl+клик: снять со слова ВСЕ категории."""
        if w in self.marks:
            self._push_undo()
            for ci in mark_cats(self.marks, w):
                self._record_auto_exclusion([w], ci)
            remove_mark(self.marks, w, None)
            self._drop_mark_meta(w)
            self.pairs = [pr for pr in self.pairs if w not in pr]
            self._render_marks()
            self._refresh_report()

    # --- источник метки и ручные исключения авторазметки -------------------

    def _cat_key_at(self, ci):
        """Ключ категории по её индексу в self.cats (id базы, иначе имя)."""
        if 0 <= ci < len(self.cats):
            return cat_key(self.cats[ci])
        return ""

    def _mark_source(self, w, ci):
        """Источник метки слова w по категории ci: 'auto' | 'manual'."""
        m = self.mark_meta.get((w, self._cat_key_at(ci)))
        return (m or {}).get("source") or SRC_MANUAL

    def _set_mark_meta(self, w, ci, source, fragment_id=None):
        key = self._cat_key_at(ci)
        if not key:
            return
        cat = self.cats[ci] if 0 <= ci < len(self.cats) else {}
        self.mark_meta[(w, key)] = {"source": source,
                                    "fragment_id": fragment_id,
                                    "category_id": cat.get("id") or ""}

    def _drop_mark_meta(self, w, ci=None):
        if ci is None:
            for k in [k for k in self.mark_meta if k[0] == w]:
                self.mark_meta.pop(k, None)
        else:
            self.mark_meta.pop((w, self._cat_key_at(ci)), None)

    def _record_auto_exclusion(self, word_indexes, ci):
        """Ручное снятие АВТОМАТИЧЕСКОЙ метки -> локальное исключение этого
        текста: обычный повторный автоанализ совпадение не вернёт. Глобальная
        база маркеров при этом НЕ меняется (ТЗ раздел 7)."""
        idxs = [i for i in (word_indexes or []) if 0 <= i < len(self.spans)]
        if not idxs or not (0 <= ci < len(self.cats)):
            return None
        auto_words = [i for i in idxs if self._mark_source(i, ci) == SRC_AUTO]
        if not auto_words:
            return None
        cat = self.cats[ci]
        fid = None
        for i in auto_words:
            m = self.mark_meta.get((i, cat_key(cat))) or {}
            if m.get("fragment_id"):
                fid = m["fragment_id"]
        s = self.spans[min(auto_words)][0]
        e = self.spans[max(auto_words)][1]
        text = self.text.get("1.0", "end-1c")
        rec = {"text_id": (self.current_path.name if self.current_path else ""),
               "start": s, "end": e, "text": text[s:e],
               "fragment_id": fid,
               "category_id": cat.get("id") or "",
               "category_name": cat.get("name") or "",
               "action": SRC_EXCLUDED,
               "created_at": datetime.datetime.now().strftime(
                   "%Y-%m-%d %H:%M:%S")}
        for ex in self.auto_exclusions:
            if (ex.get("start") == s and ex.get("end") == e
                    and ex.get("category_id") == rec["category_id"]):
                return ex
        self.auto_exclusions.append(rec)
        return rec

    # --- автоанализ текста по активной базе маркеров -----------------------

    def _auto_fragments(self):
        """Активные фрагменты активных категорий активной базы — плоские
        словари для поиска совпадений (id, text, normalized, category_id,
        category_name). Архивные категории и неактивные фрагменты НЕ берутся."""
        out = []
        if self.mb_base is None:
            return out
        try:
            active = self.mb_base.active_fragments()
        except Exception:
            return out
        for cat, f in active:
            out.append({
                "id": f.get("id") or "",
                "text": f.get("text") or "",
                "normalized": f.get("normalized")
                or mb.normalize_fragment(f.get("text", "")),
                "category_id": cat.get("id") or f.get("category_id") or "",
                "category_name": cat.get("name") or f.get("category_name") or "",
            })
        return out

    def _cat_index_for_base_id(self, cat_id, name=""):
        """Индекс категории станка для категории базы маркеров. Связь — по
        стабильному category_id (не по отображаемому имени); если категории
        в станке нет, она добавляется в список (файлы базы не меняются)."""
        if cat_id:
            for i, c in enumerate(self.cats):
                if c.get("id") == cat_id:
                    return i
        if name:
            for i, c in enumerate(self.cats):
                if c.get("name") == name:
                    return i
        base_cat = None
        if self.mb_base is not None and cat_id:
            try:
                base_cat = self.mb_base.get_category(cat_id)
            except Exception:
                base_cat = None
        rec = {"name": (base_cat or {}).get("name") or name or "Без имени",
               "color": (base_cat or {}).get("color")
               or PALETTE[len(self.cats) % len(PALETTE)],
               "id": cat_id or mb.new_id("cat")}
        self.cats.append(rec)
        try:
            self._save_settings()
        except Exception:
            pass
        return len(self.cats) - 1

    @perf_timed("ui.auto_analysis")
    def _auto_analysis(self, mode=None, force=False):
        """Автоанализ текущего текста по активной базе маркеров.

        mode: AUTO_MODE_NEW (по умолчанию — только новые совпадения),
              AUTO_MODE_AUTO (пересчитать только автоматические метки),
              AUTO_MODE_ALL (пересчитать всю разметку, с подтверждением).
        force=True — не спрашивать подтверждение для режима ALL.

        Весь проход — ОДНА операция undo. Ручные метки не снимаются.
        Ручные исключения (снятые пользователем авто-метки) при обычном
        повторном запуске не возвращаются. База маркеров не меняется.
        Возвращает {"matches", "ranges", "added", "excluded", "mode"} или None,
        если анализ не выполнялся."""
        if getattr(self, "_auto_busy", False):
            self._flash_status("Автоанализ уже выполняется.")
            return None
        text = self.text.get("1.0", "end-1c")
        if not text.strip() or not self.words:
            messagebox.showinfo("Автоанализ",
                                "Сначала вставьте или откройте текст для анализа.",
                                parent=self.root)
            return None
        if self.mb_base is None:
            messagebox.showinfo("Автоанализ",
                                "Активная база маркеров не подключена.\n"
                                "Подключите базу во вкладке «БАЗА».",
                                parent=self.root)
            return None
        frags = self._auto_fragments()
        if not frags:
            messagebox.showinfo("Автоанализ",
                                "В активной базе нет фрагментов для анализа.",
                                parent=self.root)
            return None
        mode = mode or self.var_auto_mode.get() or AUTO_MODE_NEW
        if mode == AUTO_MODE_ALL and not force:
            ok = messagebox.askyesno(
                "Автоанализ заново",
                "Ранее вручную удалённые автоматические совпадения могут быть "
                "восстановлены.\nРучные метки будут сняты.\nПродолжить?",
                parent=self.root)
            if not ok:
                return None
        self._auto_busy = True
        try:
            self._flash_status("Автоанализ: найдено 0 фрагментов…")
            exclusions = [] if mode == AUTO_MODE_ALL else list(self.auto_exclusions)
            matches = mb.find_text_matches(text, frags, exclusions)
            self._push_undo()  # весь автоанализ — одна операция Ctrl+Z
            if mode == AUTO_MODE_AUTO:
                for i in list(norm_marks(self.marks).keys()):
                    for ci in list(mark_cats(self.marks, i)):
                        if self._mark_source(i, ci) == SRC_AUTO:
                            remove_mark(self.marks, i, ci)
                            self._drop_mark_meta(i, ci)
                    if i not in self.marks:
                        self.pairs = [pr for pr in self.pairs if i not in pr]
            elif mode == AUTO_MODE_ALL:
                self.marks, self.pairs = {}, []
                self.mark_meta, self.auto_exclusions = {}, []
            added = 0
            for m in matches:
                ci = self._cat_index_for_base_id(m.get("category_id"),
                                                 m.get("category_name"))
                idxs = [i for i, (ws, we) in enumerate(self.spans)
                        if ws >= m["start"] and we <= m["end"]]
                for i in idxs:
                    if ci in mark_cats(self.marks, i):
                        continue  # уже отмечено — не дублируем и не трогаем
                    add_mark(self.marks, i, ci)
                    self._set_mark_meta(i, ci, SRC_AUTO, m.get("fragment_id"))
                    added += 1
            self._render_marks()
            self._refresh_report()
            try:
                self._update_counters()
            except Exception:
                pass
            n_matches = len(matches)
            n_ranges = len({(m["start"], m["end"]) for m in matches})
            if n_matches:
                msg = ("Автоанализ завершён: найдено %d совпадений в %d диапазонах."
                       % (n_matches, n_ranges))
            else:
                msg = "Автоанализ завершён: совпадений с базой не найдено."
            if added:
                msg += " Новых меток: %d." % added
            self._flash_status(msg)
            return {"matches": n_matches, "ranges": n_ranges, "added": added,
                    "excluded": len(self.auto_exclusions), "mode": mode}
        finally:
            self._auto_busy = False

    def _run_autoanalysis(self):
        """Кнопка «Автоанализ»: запуск в выбранном режиме."""
        return self._auto_analysis()

    # --- сохранение фрагмента в базу (меню ПКМ и вкладка «БАЗА») -----------

    def _base_cat_for_app_cat(self, ci):
        """Категория базы маркеров для категории станка ci (по стабильному
        category_id, иначе по имени; при отсутствии создаётся)."""
        if self.mb_base is None or not (0 <= ci < len(self.cats)):
            return None
        cat = self.cats[ci]
        base_cat = self.mb_base.get_category(cat.get("id")) if cat.get("id") else None
        if base_cat is None:
            base_cat = self.mb_base.find_category_by_name(cat.get("name", ""))
        if base_cat is None:
            try:
                base_cat = self.mb_base.add_category(cat.get("name", "Без имени"),
                                                     cat.get("color", "#CCCCCC"),
                                                     cat_id=cat.get("id"))
            except Exception:
                return None
        if base_cat is not None and not cat.get("id"):
            cat["id"] = base_cat["id"]
        return base_cat

    def _mb_after_fragment_saved(self):
        """После добавления фрагмента: обновить списки базы и пометить индекс
        устаревшим. Тяжёлая переиндексация НЕ запускается — её делает кнопка
        «Обновить индекс» во вкладке «БАЗА»."""
        self._mb_mark_index_dirty()
        self._mb_skip_index_refresh = True
        try:
            self._mb_fill_categories()
        except Exception:
            pass
        try:
            self._mb_fill_fragments()
        except Exception:
            pass
        finally:
            self._mb_skip_index_refresh = False

    def _save_fragment_to_base(self, frag_text, ci=None, ask=True, quiet=False):
        """Сохранить слово/фразу в активную базу маркеров.

        Дедупликация: тот же фрагмент в той же категории не создаётся —
        сообщение «Фрагмент «…» уже существует в категории «…». Дубликат не
        создан.». Если фрагмент есть в ДРУГОЙ категории — предлагается
        добавить связь с новой категорией (мультикатегорийность).

        quiet=True — не показывать messagebox (пакетное сохранение из вкладки
        «База» собирает сообщения само).
        Возвращает {"status": added|exists_same|exists_other|error|empty|
        cancelled, "fragment_id", "category", "other", "message"}."""
        def say(msg):
            if not quiet:
                messagebox.showinfo("Фрагмент", msg, parent=self.root)

        frag_text = str(frag_text or "").strip()
        if not frag_text:
            say("Нельзя сохранить пустой фрагмент.")
            return {"status": "empty", "message": "Нельзя сохранить пустой фрагмент."}
        if self.mb_base is None:
            say("Активная база маркеров не подключена.\n"
                "Подключите базу во вкладке «БАЗА».")
            return {"status": "error",
                    "message": "Активная база маркеров не подключена."}
        if ci is None:
            ci = self._choose_category_for_save()
            if ci is None:
                return {"status": "cancelled"}
        if not (0 <= ci < len(self.cats)):
            return {"status": "error"}
        cat = self.cats[ci]
        cat_name = cat.get("name", "?")
        base_cat = self._base_cat_for_app_cat(ci)
        if base_cat is None:
            say("Не удалось сохранить фрагмент.\n"
                "Проверьте доступ к базе маркеров.")
            return {"status": "error",
                    "message": "Не удалось сохранить фрагмент. "
                               "Проверьте доступ к базе маркеров."}
        try:
            found = self.mb_base.find_fragment_anywhere(frag_text)
        except Exception:
            found = []
        same = [f for c, f in found if c.get("id") == base_cat["id"]]
        if same:
            msg = ("Фрагмент «%s» уже существует в категории «%s».\n"
                   "Дубликат не создан." % (frag_text, cat_name))
            say(msg)
            self._flash_status("Фрагмент «%s» уже есть в категории «%s»"
                               % (frag_text, cat_name))
            return {"status": "exists_same", "fragment_id": same[0].get("id"),
                    "category": cat_name, "message": msg}
        others = [(c, f) for c, f in found if c.get("id") != base_cat["id"]]
        if others and ask and not quiet:
            other_names = ", ".join("«%s»" % (c.get("name") or "?")
                                    for c, _f in others)
            ok = messagebox.askyesno(
                "Фрагмент уже есть в другой категории",
                "Фрагмент «%s» уже есть в категории %s.\n"
                "Добавить его также в категорию «%s»?"
                % (frag_text, other_names, cat_name),
                parent=self.root)
            if not ok:
                return {"status": "exists_other", "category": cat_name,
                        "other": other_names,
                        "message": "Фрагмент «%s» уже есть в категории %s. "
                                   "Связь не добавлена."
                                   % (frag_text, other_names)}
        try:
            rec = self.mb_base.add_fragment(base_cat["id"], frag_text,
                                            source="manual")
        except Exception:
            rec = None
        if rec is None:
            say("Не удалось сохранить фрагмент.\n"
                "Проверьте доступ к базе маркеров.")
            return {"status": "error",
                    "message": "Не удалось сохранить фрагмент. "
                               "Проверьте доступ к базе маркеров."}
        self._mb_after_fragment_saved()
        if others:
            other_names = ", ".join("«%s»" % (c.get("name") or "?")
                                    for c, _f in others)
            msg = ("Фрагмент сохранён в категории «%s».\n"
                   "Связь с категорией %s добавлена." % (cat_name, other_names))
            say(msg)
            self._flash_status("Фрагмент «%s» → «%s» (связь с %s)"
                               % (frag_text, cat_name, other_names))
        else:
            msg = ("Фрагмент «%s» сохранён в категорию «%s»."
                   % (frag_text, cat_name))
            say(msg)
            self._flash_status("Фрагмент «%s» сохранён в категорию «%s»"
                               % (frag_text, cat_name))
        self._flash_status("Индекс помечен устаревшим — обновите его во "
                           "вкладке «База» (кнопка «Обновить индекс»).")
        return {"status": "added", "fragment_id": rec.get("id"),
                "category": cat_name, "message": msg,
                "other": ", ".join(c.get("name") or "?"
                                   for c, _f in others) or ""}

    def _choose_category_for_save(self, default_ci=None):
        """Компактное меню «Сохранить в:» — активные категории станка +
        «Новая категория…» + «Отмена». Возвращает индекс категории или None.
        Категория НЕ создаётся без подтверждения пользователя."""
        win = tk.Toplevel(self.root)
        win.title("Сохранить фрагмент в категорию")
        result = {"ci": None}
        # wait_window на Tk с withdrawn-мастером сам «нажимает» первую кнопку
        # (диалог закрывается без пользователя). Поэтому ждём переменную,
        # которую выставляют только обработчики кнопок.
        done = tk.BooleanVar(master=win, value=False)
        tk.Label(win, text="Сохранить в:").pack(anchor="w", padx=10, pady=(8, 2))
        box = tk.Frame(win)
        box.pack(fill="both", expand=True, padx=10)

        def pick(ci=None):
            result["ci"] = ci
            try:
                done.set(True)
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        for i, c in enumerate(self.cats):
            label = c.get("name", "?")
            if default_ci is not None and i == default_ci:
                label = "> " + label
            b = tk.Button(box, text=label, anchor="w",
                          command=lambda k=i: pick(k))
            b.pack(fill="x", pady=1)
        tk.Button(box, text="Новая категория…", anchor="w",
                  command=lambda: pick(self._new_category_for_save(win))
                  ).pack(fill="x", pady=(6, 1))
        tk.Button(box, text="Отмена", command=lambda: pick(None)).pack(
            fill="x", pady=(6, 8))
        try:
            win.protocol("WM_DELETE_WINDOW", lambda: pick(None))
        except Exception:
            pass
        # Модальный диалог: grab_set делает только activate_window(modal=True)
        activate_window(win, self.root, modal=True)
        try:
            win.wait_variable(done)
        except Exception:
            pass
        return result["ci"]

    def _new_category_for_save(self, parent=None):
        """Создать категорию по подтверждению пользователя. Возвращает её
        индекс или None."""
        name = simpledialog.askstring("Новая категория", "Название:",
                                      parent=parent or self.root)
        if not name or not name.strip():
            return None
        cat = {"name": name.strip(),
               "color": PALETTE[len(self.cats) % len(PALETTE)],
               "id": mb.new_id("cat")}
        self.cats.append(cat)
        self._mb_mirror_new_category(cat)
        try:
            self._save_settings()
        except Exception:
            pass
        self._refresh_categories()
        return len(self.cats) - 1

    # --- контекстное меню по ПКМ в тексте ----------------------------------

    def _marked_group_at(self, w):
        """Логический размеченный фрагмент, внутри которого стоит слово w
        (те же группы, что у подсветки и отчёта), или None."""
        if w is None or not self.words:
            return None
        text = self.text.get("1.0", "end-1c")
        for g in marked_groups(text, self.words, self.spans,
                               self.marks, self.cats):
            if w in g["word_indexes"]:
                return g
        return None

    def _selected_span(self):
        """Выделенный в редакторе диапазон {"start","end","text"} или None."""
        try:
            if not self.text.tag_ranges("sel"):
                return None
            s = self._char_index(self.text.index("sel.first"))
            e = self._char_index(self.text.index("sel.last"))
        except Exception:
            return None
        if e <= s:
            return None
        text = self.text.get("1.0", "end-1c")
        return {"start": s, "end": e, "text": text[s:e]}

    def _add_word_to_category(self, w, ci):
        """Добавить категорию ci слову w как РУЧНУЮ метку."""
        if w is None or not (0 <= ci < len(self.cats)):
            return
        self._push_undo()
        add_mark(self.marks, w, ci)
        self._set_mark_meta(w, ci, SRC_MANUAL)
        self._render_marks()
        self._refresh_report()

    def _delete_mark_from_text(self, w, ci=None):
        """Удалить метку ИЗ ТЕКУЩЕГО текста (база маркеров не меняется).
        ci=None — снять все категории слова/фрагмента."""
        if w is None:
            return
        idxs = [w]
        g = self._marked_group_at(w) if ci is not None else None
        if g is not None:
            idxs = list(g["word_indexes"])
        self._push_undo()
        for i in idxs:
            for c in list(mark_cats(self.marks, i)):
                if ci is not None and c != ci:
                    continue
                self._record_auto_exclusion([i], c)
                remove_mark(self.marks, i, c)
                self._drop_mark_meta(i, c)
            if i not in self.marks:
                self.pairs = [pr for pr in self.pairs if i not in pr]
        self._render_marks()
        self._refresh_report()
        self._flash_status("Метка снята с текущего текста. База маркеров "
                           "не изменялась.")

    def _build_text_menu(self, x=None, y=None, word=None):
        """Контекстное меню ПКМ. Возвращает tk.Menu или None, если курсор
        вне текста и выделения нет (меню тогда не показывается).

        word — индекс слова под курсором (для тестов и прямых вызовов);
        если не передан, слово определяется по координатам x, y."""
        if word is not None:
            w = word
        elif x is None or y is None:
            w = None
        else:
            w = self._word_at(x, y)
        sel = self._selected_span()
        if w is None and sel is None:
            return None
        menu = tk.Menu(self.root, tearoff=0)
        group = self._marked_group_at(w)
        if group is not None:
            gtext = (group.get("text") or "").strip()
            menu.add_command(
                label="Сохранить фрагмент в базу",
                command=lambda: self._save_fragment_to_base(gtext, group.get("cat")))
            if w is not None and self.words and len(group.get("word_indexes") or []) > 1:
                menu.add_command(
                    label="Сохранить только слово под курсором",
                    command=lambda: self._save_fragment_to_base(
                        self.words[w], group.get("cat")))
            else:
                menu.add_command(
                    label="Сохранить слово в базу",
                    command=lambda: self._save_fragment_to_base(
                        self.words[w] if w is not None else "", group.get("cat")))
        elif w is not None:
            menu.add_command(
                label="Сохранить слово в базу",
                command=lambda: self._save_fragment_to_base(self.words[w]))
        if sel is not None:
            menu.add_command(
                label="Сохранить выделение в базу",
                command=lambda: self._save_fragment_to_base(sel["text"],
                                                            group.get("cat") if group else None))
        if w is not None:
            menu.add_separator()
            sub = tk.Menu(menu, tearoff=0)
            for i, c in enumerate(self.cats):
                sub.add_command(label=c.get("name", "?"),
                                command=lambda k=i: self._add_word_to_category(w, k))
            sub.add_separator()
            sub.add_command(label="Новая категория…",
                            command=lambda: self._new_category_for_save())
            menu.add_cascade(label="Добавить в категорию", menu=sub)
        if group is not None and w is not None:
            menu.add_command(
                label="Удалить метку из текущего текста",
                command=lambda: self._delete_mark_from_text(w))
            cats_in_group = list(dict.fromkeys(
                ci for i in group["word_indexes"]
                for ci in mark_cats(self.marks, i)))
            if len(cats_in_group) > 1:
                subdel = tk.Menu(menu, tearoff=0)
                for ci in cats_in_group:
                    nm = self.cats[ci]["name"] if ci < len(self.cats) else "?"
                    subdel.add_command(
                        label=nm,
                        command=lambda k=ci: self._delete_mark_from_text(w, k))
                menu.add_cascade(label="Удалить категорию с фрагмента",
                                 menu=subdel)
        if group is not None:
            gtext = (group.get("text") or "").strip()
            menu.add_command(label="Найти фрагмент в базе",
                             command=lambda: self._find_fragment_in_base(gtext))
            menu.add_command(label="Показать использование",
                             command=lambda: self._show_fragment_usage(gtext))
        menu.add_separator()
        # задача 16: ручная рифмовочная связь и разрыв связи
        if w is not None:
            menu.add_command(
                label="Связать с рифмой…",
                command=lambda: self._rhyme_menu_link(w))
            rels_here = self._rhyme_relations_for_word(w)
            if rels_here:
                menu.add_command(
                    label="Разорвать рифмовочную связь",
                    command=lambda: self._rhyme_break_relation(
                        rels_here[0].get("relation_id")))
        menu.add_command(
            label="Копировать текст",
            command=lambda: self._copy_text_selection(sel["text"] if sel else
                                                      (self.words[w] if w is not None else "")))
        return menu

    def _rhyme_menu_link(self, word_index):
        """Ручное связывание: первое слово → «Связать с рифмой» → второе
        слово (раздел 17 ТЗ 16). source=manual."""
        if getattr(self, "_rhyme_link_first", None) is None:
            self._rhyme_link_first = int(word_index)
            self._flash_status(
                "Выбрано 1-е слово для рифмовочной связи: «%s» — выберите "
                "второе слово (меню → «Связать с рифмой»)"
                % self.words[word_index])
            return None
        first = self._rhyme_link_first
        self._rhyme_link_first = None
        if first == int(word_index):
            self._flash_status("Ручная связь отменена")
            return None
        rel = self._rhyme_manual_link(first, int(word_index))
        if rel is not None:
            self._flash_status("Ручная рифмовочная связь: %s ↔ %s"
                               % ((rel.get("left") or {}).get("text", ""),
                                  (rel.get("right") or {}).get("text", "")))
        return rel

    def _copy_text_selection(self, text):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text or "")
            self._flash_status("Скопировано: %s" % (text or "")[:40])
            return True
        except Exception:
            return False

    def _find_fragment_in_base(self, frag_text):
        """Открыть «Базу» и найти фрагмент в списке фрагментов."""
        try:
            self._open_base()
            if getattr(self, "mb_frag_search_var", None) is not None:
                self.mb_frag_search_var.set(frag_text)
            self._mb_fill_fragments()
            self._flash_status("Поиск в базе: «%s»" % frag_text)
            return True
        except Exception:
            return False

    def _show_fragment_usage(self, frag_text):
        """Открыть окно статистики использования фрагмента (если он есть в
        активной базе)."""
        if self.mb_base is None:
            messagebox.showinfo("Использование",
                                "Активная база маркеров не подключена.",
                                parent=self.root)
            return None
        try:
            found = self.mb_base.find_fragment_anywhere(frag_text)
        except Exception:
            found = []
        if not found:
            messagebox.showinfo("Использование",
                                "Фрагмент «%s» не найден в активной базе."
                                % frag_text, parent=self.root)
            return None
        _cat, frag = found[0]
        try:
            self._mb_stats_window(frag)
            return frag
        except Exception:
            return None

    def _link_pair_btn(self):
        marked = sorted(self.marks)
        if self._pair_first is not None and self._pair_first in self.marks:
            others = [i for i in marked if i != self._pair_first]
            if others:
                self._push_undo()
                a, b = sorted((self._pair_first, min(others, key=lambda i: abs(i - self._pair_first))))
                if (a, b) not in self.pairs:
                    self.pairs.append((a, b))
                self._pair_first = None
                self._render_marks()
                self._refresh_report()
        elif len(marked) >= 2:
            self._push_undo()
            pr = (marked[-2], marked[-1])
            if pr not in self.pairs:
                self.pairs.append(pr)
            self._render_marks()
            self._refresh_report()
        else:
            self._flash_status("Нужно хотя бы два размеченных слова")

    def _unlink_last_pair(self):
        if self.pairs:
            self._push_undo()
            self.pairs.pop()
            self._render_marks()
            self._refresh_report()

    def _line_range(self):
        i = self.text.index("insert")
        line = int(i.split(".")[0])
        return "%d.0" % line, "%d.end" % line

    def _mark_line(self):
        s, e = self._line_range()
        self._mark_range(s, e)

    def _mark_stanza(self):
        line = int(self.text.index("insert").split(".")[0])
        top = line
        while top > 1 and self.text.get("%d.0" % (top - 1), "%d.end" % (top - 1)).strip():
            top -= 1
        bottom = line
        last = int(self.text.index("end-1c").split(".")[0])
        while bottom < last and self.text.get("%d.0" % (bottom + 1), "%d.end" % (bottom + 1)).strip():
            bottom += 1
        self._mark_range("%d.0" % top, "%d.end" % bottom)

    def _mark_range(self, s, e):
        """s, e — виджет-индексы ('строка.столбец' / 'строка.end').
        «Целая строка/строфа»: отметить ВСЕ слова диапазона активной
        категорией, НЕ уничтожая другие категории на этих словах
        (слово может получить несколько категорий). Сравнение идёт по
        символьным офсетам, а не по строковым индексам Text."""
        try:
            sc = self._char_index(self.text.index(s))
            ec = self._char_index(self.text.index(e))
        except Exception:
            return
        new = [i for i, (ws, we) in enumerate(self.spans)
               if ws < ec and we > sc and self.active_cat not in mark_cats(self.marks, i)]
        if not new:
            return
        self._push_undo()
        for i in new:
            add_mark(self.marks, i, self.active_cat)
        self._render_marks()
        self._refresh_report()

    def _to_linecol(self, char_index):
        """Символьный офсет -> строковый индекс Text 'строка.столбец'.
        Возвращает ИМЕННО строку: tag_add/mark_set/see кортежи не принимают."""
        text = self.text.get("1.0", "end-1c")
        line = text.count("\n", 0, char_index) + 1
        col = char_index - (text.rfind("\n", 0, char_index) + 1)
        return "%d.%d" % (line, col)

    def _undo(self):
        if not self.undo_stack:
            return
        entry = self.undo_stack.pop()
        self.redo_stack.append(self._snapshot_state())
        if len(self.redo_stack) > 200:
            self.redo_stack.pop(0)
        self._restore_state(entry)

    def _redo(self):
        """Redo (Ctrl+Y): вернуть снимок, снятый кнопкой «Снять последнее»."""
        if not self.redo_stack:
            return
        entry = self.redo_stack.pop()
        self.undo_stack.append(self._snapshot_state())
        if len(self.undo_stack) > 200:
            self.undo_stack.pop(0)
        self._restore_state(entry)

    _cat_tag_prefix = "cat_"

    @perf_timed("ui.render_marks")
    def _render_marks(self):
        """Закрашивает разметку в редакторе.

        СПОСОБ ВИЗУАЛИЗАЦИИ (единый для редактора и панели «Текст с пометками»):
        диапазон строится функцией mark_segments — это непрерывные слова с
        одинаковым набором категорий; заливка идёт от spans[i0][0] до
        spans[i1][1], т.е. ВКЛЮЧАЕТ пробелы и пунктуацию между словами
        (отдельными метками они не являются, но красятся как часть фрагмента).
        1 категория  — тег cat_<N> (background цвета категории);
        2+ категорий — основной background первой категории + теги
                       catu_<N> (подчёркивание цветом 2-й категории) и
                       catv_<N> (зачёркивание цветом 3-й и далее).
        Границы разных категорий не сливаются: сегменты с разными наборами
        категорий получают разные наборы тегов. Fallback допустим (Tk не
        умеет несколько background), но в отчёте показаны ВСЕ категории.

        Задача 14: фильтр просмотра (self.view_filter) и режим визуализации
        (self.view_mode) влияют ТОЛЬКО на отрисовку. Сама разметка (marks),
        отчёт и сохранённые файлы не меняются."""
        for tag in list(self.text.tag_names()):
            if (tag.startswith("cat_") or tag.startswith("catu_")
                    or tag.startswith("catv_") or tag.startswith("catd_")
                    or tag.startswith("cato_") or tag == "pair"):
                self.text.tag_delete(tag)
        view_mode = getattr(self, "view_mode", mb.VIEW_MODE_ALL)
        for k, c in enumerate(self.cats):
            self.text.tag_configure("cat_%d" % k, background=c["color"])
            self.text.tag_configure("catu_%d" % k, underline=True,
                                    foreground=c["color"])
            self.text.tag_configure("catv_%d" % k, overstrike=True,
                                    foreground=c["color"])
            # приглушённая заливка (режим «Приглушить остальные»)
            self.text.tag_configure("catd_%d" % k,
                                    background=_dim_color(c["color"], 0.72))
            # «только контуры»: без заливки, цветная рамка-подчёркивание
            self.text.tag_configure("cato_%d" % k, background="",
                                    foreground=mb.POLARITY_COLORS.get(
                                        mb.cat_polarity(c), "#333333"),
                                    underline=True)
        text = self.text.get("1.0", "end-1c")
        for seg in mark_segments(text, self.words, self.spans, self.marks, self.cats):
            s_idx = self._to_linecol(seg["start"])
            e_idx = self._to_linecol(seg["end"])
            cats = seg["cats"]
            if view_mode == mb.VIEW_MODE_NONE:
                continue  # «Без подсветки»: метки на месте, заливки нет
            match = self._segment_matches_view(seg)
            if view_mode == mb.VIEW_MODE_SELECTED and not match:
                continue
            if view_mode == mb.VIEW_MODE_OUTLINE and not match:
                continue
            if view_mode == mb.VIEW_MODE_OUTLINE:
                self.text.tag_add("cato_%d" % cats[0], s_idx, e_idx)
                continue
            if view_mode == mb.VIEW_MODE_DIM and not match:
                self.text.tag_add("catd_%d" % cats[0], s_idx, e_idx)
                continue
            self.text.tag_add("cat_%d" % cats[0], s_idx, e_idx)
            for j, ci in enumerate(cats[1:], start=1):
                t = "catu_%d" % ci if j == 1 else "catv_%d" % ci
                self.text.tag_add(t, s_idx, e_idx)
        self.text.tag_configure("pair", underline=True)
        for a, b in self.pairs:
            for i in (a, b):
                if i < len(self.spans):
                    s, e = self.spans[i]
                    self.text.tag_add("pair", self._to_linecol(s), self._to_linecol(e))
        # задача 16: подсветка подтверждённых рифмовочных пар (отдельные
        # теги rhyme_<N>/related_hit; пользовательские категории не меняются)
        try:
            self._rhyme_analyze(text=text)
            self._rhyme_apply_tags()
        except Exception:
            pass
        self._refresh_categories()
        # Задача 13.3: любая метка/изменение разметки → статус in_progress
        # (при загрузке текста статус не трогаем — _loading=True).
        if not getattr(self, "_loading", False):
            try:
                self._mark_in_progress()
            except Exception:
                pass

    # --- задача 16: контекстный анализ рифмовочных групп ------------------
    # ГЛАВНОЕ ПРАВИЛО: слово входит в рифмовочную группу ≠ подтверждённая
    # рифмовочная пара. Пара появляется только после контекстной проверки
    # (конец строки, одна строфа, расстояние, разные строки, уверенность).
    # Рифмовочная связь — отдельная сущность (relation), а не метка категории.

    def _rhyme_groups_active(self):
        """Активные (не архивные) рифмовочные группы текущей базы."""
        if self.mb_base is None:
            return []
        try:
            return [g for g in self.mb_base.rhyme_groups(include_archived=False)
                    if g.get("active", True)]
        except Exception:
            return []

    def _rhyme_groups_cache_key(self):
        """Ключ кэша анализа рифм: база + группы + режим + исключения."""
        base = self.mb_base
        if base is None:
            return None
        try:
            st = base.groups_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except Exception:
            sig = (0, 0)
        return (str(base.root_dir), sig, self.rhyme_mode,
                len(self.rhyme_exclusions))

    def _rhyme_analyze(self, text=None, force=False):
        """Пересчитать подтверждённые рифмовочные пары текущего текста.
        Возвращает {"relations", "unpaired", "structure"}."""
        if text is None:
            text = self.text.get("1.0", "end-1c")
        groups = self._rhyme_groups_active()
        if not groups or not (text or "").strip():
            self.rhyme_relations = []
            self.rhyme_unpaired = []
            self._rhyme_words = {}
            self._rhyme_structure = None
            self._rhyme_cache_key = None
            return {"relations": [], "unpaired": [], "structure": None}
        key = (self._rhyme_groups_cache_key(), text)
        if (not force and getattr(self, "_rhyme_cache_key", None) == key
                and getattr(self, "_rhyme_last_text", None) == text):
            return {"relations": list(self.rhyme_relations),
                    "unpaired": list(self.rhyme_unpaired),
                    "structure": self._rhyme_structure}
        try:
            res = mb.analyze_rhyme_relations(
                text, groups, mode=self.rhyme_mode,
                exclusions=list(self.rhyme_exclusions or []))
        except Exception:
            res = {"relations": [], "unpaired": [], "structure": None}
        self.rhyme_relations = list(res.get("relations") or [])
        self.rhyme_unpaired = list(res.get("unpaired") or [])
        self._rhyme_structure = res.get("structure")
        # ручные связи (source=manual) сильнее автоматических: добавляем к
        # подтверждённым, если оба слова есть в тексте
        self._rhyme_apply_manual_links(text)
        by_word = {}
        for rel in self.rhyme_relations:
            for side in ("left", "right"):
                wi = (rel.get(side) or {}).get("word_index")
                if wi is None:
                    continue
                by_word.setdefault(int(wi), []).append(rel)
        self._rhyme_words = by_word
        self._rhyme_cache_key = key
        self._rhyme_last_text = text
        return res

    def _rhyme_current(self):
        """Текущий снимок рифмового анализа для отчёта/рецензии."""
        if not getattr(self, "rhyme_relations", None) and \
                not getattr(self, "rhyme_unpaired", None):
            try:
                if self._rhyme_groups_active():
                    self._rhyme_analyze()
            except Exception:
                pass
        return {"relations": list(getattr(self, "rhyme_relations", []) or []),
                "unpaired": list(getattr(self, "rhyme_unpaired", []) or []),
                "mode": getattr(self, "rhyme_mode", mb.RHYME_MODE_STRICT)}

    def _rhyme_apply_manual_links(self, text):
        """Добавить ручные связи (source=manual) в список подтверждённых.
        Ручная связь не возвращается автоанализом, если разорвана вручную
        (manual_exclusion) — исключения уже учтены analyze_rhyme_relations."""
        manual = getattr(self, "rhyme_manual", None) or []
        if not manual:
            return
        st = self._rhyme_structure or mb.split_text_structure(text)
        words = st.get("words") or []
        if not words:
            return
        for rel in manual:
            if not isinstance(rel, dict):
                continue
            lw = mb.normalize_fragment((rel.get("left") or {}).get("text"))
            rw = mb.normalize_fragment((rel.get("right") or {}).get("text"))
            li = int((rel.get("left") or {}).get("line_index", -1))
            ri = int((rel.get("right") or {}).get("line_index", -1))
            left = self._rhyme_find_word(words, lw, li)
            right = self._rhyme_find_word(words, rw, ri)
            if left is None or right is None or left is right:
                continue
            r = dict(rel)
            r["left"] = dict(r.get("left") or {}, word_index=left["word_index"])
            r["right"] = dict(r.get("right") or {}, word_index=right["word_index"])
            r["source"] = "manual"
            r["active"] = True
            self.rhyme_relations.append(r)

    def _rhyme_find_word(self, words, norm, line_index=-1):
        """Найти вхождение слова по нормализованной форме (и строке)."""
        for w in words:
            if w.get("normalized") == norm and (
                    line_index < 0 or w.get("line_index") == line_index):
                return w
        return None

    def _rhyme_apply_tags(self):
        """Подсветка подтверждённых рифмовочных пар в тексте.
        Один общий цвет группы для обоих участников; связанный участник при
        выборе подсвечивается тегом related_hit. Другие теги НЕ стираются."""
        try:
            for tag in list(self.text.tag_names()):
                if tag.startswith("rhyme_") or tag == "related_hit":
                    self.text.tag_delete(tag)
        except Exception:
            return
        if not self.rhyme_relations:
            return
        colors = ["#ffe066", "#a5d8ff", "#b2f2bb", "#ffc9c9", "#d0bfff"]
        group_color = {}
        for rel in self.rhyme_relations:
            gid = rel.get("group_id") or ""
            if gid not in group_color:
                group_color[gid] = colors[len(group_color) % len(colors)]
            tag = "rhyme_%d" % (list(group_color).index(gid))
            try:
                self.text.tag_configure(tag, background=group_color[gid],
                                        underline=True)
                self.text.tag_configure("related_hit",
                                        background="#ffa8a8",
                                        underline=True)
            except Exception:
                continue
            for side in ("left", "right"):
                p = rel.get(side) or {}
                s, e = p.get("start"), p.get("end")
                if s is None or e is None:
                    continue
                try:
                    self.text.tag_add(tag, self._to_linecol(int(s)),
                                      self._to_linecol(int(e)))
                except Exception:
                    pass
        self._rhyme_mark_related_hit()

    def _rhyme_mark_related_hit(self):
        """Подсветить ВТОРОЙ участник выбранной связи тегом related_hit."""
        sel = getattr(self, "rhyme_selected", None)
        if not sel:
            return
        rel = self._rhyme_relation_by_id(sel.get("relation_id"))
        if rel is None:
            return
        other = "right" if sel.get("side") == "left" else "left"
        p = rel.get(other) or {}
        s, e = p.get("start"), p.get("end")
        if s is None or e is None:
            return
        try:
            self.text.tag_add("related_hit", self._to_linecol(int(s)),
                              self._to_linecol(int(e)))
        except Exception:
            pass

    def _rhyme_relation_by_id(self, relation_id):
        for rel in self.rhyme_relations:
            if rel.get("relation_id") == relation_id:
                return rel
        return None

    def _rhyme_relations_for_word(self, word_index):
        return list((self._rhyme_words or {}).get(int(word_index)) or [])

    def _rhyme_click_word(self, word_index):
        """Клик по участнику подтверждённой связи (раздел 13 ТЗ 16):
        показать связь, подсветить второй участник (related_hit) и
        сфокусировать его. Возвращает relation или None."""
        rels = self._rhyme_relations_for_word(word_index)
        if not rels:
            return None
        rel = rels[0]
        left_wi = int((rel.get("left") or {}).get("word_index", -1))
        side = "left" if left_wi == int(word_index) else "right"
        self.rhyme_selected = {"relation_id": rel.get("relation_id"),
                               "side": side, "word": int(word_index)}
        self._rhyme_apply_tags()
        self._rhyme_show_info(rel, side)
        other = rel.get("right") if side == "left" else rel.get("left")
        try:
            s = int((other or {}).get("start"))
            self.text.see(self._to_linecol(s))
        except Exception:
            pass
        return rel

    def _rhyme_show_info(self, rel, side):
        """Показать информацию о связи (панель/статус + окно, если открыто)."""
        if rel is None:
            return
        left, right = rel.get("left") or {}, rel.get("right") or {}
        cur = left if side == "left" else right
        other = right if side == "left" else left
        lines = [
            "Выбранный фрагмент: %s" % cur.get("text", ""),
            "Связан с: %s" % other.get("text", ""),
            "Группа: %s" % (rel.get("group_name") or rel.get("group_id") or ""),
            "Тип: рифмовочная пара",
            "Строки: %d и %d" % (int(left.get("line_index", 0)) + 1,
                                 int(right.get("line_index", 0)) + 1),
            "Расстояние: %d %s" % (
                int(rel.get("line_distance") or 0),
                "строка" if int(rel.get("line_distance") or 0) == 1
                else "строк"),
            "Уверенность: %d%%" % round(float(rel.get("confidence") or 0) * 100),
        ]
        info = "\n".join(lines)
        self._rhyme_last_info = info
        try:
            self._flash_status("Рифмовочная пара: %s ↔ %s"
                               % (cur.get("text", ""), other.get("text", "")))
        except Exception:
            pass
        try:
            if getattr(self, "rhyme_info_var", None) is not None:
                self.rhyme_info_var.set("Рифма: %s ↔ %s · %s"
                                        % (cur.get("text", ""),
                                           other.get("text", ""),
                                           rel.get("group_name") or ""))
        except Exception:
            pass
        return info

    def _rhyme_related_list(self, word_index):
        """Все подтверждённые связи слова (только прошедшие контекст)."""
        out = []
        for rel in self._rhyme_relations_for_word(word_index):
            left_wi = int((rel.get("left") or {}).get("word_index", -1))
            other = rel.get("right") if left_wi == int(word_index) \
                else rel.get("left")
            out.append({"text": (other or {}).get("text", ""),
                        "relation_id": rel.get("relation_id"),
                        "group_name": rel.get("group_name")})
        return out

    def _rhyme_nav(self, delta):
        """Навигация по связанным участникам выбранной связи."""
        sel = getattr(self, "rhyme_selected", None)
        if not sel:
            return
        rel = self._rhyme_relation_by_id(sel.get("relation_id"))
        if rel is None:
            return
        other_side = "right" if sel.get("side") == "left" else "left"
        other_wi = int((rel.get(other_side) or {}).get("word_index", -1))
        self.rhyme_selected = {"relation_id": rel.get("relation_id"),
                               "side": other_side, "word": other_wi}
        self._rhyme_apply_tags()
        self._rhyme_show_info(rel, other_side)

    def _rhyme_group_info_for_word(self, word_index):
        """К какой рифмовочной группе относится слово (без связи)."""
        if word_index is None or word_index >= len(self.words):
            return []
        norm = mb.normalize_fragment(self.words[word_index])
        out = []
        for g in self._rhyme_groups_active():
            for m in g.get("members") or []:
                if mb.normalize_fragment(m.get("text")) == norm:
                    out.append(g)
                    break
        return out

    def _rhyme_manual_link(self, first_word, second_word, group_id=None):
        """Ручная связь двух слов (раздел 17 ТЗ 16). source=manual."""
        if first_word is None or second_word is None or first_word == second_word:
            return None
        if not (0 <= first_word < len(self.words)
                and 0 <= second_word < len(self.words)):
            return None
        st = self._rhyme_structure or mb.split_text_structure(
            self.text.get("1.0", "end-1c"))
        words = st.get("words") or []
        a = words[first_word] if first_word < len(words) else None
        b = words[second_word] if second_word < len(words) else None
        if a is None or b is None:
            return None
        if a["char_start"] > b["char_start"]:
            a, b = b, a
        group = None
        if group_id:
            group = self.mb_base.get_rhyme_group(group_id) if self.mb_base else None
        if group is None:
            groups = self._rhyme_groups_active()
            group = groups[0] if groups else None
        rel = {
            "relation_id": "rel-manual-%d-%d" % (a["char_start"], b["char_start"]),
            "relation_type": "rhyme_pair",
            "group_id": (group or {}).get("group_id") or "manual",
            "group_name": (group or {}).get("name") or "Ручная связь",
            "category_id": (group or {}).get("category_id"),
            "left": {"text": a["text"], "line_index": a["line_index"],
                     "start": a["char_start"], "end": a["char_end"],
                     "word_index": a["word_index"]},
            "right": {"text": b["text"], "line_index": b["line_index"],
                      "start": b["char_start"], "end": b["char_end"],
                      "word_index": b["word_index"]},
            "same_stanza": a["stanza_index"] == b["stanza_index"],
            "line_distance": abs(b["line_index"] - a["line_index"]),
            "confidence": 1.0, "source": "manual", "active": True,
        }
        self.rhyme_manual.append(rel)
        self._rhyme_cache_key = None
        self._rhyme_analyze(force=True)
        self._rhyme_apply_tags()
        return rel

    def _rhyme_break_relation(self, relation_id):
        """Ручной разрыв автоматической связи (manual_exclusion).
        Не возвращается обычным повторным автоанализом."""
        rel = self._rhyme_relation_by_id(relation_id)
        if rel is None:
            return False
        if rel.get("source") == "manual":
            self.rhyme_manual = [r for r in self.rhyme_manual
                                 if r.get("relation_id") != relation_id]
        else:
            left, right = rel.get("left") or {}, rel.get("right") or {}
            self.rhyme_exclusions.append({
                "group_id": rel.get("group_id"),
                "left_text": left.get("text"),
                "right_text": right.get("text"),
                "left_line": int(left.get("line_index", -1)),
                "right_line": int(right.get("line_index", -1)),
                "source": "manual_exclusion",
            })
        self.rhyme_selected = None
        self._rhyme_cache_key = None
        self._rhyme_analyze(force=True)
        self._rhyme_apply_tags()
        return True

    def _rhyme_set_mode(self, mode):
        """Строгий / Обычный / Расширенный (раздел 10 ТЗ 16)."""
        if mode not in mb.RHYME_MODE_PARAMS:
            return
        self.rhyme_mode = mode
        self._rhyme_cache_key = None
        self._rhyme_analyze(force=True)
        self._rhyme_apply_tags()
        try:
            self._flash_status("Режим анализа рифм: %s"
                               % mb.RHYME_MODE_LABELS.get(mode, mode))
        except Exception:
            pass

    def _rhyme_mode_selected(self):
        """Выбор режима в комбобоксе окна."""
        label = ""
        try:
            label = self.var_rhyme_mode.get()
        except Exception:
            return
        for k, v in mb.RHYME_MODE_LABELS.items():
            if v == label:
                self._rhyme_set_mode(k)
                return

    def _rhyme_report_block(self):
        """Текст отчёта по рифмам (раздел 15 ТЗ 16)."""
        return mb.rhyme_report_text({
            "relations": self.rhyme_relations,
            "unpaired": self.rhyme_unpaired})

    def _rhyme_relation_from_report(self, word_index):
        """Клик по строке отчёта «рифма: a ↔ b» — выбрать связь."""
        rels = self._rhyme_relations_for_word(word_index)
        if not rels:
            return None
        return self._rhyme_click_word(word_index)

    # --- задача 14: фильтр просмотра разметки ---------------------------
    # ВАЖНО: фильтр влияет ТОЛЬКО на отображение. Он не меняет marks,
    # отчёт (по умолчанию) и сохранённые файлы разметки.

    def _segment_source(self, seg):
        """Источник метки сегмента: auto — все слова пришли из автоанализа."""
        if not getattr(self, "mark_meta", None):
            return SRC_MANUAL
        for i in seg.get("word_indexes") or []:
            for ci in seg.get("cats") or []:
                try:
                    if self._mark_source(i, ci) != SRC_AUTO:
                        return SRC_MANUAL
                except Exception:
                    return SRC_MANUAL
        return SRC_AUTO

    def _segment_as_fragment(self, seg):
        """Представление сегмента как фрагмента отчёта (для фильтра)."""
        cats = seg.get("cats") or []
        ids = []
        names = []
        pols = []
        for ci in cats:
            if 0 <= ci < len(self.cats):
                c = self.cats[ci]
                ids.append(str(c.get("id") or ""))
                names.append(c.get("name") or "?")
                p = mb.cat_polarity(c)
                if p not in pols:
                    pols.append(p)
        return {
            "text": seg.get("text") or "",
            "start": seg.get("start", 0), "end": seg.get("end", 0),
            "category_ids": ids, "category_names": names,
            "polarities": pols, "source": self._segment_source(seg),
            "multi": len(ids) > 1,
        }

    def _segment_matches_view(self, seg):
        flt = getattr(self, "view_filter", None) or {}
        if not flt or str(flt.get("mode") or mb.VIEW_FILTER_ALL) == mb.VIEW_FILTER_ALL:
            return True
        return mb.fragment_matches_filter(self._segment_as_fragment(seg), flt)

    def _refresh_view_cats(self):
        """Обновить выпадающий список категорий (по стабильному ID)."""
        combo = getattr(self, "view_cat_combo", None)
        if combo is None:
            return
        labels, ids = [], []
        for c in self.cats:
            labels.append(_category_label_with_polarity(c))
            ids.append(str(c.get("id") or c.get("name") or ""))
        self._view_cat_labels = labels
        self._view_cat_ids = ids
        try:
            combo.configure(values=labels)
        except Exception:
            pass

    def _view_filter_from_widgets(self):
        """Собрать фильтр из виджетов (по подписям/индексам)."""
        mode = mb.VIEW_FILTER_ALL
        combo = getattr(self, "view_filter_combo", None)
        if combo is not None:
            try:
                idx = combo.current()
                if 0 <= idx < len(mb.VIEW_FILTERS):
                    mode = mb.VIEW_FILTERS[idx]
            except Exception:
                mode = mb.VIEW_FILTER_ALL
        cat_ids = []
        ccombo = getattr(self, "view_cat_combo", None)
        if ccombo is not None and mode == mb.VIEW_FILTER_CATEGORY:
            try:
                idx = ccombo.current()
                ids = getattr(self, "_view_cat_ids", [])
                if 0 <= idx < len(ids):
                    cat_ids = [ids[idx]]
            except Exception:
                cat_ids = []
        vm = mb.VIEW_MODE_ALL
        mcombo = getattr(self, "view_mode_combo", None)
        if mcombo is not None:
            try:
                idx = mcombo.current()
                if 0 <= idx < len(mb.VIEW_MODES):
                    vm = mb.VIEW_MODES[idx]
            except Exception:
                vm = mb.VIEW_MODE_ALL
        return {"mode": mode, "category_ids": cat_ids, "polarities": []}, vm

    @perf_timed("ui.apply_view_filter")
    def _apply_view_filter(self, flt=None, mode=None):
        """Применить фильтр просмотра (только отображение)."""
        if flt is None or mode is None:
            wflt, wmode = self._view_filter_from_widgets()
            flt = flt if flt is not None else wflt
            mode = mode if mode is not None else wmode
        self.view_filter = dict(flt or {"mode": mb.VIEW_FILTER_ALL,
                                        "category_ids": [], "polarities": []})
        self.view_mode = mode or mb.VIEW_MODE_ALL
        try:
            self._render_marks()
        except Exception:
            pass
        self._update_view_legend()

    def _reset_view_filter(self):
        self.view_filter = {"mode": mb.VIEW_FILTER_ALL, "category_ids": [],
                            "polarities": []}
        self.view_mode = mb.VIEW_MODE_ALL
        for var, val in ((getattr(self, "var_view_filter", None),
                          mb.VIEW_FILTER_LABELS[mb.VIEW_FILTER_ALL]),
                         (getattr(self, "var_view_mode", None),
                          mb.VIEW_MODE_LABELS[mb.VIEW_MODE_ALL])):
            if var is not None:
                try:
                    var.set(val)
                except Exception:
                    pass
        try:
            self._render_marks()
        except Exception:
            pass
        self._update_view_legend()

    def _view_fragments(self):
        """Фрагменты текущего текста для фильтра/легенды (не изменяются)."""
        text = self.text.get("1.0", "end-1c")
        if not text.strip():
            return []
        try:
            facts = review_facts(text, self.words, self.marks, self.pairs,
                                 self.cats, meta=getattr(self, "mark_meta", None))
            return facts.get("fragments") or []
        except Exception:
            return []

    def _update_view_legend(self):
        lbl = getattr(self, "view_legend", None)
        if lbl is None:
            return
        flt = getattr(self, "view_filter", None) or {}
        mode = str(flt.get("mode") or mb.VIEW_FILTER_ALL)
        frags = self._view_fragments()
        self.view_matches = mb.filter_fragments(frags, flt, self.cats)
        try:
            if mode == mb.VIEW_FILTER_ALL and self.view_mode == mb.VIEW_MODE_ALL:
                txt = ("Текущий просмотр: Все маркеры · Все окраски   "
                       "🟢 положительные · 🔴 негативные · 🔵 нейтральные · "
                       "🟣 мультикатегорийный фрагмент")
            else:
                legend = mb.filter_stats_text(frags, flt, self.cats)
                txt = "%s\n%s" % (
                    mb.VIEW_MODE_LABELS.get(self.view_mode, ""), legend)
            lbl.configure(text=txt)
        except Exception:
            pass

    def _show_view_matches(self):
        """Окно «Показать список совпадений» (клик — прокрутка к фрагменту)."""
        frags = self._view_fragments()
        chosen = mb.filter_fragments(frags, getattr(self, "view_filter", {}),
                                     self.cats)
        self.view_matches = chosen
        win = getattr(self, "view_matches_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except Exception:
            pass
        win = tk.Toplevel(self.root)
        win.title("Совпадения по фильтру")
        win.geometry("620x420")
        self.view_matches_win = win
        tk.Label(win, text="Совпадения (клик — прокрутить текст к фрагменту):",
                 anchor="w").pack(fill="x", padx=6, pady=4)
        lb = tk.Listbox(win, exportselection=False)
        lb.pack(fill="both", expand=True, padx=6, pady=4)
        lines = mb.matches_list_text(frags, getattr(self, "view_filter", {}),
                                     self.cats)
        for ln in lines:
            lb.insert("end", ln)
        self._view_matches_lines = lines
        # индексы строк списка -> фрагмент (для прокрутки)
        self._view_matches_rowmap = []
        for fr in chosen:
            for _ in range(5):
                self._view_matches_rowmap.append(fr)
        lb.bind("<Button-1>", self._view_match_jump)
        self._view_matches_lb = lb
        tk.Button(win, text="Закрыть", command=win.destroy).pack(pady=4)

    def _view_match_jump(self, event=None):
        lb = getattr(self, "_view_matches_lb", None)
        if lb is None and event is not None:
            lb = event.widget
        if lb is None:
            return
        try:
            pos = lb.nearest(event.y)
        except Exception:
            return
        rowmap = getattr(self, "_view_matches_rowmap", [])
        if not (0 <= pos < len(rowmap)):
            return
        fr = rowmap[pos]
        start = int(fr.get("start") or 0)
        try:
            idx = self._to_linecol(start)
            self.text.mark_set("insert", idx)
            self.text.see(idx)
        except Exception:
            pass

    @perf_timed("ui.refresh_report")
    def _refresh_report(self):
        self.report.delete(0, "end")
        self.report_items = []
        self.report_labels = []
        items = []
        groups = marked_groups(
            self.text.get("1.0", "end-1c"),
            self.words,
            self.spans,
            self.marks,
            self.cats,
        )
        for group in groups:
            ci = group["cat"]
            cname = self.cats[ci]["name"] if ci < len(self.cats) else "?"
            # ключ записи: (первое слово, категория, все слова диапазона) —
            # удаление из отчёта снимает ЭТУ категорию со ВСЕГО фрагмента
            # Индикатор источника: «· авто» — все слова диапазона пришли
            # из автоанализа (ручная метка сильнее авто).
            src_auto = bool(group["word_indexes"]) and all(
                self._mark_source(i, ci) == SRC_AUTO
                for i in group["word_indexes"])
            items.append((
                "mark",
                (group["i0"], ci, list(group["word_indexes"])),
                "%s: %s%s" % (cname, group["text"],
                              " · авто" if src_auto else ""),
            ))
        for a, b in self.pairs:
            wa = self.words[a] if a < len(self.words) else "?"
            wb = self.words[b] if b < len(self.words) else "?"
            items.append(("pair", (a, b), "пара: %s — %s" % (wa, wb)))
        # задача 16: подтверждённые рифмовочные пары и отдельные совпадения
        # групп — РАЗДЕЛЬНО (одиночное слово не показывается как пара)
        for rel in getattr(self, "rhyme_relations", []) or []:
            left, right = rel.get("left") or {}, rel.get("right") or {}
            label = "рифма: %s ↔ %s (%s, %d%%)" % (
                left.get("text", ""), right.get("text", ""),
                rel.get("group_name") or "",
                round(float(rel.get("confidence") or 0) * 100))
            items.append(("rhyme", (int(left.get("word_index", 0)),
                                    rel.get("relation_id")), label))
        for u in getattr(self, "rhyme_unpaired", []) or []:
            items.append(("rhyme_unpaired", (int(u.get("word_index", 0)),
                                             u.get("group_id")),
                          "группа без пары: %s (%s)"
                          % (u.get("text", ""), u.get("group_name") or "")))
        for kind, key, label in items:
            self.report.insert("end", label)
            self.report_items.append((kind, key))
            self.report_labels.append(label)
        self._refresh_review_view()
        self._update_queue_label()
        try:
            self._update_view_legend()
        except Exception:
            pass

    def _report_index(self, event):
        try:
            pos = self.report.nearest(event.y)
            if 0 <= pos < len(self.report_items):
                return pos
        except Exception:
            pass
        return None

    def _report_jump(self, event):
        pos = self._report_index(event)
        if pos is None:
            return
        kind, key = self.report_items[pos]
        if kind in ("rhyme", "rhyme_unpaired"):
            # клик по строке рифмы — выбрать связь и подсветить пару
            try:
                self._rhyme_click_word(int(key[0]))
            except Exception:
                pass
            return
        i = key[0] if kind == "mark" else key[0]
        if i < len(self.spans):
            s, e = self.spans[i]
            self.text.mark_set("insert", self._to_linecol(s))
            self.text.see(self._to_linecol(s))

    def _report_del_word(self, key):
        """Удаление записи отчёта: для метки — снять ЕЁ категорию со всех
        слов фрагмента (остальные категории слов сохраняются), для пары —
        убрать пару. Возвращает затронутые слова."""
        touched = []
        if isinstance(key, tuple) and len(key) == 3:
            i0, ci, widxs = key
            # ручное снятие автоматической метки -> локальное исключение
            # этого текста (база маркеров не меняется)
            self._record_auto_exclusion(widxs, ci)
            for i in widxs:
                if i in self.marks:
                    remove_mark(self.marks, i, ci)
                    self._drop_mark_meta(i, ci)
                    touched.append(i)
        elif isinstance(key, int):
            # старый формат ключа (индекс слова) — совместимость
            if key in self.marks:
                for ci in mark_cats(self.marks, key):
                    self._record_auto_exclusion([key], ci)
                remove_mark(self.marks, key, None)
                self._drop_mark_meta(key)
                touched.append(key)
        if touched:
            self.pairs = [pr for pr in self.pairs
                          if not (pr[0] in touched or pr[1] in touched)]
        return touched

    def _report_del(self, event):
        pos = self._report_index(event)
        if pos is None:
            return
        kind, key = self.report_items[pos]
        if kind == "rhyme":
            # ручной разрыв рифмовочной связи (manual_exclusion)
            self._rhyme_break_relation(key[1])
            self._refresh_report()
            return "break"
        if kind == "rhyme_unpaired":
            return "break"
        self._push_undo()
        if kind == "mark":
            self._report_del_word(key)
        else:
            if key in self.pairs:
                self.pairs.remove(key)
        self._render_marks()
        self._refresh_report()
        return "break"

    def _clear_selected_report(self):
        pos = self.report.curselection()
        if not pos:
            return
        kind, key = self.report_items[pos[0]]
        self._push_undo()
        if kind == "mark":
            self._report_del_word(key)
        else:
            if key in self.pairs:
                self.pairs.remove(key)
        self._render_marks()
        self._refresh_report()

    # --- сохранение и вердикты -------------------------------------------

    def _save_marks(self):
        if not self.words:
            return
        if self.current_path is None:
            verdict = "на разбор"
            folder = VERDICT_DIRS[verdict]
            folder.mkdir(parents=True, exist_ok=True)
            name = unique_name(folder, "вставка_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
            target = folder / name
            target.write_text(self.text.get("1.0", "end-1c"), encoding="utf-8")
            self.current_path = target
            self.current_verdict = verdict
            upsert_label(name, verdict)
            self._collect_phrases()
            self._mb_after_markup_saved()
            save_marks(name, self.marks, self.pairs,
                       mark_meta=self.mark_meta,
                       auto_exclusions=self.auto_exclusions)
            self._flash_status("Сохранено: %s → %s" % (name, verdict))
            self._mark_saved()
            self._note_saved_status(name)
            self._update_counters()
            return
        name = self.current_path.name
        if self.current_verdict is None:
            verdict = "на разбор"
            target_dir = VERDICT_DIRS[verdict]
            target_dir.mkdir(parents=True, exist_ok=True)
            new_name = unique_name(target_dir, name)
            shutil.move(str(self.current_path), str(target_dir / new_name))
            name = new_name
            self.current_path = target_dir / new_name
            self.current_verdict = verdict
            upsert_label(name, verdict)
        self._collect_phrases()
        self._mb_after_markup_saved()
        save_marks(name, self.marks, self.pairs,
                       mark_meta=self.mark_meta,
                       auto_exclusions=self.auto_exclusions)
        self._flash_status("Разметка сохранена: %s" % name)
        self._mark_saved()
        self._note_saved_status(name)
        self._update_queue_label()

    def _note_saved_status(self, name):
        """Статус при сохранении разметки (задача 13.3): reviewed остаётся,
        иначе при наличии меток — in_progress; дата последнего сохранения
        пишется в метаданные произведения."""
        if not name:
            return
        cur = mb.get_product_status(name, self._statuses_store())
        st = mb.STATUS_REVIEWED if cur == mb.STATUS_REVIEWED else (
            mb.STATUS_IN_PROGRESS if self.marks else cur)
        self._set_status(name, st, last_saved=self._now_str(),
                         marks_count=len(self.marks))

    def _collect_phrases(self):
        if not self.marks:
            return
        idxs = sorted(self.marks)
        groups = []
        cur = [idxs[0]]
        for i in idxs[1:]:
            if i == cur[-1] + 1:
                cur.append(i)
            else:
                groups.append(cur)
                cur = [i]
        groups.append(cur)
        changed = False
        for g in groups:
            phrase = " ".join(self.words[i] for i in g if i < len(self.words)).strip()
            if phrase and phrase not in self.library:
                self.library.append(phrase)
                changed = True
        if changed:
            save_library(self.library)
            self._refresh_lib_list()
            self._refresh_phrase_list()

    def _set_verdict(self, verdict, text=None):
        if text is None:
            text = self.text.get("1.0", "end-1c")
        if not text.strip():
            self._flash_status("нет текста — вердикт не к чему")
            return
        if self.current_path is not None:
            # Есть открытый файл (очередь/база): переносим ЕГО, без копии-дубля.
            old = self.current_path
            old_verdict = self.current_verdict
            try:
                if old_verdict == verdict and (LABELED_DIR / verdict) in old.parents:
                    # Повторный вердикт для того же текста — перезаписываем,
                    # не дублируем.
                    old.write_text(text, encoding="utf-8")
                else:
                    new_name = unique_name(VERDICT_DIRS[verdict], old.name)
                    target = VERDICT_DIRS[verdict] / new_name
                    shutil.move(str(old), str(target))
                    target.write_text(text, encoding="utf-8")
                    drop_label(old.name)
                    upsert_label(new_name, verdict)
                    old_marks = load_marks(old.name)
                    if old_marks[0] or old_marks[1]:
                        save_marks(new_name, old_marks[0], old_marks[1])
                    self.current_path = target
                    self.current_verdict = verdict
            except Exception as exc:
                messagebox.showerror("Вердикт", str(exc), parent=self.root)
                return
        else:
            # Вставленный текст без файла — пишем в базу как новую запись.
            self._write_to_base(text, verdict)
        self.text.delete("1.0", "end")
        self.words, self.spans = [], []
        self.marks, self.pairs = {}, []
        self.current_path = None
        self.current_verdict = None
        self._render_marks()
        self._refresh_report()
        self._update_counters()
        self._refresh_base_if_open()
        self._flash_status("→ %s: сохранено в базу" % verdict)

    def _write_to_base(self, text, verdict):
        folder = VERDICT_DIRS[verdict]
        folder.mkdir(parents=True, exist_ok=True)
        # Имя сначала согласуем с unique_name, и В ЭТО ЖЕ имя пишем метку —
        # иначе при совпадении имён в labels.csv попадало несуществующее имя.
        name = unique_name(folder, "вставка_%s.txt" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
        (folder / name).write_text(text, encoding="utf-8")
        upsert_label(name, verdict)
        return name

    def _clip_to_base(self, verdict):
        if self.clip_pending is None:
            return
        self._write_to_base(self.clip_pending, verdict)
        self.clip_pending = None
        self._close_clip_popup()
        self._update_counters()
        self._refresh_base_if_open()

    def _clip_to_editor(self):
        if self.clip_pending is None:
            return
        self._load_text(self.clip_pending, None)
        self.clip_pending = None
        self._close_clip_popup()
        self.root.lift()
        self.root.focus_force()

    def _close_clip_popup(self):
        if self.clip_popup is not None:
            try:
                self.clip_popup.destroy()
            except Exception:
                pass
            self.clip_popup = None

    # --- буфер обмена ------------------------------------------------------

    def _clip_loop(self):
        if self.opt_clip.get():
            try:
                clip = self.root.clipboard_get()
            except Exception:
                clip = ""
            if clip and clip != self.last_clip:
                self.last_clip = clip
                if not is_path_like(clip):
                    self._show_clip_popup(clip)
        self._clip_after = self.root.after(700, self._clip_loop)

    def _manual_clip(self):
        try:
            clip = self.root.clipboard_get()
        except Exception:
            clip = ""
        if not clip.strip():
            messagebox.showinfo("↯ буфер", "Буфер пуст.", parent=self.root)
            return
        self._show_clip_popup(clip, force=True)

    def _show_clip_popup(self, text, force=False):
        if not force and is_path_like(text):
            return
        if self.clip_popup is not None:
            self.clip_pending = text
            try:
                self.clip_popup.preview.delete("1.0", "end")
                self.clip_popup.preview.insert("1.0", text[:600])
            except Exception:
                self.clip_popup = None
            if self.clip_popup is None:
                self._make_clip_popup(text)
            return
        self.clip_pending = text
        self._make_clip_popup(text)

    def _make_clip_popup(self, text):
        win = tk.Toplevel(self.root)
        win.title("Новый текст в буфере")
        win.geometry("620x340")
        activate_window(win, self.root)
        tk.Label(win, text="Новый текст в буфере — куда?", font=("TkDefaultFont", 11, "bold")).pack(anchor="w", padx=8, pady=6)
        preview = tk.Text(win, height=10, wrap="word", font=("Consolas", 10))
        preview.pack(fill="both", expand=True, padx=8)
        preview.insert("1.0", text[:600])
        win.preview = preview
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=8)
        for v in VERDICTS:
            tk.Button(row, text=v, bg=VERDICT_COLORS[v],
                      command=lambda vv=v: self._clip_to_base(vv)).pack(side="left", padx=3)
        tk.Button(row, text="Разметить сейчас", command=self._clip_to_editor).pack(side="left", padx=8)
        tk.Button(row, text="Игнор (Esc)", command=self._close_clip_popup).pack(side="left", padx=3)
        win.bind("<Escape>", lambda e: self._close_clip_popup())
        self.clip_popup = win

    # --- счётчики и База ---------------------------------------------------

    def _count_dir(self, verdict):
        d = VERDICT_DIRS[verdict]
        return len(list(d.glob("*.txt"))) if d.exists() else 0

    def _update_counters(self):
        counts = {v: self._count_dir(v) for v in VERDICTS}
        for v in VERDICTS:
            self.verdict_btns[v].config(text=v)
            self.verdict_counts[v].config(text="%d %s" % (counts[v], v))
        n = counts["на разбор"]
        if n > 0:
            self.base_btn.config(text="База [%d]" % n, bg=VERDICT_COLORS["на разбор"])
        else:
            self.base_btn.config(text="База", bg=accent_color(self.var_warmth.get()))
        self._update_queue_label()
        try:
            self._update_review_banner()
            self._update_work_queue_panel()
            self._update_nav_ui()
        except Exception:
            pass

    def _counter_loop(self):
        self._update_counters()
        self._counter_after = self.root.after(1000, self._counter_loop)

    def _base_alive(self):
        """Окно «База» живо? После destroy() winfo_exists() бросает TclError —
        гасим его и считаем окно закрытым."""
        if self.base_win is None:
            return False
        try:
            return bool(self.base_win.winfo_exists())
        except Exception:
            self.base_win = None
            return False

    def _refresh_base_if_open(self):
        if self._base_alive():
            self._base_fill_list()

    @perf_timed("ui.open_base")
    def _open_base(self):
        if self._base_alive():
            activate_window(self.base_win, self.root)
            self._base_fill_list()
            self._reports_fill()
            try:
                self._mb_refresh_all()
                self._data_refresh()
                self._sync_check_on_base_open()
                try:
                    self._mb_cat_sync_notify()
                except Exception:
                    pass
                try:
                    self._mb_cat_light_scan()
                except Exception:
                    pass
            except Exception:
                pass
            return
        self.base_win = None
        win = tk.Toplevel(self.root)
        win.title("База — вердикты и файлы")
        win.geometry("1020x700")
        self.base_win = win
        activate_window(win, self.root)

        self.base_nb = ttk.Notebook(win)
        self.base_nb.pack(fill="both", expand=True, padx=4, pady=4)
        add_tooltip(self.base_nb, "Вкладки окна «База»: «Датасеты» — источники "
                                  "текстов, «База маркеров» — категории и "
                                  "фрагменты, «Файлы» — поиск и вердикты, "
                                  "«Отчёты» — сохранённые рецензии.")
        datasets_tab = tk.Frame(self.base_nb)
        self.base_nb.add(datasets_tab, text="Датасеты")
        markers_tab = tk.Frame(self.base_nb)
        self.base_nb.add(markers_tab, text="База маркеров")
        files_tab = tk.Frame(self.base_nb)
        self.base_nb.add(files_tab, text="Файлы")
        reports_tab = tk.Frame(self.base_nb)
        self.base_nb.add(reports_tab, text="Отчёты")
        data_tab = tk.Frame(self.base_nb)
        self.base_nb.add(data_tab, text="Данные")
        try:
            self._build_tab_datasets(datasets_tab)
            self._build_tab_data(data_tab)
            self._build_tab_markers(markers_tab)
            self._mb_fill_datasets()
            self._mb_fill_base_box()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._data_refresh()
        except Exception as exc:
            if not getattr(self, "_mb_init_error", None):
                self._mb_init_error = "вкладки Базы: %s" % exc
        try:
            self._sync_check_on_base_open()
        except Exception:
            pass
        try:
            self._mb_cat_sync_notify()
        except Exception:
            pass
        try:
            self._mb_cat_light_scan()
        except Exception:
            pass

        # --- строка поиска (подстрока в тексте файла, регистронезависимо)
        srow = tk.Frame(files_tab)
        srow.pack(fill="x", padx=6, pady=4)
        tk.Label(srow, text="Поиск по тексту:").pack(side="left")
        if self.base_search_var is None:
            self.base_search_var = tk.StringVar(value="")
        self.base_search_entry = tk.Entry(srow, textvariable=self.base_search_var, width=30)
        self.base_search_entry.pack(side="left", padx=4)
        set_placeholder(self.base_search_entry,
                        "Поиск по словам, фразам, категориям и произведениям")
        add_tooltip(self.base_search_entry,
                    "Найдите слово, фразу, категорию, произведение или источник.")
        self.base_search_entry.bind("<Return>", lambda e: self._base_fill_list())
        b_bfind = tk.Button(srow, text="Найти", command=self._base_fill_list)
        b_bfind.pack(side="left", padx=2)
        add_tooltip(b_bfind, "Найти подстроку в текстах файлов (без учёта регистра).")
        b_breset = tk.Button(srow, text="Сброс", command=self._base_search_reset)
        b_breset.pack(side="left", padx=2)
        add_tooltip(b_breset, "Очистить поиск и показать все файлы.")
        self.base_search_info = tk.Label(srow, text="")
        self.base_search_info.pack(side="left", padx=8)

        row = tk.Frame(files_tab)
        row.pack(fill="x", padx=6, pady=2)
        self.base_filter = tk.StringVar(value="все")
        for v in ["все"] + VERDICTS:
            tk.Radiobutton(row, text=v, value=v, variable=self.base_filter,
                           command=self._base_fill_list).pack(side="left", padx=4)
        self.base_counts = tk.Label(row, text="")
        self.base_counts.pack(side="right")

        cols = tk.Frame(files_tab)
        cols.pack(fill="both", expand=True, padx=6)
        self.base_list = tk.Listbox(cols, width=36, exportselection=False,
                                    font=self._list_font())
        self.base_list.pack(side="left", fill="y")
        self.base_list.bind("<<ListboxSelect>>", lambda e: self._base_show())
        self.base_text = tk.Text(cols, wrap="word", font=self._text_font())
        self.base_text.pack(side="left", fill="both", expand=True, padx=6)

        bot = tk.Frame(files_tab)
        bot.pack(fill="x", padx=6, pady=(4, 2))
        tk.Button(bot, text="Сохранить правку", command=self._base_save_edit).pack(side="left", padx=2)
        tk.Button(bot, text="Открыть в редакторе", command=self._base_open_editor).pack(side="left", padx=2)
        for v in VERDICTS:
            tk.Button(bot, text="→ %s" % v, bg=VERDICT_COLORS[v],
                      command=lambda vv=v: self._base_move(vv)).pack(side="left", padx=2)
        tk.Label(bot, text="свой:").pack(side="left", padx=(8, 2))
        self.base_custom_var = tk.StringVar(value="")
        self.base_custom_box = ttk.Combobox(bot, textvariable=self.base_custom_var,
                                            values=self._verdict_choices(), width=14)
        self.base_custom_box.pack(side="left")
        tk.Button(bot, text="→ свой", command=self._base_custom_verdict).pack(side="left", padx=2)

        bot2 = tk.Frame(files_tab)
        bot2.pack(fill="x", padx=6, pady=(0, 4))
        tk.Button(bot2, text="Импорт папки…", command=self._import_folder).pack(side="left", padx=2)
        tk.Button(bot2, text="Подключить датасет…", command=self._import_dataset).pack(side="left", padx=2)
        tk.Button(bot2, text="Удалить", command=self._base_delete).pack(side="right", padx=2)

        # --- Блок «Статистика произведений» (задача 13.3)
        self.base_row_info = tk.Label(files_tab, text="", anchor="w",
                                      fg="#555555", justify="left")
        self.base_row_info.pack(fill="x", padx=6)
        add_tooltip(self.base_row_info,
                    "Подсказка строки: название, путь, статус, вердикт, "
                    "источник, количество меток, дата сохранения, совпадения "
                    "автоанализа.")
        self.base_list.bind("<Motion>", self._base_row_motion, add="+")
        add_tooltip(self.base_list,
                    "Список произведений: «🔴 На разбор / 🟡 Разбирался / "
                    "🟢 Разобран / ⚪ Не просмотрен» + имя файла. Клик "
                    "открывает текст.")

        stats_row = tk.Frame(files_tab)
        stats_row.pack(fill="x", padx=6, pady=(2, 4))
        self.base_stats_label = tk.Label(stats_row, text="", anchor="w",
                                         justify="left")
        self.base_stats_label.pack(side="left")
        add_tooltip(self.base_stats_label,
                    "Статистика произведений по активному датасету и "
                    "включённым источникам.")
        self.base_stats_btn = tk.Button(stats_row, text="Обновить статистику",
                                        command=self._base_update_stats)
        self.base_stats_btn.pack(side="right")
        add_tooltip(self.base_stats_btn,
                    "Пересчитать количество произведений и очередь «На разбор» "
                    "по активному датасету и включённым источникам.")

        # --- вкладка «Отчёты»
        rrow = tk.Frame(reports_tab)
        rrow.pack(fill="both", expand=True, padx=6, pady=4)
        self.base_reports_list = tk.Listbox(rrow, width=38, exportselection=False,
                                            font=self._list_font())
        self.base_reports_list.pack(side="left", fill="y")
        self.base_reports_list.bind("<<ListboxSelect>>", lambda e: self._reports_show())
        add_tooltip(self.base_reports_list,
                    "Сохранённые рецензии из data/reports (блок статистики отчёта).")
        self.base_report_view = tk.Text(rrow, wrap="word", font=self._text_font())
        self.base_report_view.pack(side="left", fill="both", expand=True, padx=6)
        add_tooltip(self.base_report_view,
                    "Просмотр сохранённой рецензии (блок категорий и цитат).")
        rbot = tk.Frame(reports_tab)
        rbot.pack(fill="x", padx=6, pady=(0, 4))
        b_copy = tk.Button(rbot, text="Копировать в буфер", command=self._reports_copy)
        b_copy.pack(side="left", padx=2)
        add_tooltip(b_copy, "Копировать в буфер — скопировать выбранную рецензию.")
        b_again = tk.Button(rbot, text="Экспорт заново…", command=self._reports_export_again)
        b_again.pack(side="left", padx=2)
        add_tooltip(b_again, "Экспорт заново — сохранить рецензию в новый файл .txt.")
        b_pdf = tk.Button(rbot, text="Экспорт PDF", command=self._reports_pdf_export)
        b_pdf.pack(side="left", padx=2)
        add_tooltip(b_pdf, "PDF — создать печатную версию выбранного отчёта.")
        b_del = tk.Button(rbot, text="Удалить отчёт", command=self._reports_delete)
        b_del.pack(side="right", padx=2)
        add_tooltip(b_del, "Удалить отчёт — убрать рецензию из data/reports.")
        self.base_reports_pdf_btn = b_pdf

        self._base_fill_list()
        self._reports_fill()
        self._apply_widget_theme()

    # --- поиск в Базе ------------------------------------------------------

    def _base_search_reset(self):
        if self.base_search_var is not None:
            self.base_search_var.set("")
        self._base_fill_list()

    def _base_read_cached(self, path):
        """Читает текст файла с кэшем по mtime (поиск не перечитывает одно и то же)."""
        try:
            mtime = path.stat().st_mtime
        except Exception:
            return ""
        key = str(path)
        hit = self._base_text_cache.get(key)
        if hit is not None and hit[0] == mtime:
            return hit[1]
        try:
            text = read_text_file(path)
        except Exception:
            text = ""
        self._base_text_cache[key] = (mtime, text)
        return text

    def _base_files(self):
        flt = self.base_filter.get() if hasattr(self, "base_filter") else "все"
        query = ""
        if self.base_search_var is not None:
            query = self.base_search_var.get().strip().casefold()
        out = []
        reg = load_labels()
        for v in VERDICTS:
            if flt not in ("все", v):
                continue
            d = VERDICT_DIRS[v]
            if d.exists():
                for f in sorted(d.glob("*.txt")):
                    # сначала вердикт (радио), потом поиск по подстроке текста
                    if query and query not in self._base_read_cached(f).casefold():
                        continue
                    out.append((v, f, reg.get(f.name, v)))
        return out

    def _base_fill_list(self):
        self.base_list.delete(0, "end")
        self.base_entries = self._base_files()
        custom = load_custom_verdicts()
        store = self._statuses_store()
        for v, f, ver in self.base_entries:
            prefix = custom.get(f.name) or ver
            # Индикатор статуса: «🔴 На разбор      song_01.txt» (иконка +
            # текст, не только цвет — задача 13.3)
            line = mb.row_label(f.name, prefix, store)
            if custom.get(f.name):
                line = "%s  [%s]" % (line, custom[f.name])
            self.base_list.insert("end", line)
        counts = {v: self._count_dir(v) for v in VERDICTS}
        self.base_counts.config(text="ИИ: %d  человек: %d  на разбор: %d  пропуск: %d" % (
            counts["ИИ"], counts["человек"], counts["на разбор"], counts["пропуск"]))
        try:
            query = self.base_search_var.get().strip() if self.base_search_var is not None else ""
            self.base_search_info.config(text=("найдено: %d" % len(self.base_entries)) if query else "")
        except Exception:
            pass
        try:
            self._base_update_stats()
        except Exception:
            pass

    # --- статистика произведений (задача 13.3) -----------------------------

    def _base_product_stats(self, filter_verdict=None):
        """Пересчёт статистики произведений: активный датасет (включённые
        источники) + папки вердиктов; дубликаты не удваиваются."""
        products = mb.collect_products(self.mb_dataset, VERDICT_DIRS)
        if filter_verdict and filter_verdict != "все":
            products = [p for p in products
                        if (p.get("verdict") or "") == filter_verdict]
        return mb.product_stats(products, self._statuses_store())

    def _base_update_stats(self):
        """Кнопка «Обновить статистику» и автообновление блока."""
        flt = "все"
        try:
            if getattr(self, "base_filter", None) is not None:
                flt = self.base_filter.get()
        except Exception:
            flt = "все"
        stats = self._base_product_stats(flt)
        self.base_stats_data = stats
        lbl = getattr(self, "base_stats_label", None)
        if lbl is not None:
            try:
                lbl.config(text=mb.product_stats_text(stats))
            except Exception:
                pass
        return stats

    def _base_row_motion(self, event=None):
        """Наведение на строку списка: подробная подсказка (tooltip) строки."""
        info = getattr(self, "base_row_info", None)
        if info is None:
            return
        try:
            idx = self.base_list.nearest(event.y) if event is not None else -1
            if idx is None or idx < 0 or idx >= len(self.base_entries):
                return
            v, f, ver = self.base_entries[idx]
            item = self._product_info(f, v, ver)
            info.config(text=mb.row_tooltip_text(item, self._statuses_store())
                        .replace("\n", " · "))
        except Exception:
            pass

    def _product_info(self, path, verdict=None, label=None):
        """Данные произведения для подсказки строки списка."""
        path = Path(path)
        name = path.name
        verdict = label if label is not None else verdict
        marks = load_marks(name)
        extras = load_marks_extras(name)
        auto = sum(1 for v in (extras.get("mark_meta") or {}).values()
                   if (v or {}).get("source") == SRC_AUTO)
        store = self._statuses_store()
        rec = mb.statuses_items(store).get(name) or {}
        return {"name": name, "title": name, "path": str(path),
                "verdict": verdict or "",
                "source_name": self._product_source_name(path),
                "marks_count": len(marks[0]) + len(marks[1]),
                "auto_matches": auto,
                "last_saved": (rec.get("last_saved") or rec.get("updated_at")
                               or "")}

    def _product_source_name(self, path):
        try:
            p = Path(path)
            for parent in p.parents:
                if parent.parent == LABELED_DIR:
                    return "База вердиктов (%s)" % parent.name
                if parent == QUEUE_DIR:
                    return "Очередь data/texts"
            return p.parent.name or "—"
        except Exception:
            return "—"

    # --- окно пакетного разбора (задача 13.3) ------------------------------

    def _batch_sources(self):
        """Источники для выбора: активный датасет (включённые), папки
        вердиктов станка, очередь data/texts."""
        out = [{"id": "__all__", "name": "Все источники", "items": None}]
        ds = getattr(self, "mb_dataset", None)
        if ds is not None:
            try:
                for src in ds.sources():
                    if not src.get("enabled", True):
                        continue
                    out.append({"id": "src:" + str(src.get("id")),
                                "name": "Датасет: %s" % (src.get("name") or "?"),
                                "source_id": src.get("id")})
            except Exception:
                pass
        for v in VERDICTS:
            d = VERDICT_DIRS.get(v)
            if d is not None and Path(d).is_dir():
                out.append({"id": "labeled:" + v,
                            "name": "База вердиктов: %s" % v,
                            "labeled": v})
        if QUEUE_DIR.is_dir():
            out.append({"id": "queue", "name": "Очередь data/texts",
                        "queue": True})
        return out

    def _batch_collect(self, source_id="__all__", flt=mb.BATCH_FILTER_ALL):
        """Собрать произведения для пакетного разбора по источнику и фильтру."""
        ds = getattr(self, "mb_dataset", None)
        items = []
        if source_id in ("__all__", None):
            items = mb.collect_products(ds, VERDICT_DIRS)
            if QUEUE_DIR.is_dir():
                seen = {str(Path(it["path"]).resolve()) for it in items}
                for p in sorted(QUEUE_DIR.glob("*.txt")):
                    if str(p.resolve()) in seen:
                        continue
                    items.append({"name": p.name, "path": p,
                                  "verdict": "на разбор",
                                  "source_name": "Очередь data/texts"})
        elif source_id.startswith("src:"):
            sid = source_id[4:]
            if ds is not None:
                for t in ds.texts(source_ids=[sid]):
                    p = Path(t.get("path"))
                    items.append({"name": t.get("file") or p.name, "path": p,
                                  "verdict": t.get("verdict") or "на разбор",
                                  "source_name": t.get("source_name") or ""})
        elif source_id.startswith("labeled:"):
            v = source_id[8:]
            d = VERDICT_DIRS.get(v)
            if d is not None and Path(d).is_dir():
                for p in sorted(Path(d).glob("*.txt")):
                    items.append({"name": p.name, "path": p, "verdict": v,
                                  "source_name": "База вердиктов"})
        elif source_id == "queue":
            for p in sorted(QUEUE_DIR.glob("*.txt")):
                items.append({"name": p.name, "path": p, "verdict": "на разбор",
                              "source_name": "Очередь data/texts"})
        return mb.batch_filter_items(items, flt, self._statuses_store(),
                                     marked_file_names())

    def _open_batch_window(self):
        """Окно «Пакетный разбор»: выбор источника, фильтра, нескольких
        файлов; кнопка «Открыть в редакторе» открывает первый выбранный."""
        if self.batch_win is not None:
            try:
                if self.batch_win.winfo_exists():
                    activate_window(self.batch_win, self.root)
                    self._batch_fill()
                    return
            except Exception:
                self.batch_win = None
        win = tk.Toplevel(self.root)
        win.title("Пакетный разбор текстов")
        win.geometry("720x560")
        self.batch_win = win
        activate_window(win, self.root)

        top = tk.Frame(win)
        top.pack(fill="x", padx=8, pady=(8, 2))
        tk.Label(top, text="Источник:").pack(side="left")
        self.batch_source_var = tk.StringVar(value="__all__")
        srcs = self._batch_sources()
        self._batch_source_map = {s["id"]: s["name"] for s in srcs}
        cb = ttk.Combobox(top, textvariable=self.batch_source_var,
                          values=[s["name"] for s in srcs], width=34,
                          state="readonly")
        cb.pack(side="left", padx=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._batch_fill())
        add_tooltip(cb, "Выберите источник текстов: датасет, папку вердиктов, "
                        "очередь data/texts или все источники.")

        frow = tk.Frame(win)
        frow.pack(fill="x", padx=8, pady=2)
        tk.Label(frow, text="Фильтр:").pack(side="left")
        self.batch_filter_var = tk.StringVar(value=mb.BATCH_FILTER_ALL)
        for val in mb.BATCH_FILTERS:
            rb = tk.Radiobutton(frow, text=mb.BATCH_FILTER_LABELS[val],
                                value=val, variable=self.batch_filter_var,
                                command=self._batch_fill)
            rb.pack(side="left", padx=3)
            add_tooltip(rb, "Фильтр списка: %s."
                        % mb.BATCH_FILTER_LABELS[val])

        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=2)
        tk.Button(row, text="Выбрать файлы…",
                  command=self._batch_choose_files).pack(side="left")
        tk.Button(row, text="Выбрать папку…",
                  command=self._batch_choose_folder).pack(side="left", padx=4)
        self.batch_counts_label = tk.Label(row, text="")
        self.batch_counts_label.pack(side="left", padx=8)

        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        self.batch_list = tk.Listbox(body, selectmode="extended",
                                     exportselection=False,
                                     font=self._list_font())
        self.batch_list.pack(side="left", fill="both", expand=True)
        ysb = tk.Scrollbar(body, orient="vertical",
                           command=self.batch_list.yview)
        ysb.pack(side="right", fill="y")
        self.batch_list.configure(yscrollcommand=ysb.set)
        add_tooltip(self.batch_list,
                    "Список произведений: «🔴 На разбор / 🟡 Разбирался / "
                    "🟢 Разобран / ⚪ Не просмотрен» + имя файла. "
                    "Ctrl/Shift — выбрать несколько.")
        self.batch_list.bind("<Double-Button-1>",
                             lambda e: self._batch_open_selected())

        bot = tk.Frame(win)
        bot.pack(fill="x", padx=8, pady=(2, 8))
        self.batch_open_btn = tk.Button(bot, text="Открыть в редакторе",
                                        command=self._batch_open_selected)
        self.batch_open_btn.pack(side="left")
        add_tooltip(self.batch_open_btn,
                    "Открыть первый выбранный текст в основном редакторе и "
                    "запустить пакетный переход по списку.")
        tk.Button(bot, text="Закрыть",
                  command=self._close_batch_window).pack(side="right")
        self._batch_fill()

    def _close_batch_window(self):
        try:
            if self.batch_win is not None and self.batch_win.winfo_exists():
                self.batch_win.destroy()
        except Exception:
            pass
        self.batch_win = None

    def _batch_fill(self):
        """Заполнить список пакетного разбора по источнику и фильтру."""
        if self.batch_list is None:
            return
        try:
            if not self.batch_list.winfo_exists():
                return
        except Exception:
            return
        src_name = ""
        try:
            src_name = self._batch_source_map.get(
                self.batch_source_var.get(), "")
        except Exception:
            pass
        source_id = "__all__"
        for sid, nm in getattr(self, "_batch_source_map", {}).items():
            if nm == src_name:
                source_id = sid
                break
        flt = self.batch_filter_var.get() if self.batch_filter_var else mb.BATCH_FILTER_ALL
        self.batch_entries = self._batch_collect(source_id, flt)
        self.batch_list.delete(0, "end")
        store = self._statuses_store()
        for it in self.batch_entries:
            try:
                exists = Path(it.get("path")).exists()
            except Exception:
                exists = False
            if not exists:
                # недоступный текст: запись НЕ удаляется, показывается статус
                self.batch_list.insert(
                    "end", "%s      %s"
                    % (mb.status_label(mb.STATUS_UNAVAILABLE), it["name"]))
                continue
            self.batch_list.insert("end", mb.row_label(it["name"],
                                                       it.get("verdict") or "",
                                                       store))
        try:
            self.batch_counts_label.config(
                text="Найдено: %d" % len(self.batch_entries))
        except Exception:
            pass

    def _batch_choose_files(self):
        """Выбрать несколько .txt файлов и добавить в пакет."""
        paths = filedialog.askopenfilenames(
            title="Выберите тексты", filetypes=[("Текст", "*.txt")],
            initialdir=str(QUEUE_DIR if QUEUE_DIR.exists() else BASE_DIR))
        if not paths:
            return
        items = []
        for p in paths:
            p = Path(p)
            items.append({"name": p.name, "path": p, "verdict": "",
                          "source_name": self._product_source_name(p)})
        self.batch_entries = items
        try:
            self.batch_list.delete(0, "end")
            store = self._statuses_store()
            for it in items:
                self.batch_list.insert("end", mb.row_label(it["name"], "", store))
            self.batch_counts_label.config(text="Выбрано: %d" % len(items))
        except Exception:
            pass
        self._batch_start(items, 0)

    def _batch_choose_folder(self):
        """Выбрать папку с текстами и добавить все .txt в пакет."""
        folder = filedialog.askdirectory(
            title="Выберите папку с текстами",
            initialdir=str(DATASETS_DIR if DATASETS_DIR.exists() else BASE_DIR))
        if not folder:
            return
        items = []
        for p in sorted(Path(folder).rglob("*.txt")):
            items.append({"name": p.name, "path": p,
                          "verdict": self._verdict_for_path(p),
                          "source_name": Path(folder).name})
        self.batch_entries = items
        try:
            self.batch_list.delete(0, "end")
            store = self._statuses_store()
            for it in items:
                self.batch_list.insert("end",
                                       mb.row_label(it["name"], it["verdict"],
                                                    store))
            self.batch_counts_label.config(text="Найдено: %d" % len(items))
        except Exception:
            pass
        if items:
            self._batch_start(items, 0)

    def _verdict_for_path(self, path):
        """Вердикт по расположению файла (папка вердикта / labels.csv)."""
        try:
            p = Path(path)
            name = p.name
            vd = load_labels().get(name)
            if vd:
                return vd
            for v, d in VERDICT_DIRS.items():
                try:
                    if Path(d) in p.parents:
                        return v
                except Exception:
                    continue
        except Exception:
            pass
        return ""

    def _batch_open_selected(self):
        """Кнопка «Открыть в редакторе»: первый выбранный текст (или первый
        в списке), пакетный режим по выбранным/всем строкам."""
        items = list(self.batch_entries or [])
        if not items:
            self._flash_status("Список текстов пуст")
            return False
        chosen = []
        try:
            sel = list(self.batch_list.curselection()) if self.batch_list else []
        except Exception:
            sel = []
        if sel:
            chosen = [items[i] for i in sel if 0 <= i < len(items)]
        else:
            chosen = items
        if not chosen:
            chosen = items
        self._batch_start(chosen, 0)
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass
        return True

    def _base_current(self):
        pos = self.base_list.curselection()
        if not pos or pos[0] >= len(self.base_entries):
            return None
        return self.base_entries[pos[0]]

    def _base_show(self):
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        try:
            self.base_text.delete("1.0", "end")
            self.base_text.insert("1.0", self._base_read_cached(path))
        except Exception as exc:
            messagebox.showerror("База", str(exc), parent=self.base_win)

    def _base_save_edit(self):
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        try:
            path.write_text(self.base_text.get("1.0", "end-1c"), encoding="utf-8")
        except Exception as exc:
            messagebox.showerror("База", str(exc), parent=self.base_win)
            return
        self._base_text_cache.pop(str(path), None)  # правка -> перечитать поиском
        self._flash_status("Правка сохранена: %s" % path.name)

    def _base_open_editor(self):
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        try:
            text = read_text_file(path)
        except Exception as exc:
            messagebox.showerror("База", str(exc), parent=self.base_win)
            return
        self._load_text(text, path)
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _base_move(self, verdict):
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        try:
            new_name = unique_name(VERDICT_DIRS[verdict], path.name)
            shutil.move(str(path), str(VERDICT_DIRS[verdict] / new_name))
            drop_label(path.name)
            upsert_label(new_name, verdict)
            old = load_marks(path.name)
            if old[0] or old[1]:
                save_marks(new_name, old[0], old[1])
        except Exception as exc:
            messagebox.showerror("База", str(exc), parent=self.base_win)
            return
        set_custom_verdict(path.name, "")  # старая пометка больше не актуальна
        self._base_fill_list()
        self._update_counters()
        if self.current_path is not None and self.current_path.name == path.name:
            self.current_path = VERDICT_DIRS[verdict] / new_name
            self.current_verdict = verdict

    def _base_delete(self):
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        if not messagebox.askyesno("Удалить", "Удалить %s вместе с разметкой?" % path.name,
                                   parent=self.base_win):
            return
        try:
            path.unlink()
        except Exception as exc:
            messagebox.showerror("База", str(exc), parent=self.base_win)
            return
        drop_label(path.name)
        drop_marks(path.name)
        set_custom_verdict(path.name, "")
        self._base_text_cache.pop(str(path), None)
        self._base_fill_list()
        self._update_counters()

    # --- свой вердикт -------------------------------------------------------

    def _verdict_choices(self):
        """Значения для автодополнения вердикта: 4 стандартных + свои."""
        return list(VERDICTS) + [v for v in self.custom_verdicts if v not in VERDICTS]

    def _remember_custom_verdict(self, verdict):
        verdict = (verdict or "").strip()
        if verdict and verdict not in self.custom_verdicts and verdict not in VERDICTS:
            self.custom_verdicts.append(verdict)
            self._save_settings()

    def _remember_comment(self, comment):
        """Запоминает непустой комментарий рецензента в историю (10, дедуп).
        Комментарий и вердикт — разные сущности, здесь только комментарий."""
        c = (comment or "").strip()
        if not c:
            return
        self.reviewer_comments = add_comment_history(self.reviewer_comments, c,
                                                     limit=10)

    def _base_custom_verdict(self):
        """Применить введённый вручную вердикт к выбранному файлу Базы."""
        cur = self._base_current()
        if cur is None:
            return
        _, path, _ = cur
        val = (self.base_custom_var.get() or "").strip()
        if not val:
            return
        if val in VERDICTS:
            self._base_move(val)
            return
        self._remember_custom_verdict(val)
        set_custom_verdict(path.name, val)
        try:
            self.base_custom_box.configure(values=self._verdict_choices())
        except Exception:
            pass
        self._base_fill_list()
        self._flash_status("Свой вердикт: %s — %s" % (path.name, val))

    # --- подключение датасета ------------------------------------------------

    def _import_dataset(self):
        """«Подключить датасет…»: папка с .txt -> очередь или база, с дедупом."""
        start = self.var_dataset_dir.get() or DEFAULT_DATASET_DIR
        parent = self.base_win if self._base_alive() else self.root
        src = filedialog.askdirectory(title="Папка датасета (.txt)", initialdir=start,
                                      parent=parent)
        if not src:
            return
        files = sorted(Path(src).rglob("*.txt"))
        if not files:
            messagebox.showinfo("Датасет", "В папке не найдено .txt файлов.", parent=parent)
            return
        ask = tk.Toplevel(parent)
        ask.title("Подключение датасета")
        activate_window(ask, parent)
        tk.Label(ask, text="Найдено .txt файлов: %d" % len(files),
                 font=("TkDefaultFont", 11, "bold")).pack(padx=12, pady=6)
        tk.Label(ask, text="Вердикт по умолчанию:").pack(anchor="w", padx=12)
        var = tk.StringVar(value="на разбор")
        for v in VERDICTS:
            tk.Radiobutton(ask, text=v, value=v, variable=var).pack(anchor="w", padx=20)
        tk.Label(ask, text="Куда копировать:").pack(anchor="w", padx=12, pady=(6, 0))
        where = tk.StringVar(value="queue")
        tk.Radiobutton(ask, text="в очередь разметки (data\\texts)",
                       value="queue", variable=where).pack(anchor="w", padx=20)
        tk.Radiobutton(ask, text="сразу в базу (data\\labeled\\<вердикт>)",
                       value="labeled", variable=where).pack(anchor="w", padx=20)

        def go():
            verdict = var.get()
            to_queue = where.get() == "queue"
            ask.destroy()
            dest = "data\\texts (очередь)" if to_queue else "data\\labeled\\%s" % verdict
            if not messagebox.askyesno(
                    "Подключение датасета",
                    "Скопировать %d файлов из\n%s\nв %s?\nДубли (по тексту) будут пропущены." % (
                        len(files), src, dest), parent=parent):
                return
            copied, skipped, total = import_dataset_files(src, verdict, to_queue)
            messagebox.showinfo(
                "Датасет",
                "Скопировано: %d\nПропущено дублей: %d\nВсего найдено .txt: %d" % (
                    copied, skipped, total), parent=parent)
            self._base_fill_list()
            self._update_counters()
            self._flash_status("Датасет: скопировано %d, дублей %d" % (copied, skipped))

        tk.Button(ask, text="Подключить", command=go).pack(pady=8)

    # --- отчёты в Базе -------------------------------------------------------

    def _reports_fill(self):
        if self.base_reports_list is None:
            return
        try:
            if not self.base_reports_list.winfo_exists():
                return
        except Exception:
            return
        self.base_reports_list.delete(0, "end")
        self.base_reports_entries = load_reports()
        for rec in self.base_reports_entries:
            self.base_reports_list.insert("end", "%s — %s [%s]" % (
                rec.get("title") or rec.get("slug"), rec.get("author") or "—",
                rec.get("verdict") or "?"))

    def _reports_current(self):
        if self.base_reports_list is None:
            return None
        pos = self.base_reports_list.curselection()
        if not pos or pos[0] >= len(self.base_reports_entries):
            return None
        return self.base_reports_entries[pos[0]]

    def _reports_show(self):
        rec = self._reports_current()
        if rec is None or self.base_report_view is None:
            return
        try:
            self.base_report_view.delete("1.0", "end")
            self.base_report_view.insert("1.0", rec.get("review") or rec.get("social") or "")
        except Exception:
            pass

    def _reports_copy(self):
        rec = self._reports_current()
        if rec is None:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(rec.get("review") or rec.get("social") or "")
            self._flash_status("Рецензия скопирована в буфер")
        except Exception:
            pass

    def _reports_export_again(self):
        rec = self._reports_current()
        if rec is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile=(rec.get("slug") or "рецензия") + ".txt",
            filetypes=[("Текст", "*.txt")])
        if not path:
            return
        Path(path).write_text(rec.get("review") or "", encoding="utf-8")
        self._flash_status("Рецензия сохранена: %s" % Path(path).name)

    def _reports_pdf_export(self):
        """PDF из сохранённой рецензии (вкладка «Отчёты» окна «База»)."""
        rec = self._reports_current()
        if rec is None:
            messagebox.showinfo("Экспорт PDF", "Выберите отчёт в списке.",
                                parent=self.base_win or self.root)
            return None
        ok, reason = self._pdf_available()
        if not ok:
            messagebox.showinfo(
                "Экспорт PDF",
                reason + "\n\nАльтернатива: «Экспорт заново…» (HTML) и печать в PDF.",
                parent=self.base_win or self.root)
            return None
        path = filedialog.asksaveasfilename(
            defaultextension=".pdf",
            initialfile=(rec.get("slug") or "рецензия") + ".pdf",
            filetypes=[("PDF", "*.pdf")])
        if not path:
            return None
        content = rec.get("review") or rec.get("social") or ""
        try:
            data = self._build_pdf_bytes(content, rec.get("title") or "")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Экспорт PDF", "Не удалось создать PDF: %s" % exc,
                                 parent=self.base_win or self.root)
            return None
        Path(path).write_bytes(data)
        self._flash_status("PDF сохранён: %s" % Path(path).name)
        return path

    def _reports_delete(self):
        rec = self._reports_current()
        if rec is None:
            return
        if not messagebox.askyesno("Удалить отчёт",
                                   "Удалить рецензию «%s»?" % (rec.get("title") or rec.get("slug")),
                                   parent=self.base_win):
            return
        drop_report(rec.get("slug"))
        self._reports_fill()
        if self.base_report_view is not None:
            try:
                self.base_report_view.delete("1.0", "end")
            except Exception:
                pass

    def _import_folder(self):
        src = filedialog.askdirectory(title="Папка с .txt для импорта", parent=self.base_win)
        if not src:
            return
        ask = tk.Toplevel(self.base_win)
        ask.title("Импорт папки — вердикт по умолчанию")
        activate_window(ask, self.base_win)
        tk.Label(ask, text="Вердикт по умолчанию для всех файлов папки:").pack(padx=10, pady=6)
        var = tk.StringVar(value="на разбор")
        for v in VERDICTS:
            tk.Radiobutton(ask, text=v, value=v, variable=var).pack(anchor="w", padx=16)
        def go():
            verdict = var.get()
            ask.destroy()
            n = 0
            for f in sorted(Path(src).glob("*.txt")):
                try:
                    text = read_text_file(f)
                except Exception:
                    continue
                if not text.strip():
                    continue
                name = unique_name(VERDICT_DIRS[verdict], f.name)
                (VERDICT_DIRS[verdict] / name).write_text(text, encoding="utf-8")
                upsert_label(name, verdict)
                n += 1
            self._base_fill_list()
            self._update_counters()
            messagebox.showinfo("Импорт папки", "Импортировано файлов: %d → %s" % (n, verdict),
                                parent=self.base_win)
        tk.Button(ask, text="Импортировать", command=go).pack(pady=6)

    # ================================================================
    # Вкладка «БАЗА»: датасеты и база маркеров
    # ================================================================

    def _mb_plural_uses(self, total, works):
        """«12 использований в 5 произведениях» — согласование числа."""
        if total % 10 == 1 and total % 100 != 11:
            u = "использование"
        elif total % 10 in (2, 3, 4) and total % 100 not in (12, 13, 14):
            u = "использования"
        else:
            u = "использований"
        w = "произведении" if (works % 10 == 1 and works % 100 != 11) \
            else "произведениях"
        return "%d %s в %d %s" % (total, u, works, w)

    # --- отложенные обновления и фоновые задачи (задача 15) --------------

    def _debounce(self, name, delay_ms, fn):
        """Отложенный вызов: серия изменений даёт один запуск (debounce).

        Использует after/after_cancel; при закрытии окна все отложенные
        вызовы отменяются (_cancel_debounces).
        """
        try:
            old = self._debounce_handles.get(name)
            if old is not None:
                try:
                    self.root.after_cancel(old)
                except Exception:
                    pass
            holder = {}

            def run():
                self._debounce_handles.pop(name, None)
                try:
                    fn()
                except Exception:
                    pass

            holder["id"] = self.root.after(int(delay_ms), run)
            self._debounce_handles[name] = holder["id"]
        except Exception:
            pass

    def _throttle(self, name, interval_ms, fn):
        """Не чаще одного раза в interval_ms (для движений мыши/tooltip)."""
        try:
            now = time.time() * 1000.0
            last = self._debounce_last.get(name, 0.0)
            if now - last < interval_ms:
                return False
            self._debounce_last[name] = now
            fn()
            return True
        except Exception:
            return False

    def _cancel_debounces(self, name=None):
        """Отменить отложенные вызовы (все или по имени)."""
        try:
            if name is not None:
                ids = [self._debounce_handles.pop(name, None)]
            else:
                ids = list(self._debounce_handles.values())
                self._debounce_handles.clear()
            for after_id in ids:
                if after_id is not None:
                    try:
                        self.root.after_cancel(after_id)
                    except Exception:
                        pass
        except Exception:
            pass

    def _run_bg(self, name, work, on_done=None, on_error=None, sync=False,
                progress=None):
        """Выполнить тяжёлую операцию вне главного потока Tkinter.

        Правила (задача 15, §6): Tkinter меняется ТОЛЬКО из главного потока —
        поток кладёт результат в очередь, а главный поток забирает его через
        after(); вторая такая же операция не запускается; операция
        отменяется через `_bg_cancel(name)`; закрытие окна отменяет задачи.
        `sync=True` — выполнить сразу в текущем потоке (тесты/мелочь).
        `work(cancel_event, report)` — работа; `report(percent, text)` —
        прогресс (из потока попадает в UI через очередь).
        """
        task = self._bg_tasks.get(name)
        if task and task.get("thread") is not None and task["thread"].is_alive():
            return False
        cancel = threading.Event()
        q = getattr(self, "_bg_queue", None)
        if q is None:
            q = queue.Queue()
            self._bg_queue = q
        self._bg_tasks[name] = {"thread": None, "cancel": cancel,
                                "on_done": on_done, "on_error": on_error,
                                "progress": progress}

        def runner():
            try:
                res = work(cancel, lambda pct, txt: q.put(
                    (name, "progress", (pct, txt))))
            except Exception as exc:  # noqa: BLE001
                q.put((name, "error", exc))
                return
            q.put((name, "done", res))

        if sync or getattr(self, "_bg_sync", False):
            try:
                res = work(cancel, lambda pct, txt: self._flash_status(txt))
            except Exception as exc:  # noqa: BLE001
                if on_error is not None:
                    on_error(exc)
                self._bg_tasks.pop(name, None)
                return None
            self._bg_tasks.pop(name, None)
            if on_done is not None:
                on_done(res)
            return res
        th = threading.Thread(target=runner, name="bg-" + name, daemon=True)
        self._bg_tasks[name]["thread"] = th
        th.start()
        # опрос очереди планируется из ГЛАВНОГО потока
        try:
            self._bg_schedule_poll()
        except Exception:
            pass
        return True

    def _bg_schedule_poll(self, delay=30):
        if getattr(self, "_bg_poll_after", None):
            return
        try:
            self._bg_poll_after = self.root.after(delay, self._bg_poll)
        except Exception:
            self._bg_poll_after = None

    def _bg_poll(self):
        """Главный поток: забрать готовые результаты фоновых задач."""
        self._bg_poll_after = None
        q = getattr(self, "_bg_queue", None)
        if q is None:
            return
        while True:
            try:
                name, kind, payload = q.get_nowait()
            except Exception:
                break
            task = self._bg_tasks.get(name) or {}
            if kind == "progress":
                try:
                    pct, txt = payload
                    self._flash_status(txt)
                    cb = task.get("progress")
                    if cb is not None:
                        cb(pct, txt)
                except Exception:
                    pass
                continue
            self._bg_tasks.pop(name, None)
            if kind == "done":
                cb = task.get("on_done")
                if cb is not None:
                    try:
                        cb(payload)
                    except Exception:
                        pass
            else:
                cb = task.get("on_error")
                if cb is not None:
                    try:
                        cb(payload)
                    except Exception:
                        pass
        if self._bg_tasks:
            self._bg_schedule_poll(50)

    def _bg_cancel(self, name):
        """Отменить фоновую задачу (флаг отмены; поток завершится сам)."""
        task = self._bg_tasks.get(name)
        if not task:
            return False
        try:
            task["cancel"].set()
            return True
        except Exception:
            return False

    def _bg_cancel_all(self):
        for name in list(self._bg_tasks.keys()):
            self._bg_cancel(name)

    # --- индекс и кэш использования ---------------------------------------

    def _mb_mark_index_dirty(self):
        """Индекс вхождений устарел. Автоматической переиндексации НЕТ:
        её запускает кнопка «Обновить индекс» (задача 15)."""
        self._mb_index_dirty = True
        self._mb_usage_cache = None
        self._mb_usage_key = None
        try:
            if self.mb_dataset is not None:
                self.mb_dataset.invalidate_cache()
        except Exception:
            pass

    def _mb_index_ensure_fresh(self):
        """Совместимость: НЕ пересобирает индекс автоматически.

        Полная переиндексация после каждого изменения базы — причина
        тормозов (задача 15). Индекс строится только по кнопке
        «Обновить индекс» / «Переиндексировать».
        """
        return None

    def _mb_index_counts(self):
        """fragment_id -> (total, works_count) из индекса (кэш на показ)."""
        counts = {}
        if self.mb_dataset is None:
            return counts
        try:
            for r in self.mb_dataset.index_records():
                fid = r.get("fragment_id")
                t, w = counts.get(fid, (0, 0))
                counts[fid] = (t + int(r.get("count") or 0), w + 1)
        except Exception:
            pass
        return counts

    # --- вкладка «Датасеты» ------------------------------------------

    def _build_tab_datasets(self, parent):
        top = tk.Frame(parent)
        top.pack(fill="x", padx=6, pady=4)
        self.mb_ds_info = tk.Label(top, text="", anchor="w", justify="left")
        self.mb_ds_info.pack(side="left", fill="x", expand=True)

        row = tk.Frame(parent)
        row.pack(fill="x", padx=6, pady=2)
        for txt, cmd, tip in (
            ("Создать новый датасет…", self._mb_create_dataset,
             "Создать датасет: имя, папка, описание и свои категории."),
            ("Подключить датасет…", self._import_dataset,
             "Подключить существующую папку с .txt как датасет."),
            ("Открыть папку датасета", self._mb_open_dataset_folder,
             "Открыть папку датасета в проводнике Windows."),
            ("Обновить индекс", self._mb_rebuild_index,
             "Пересобрать индекс вхождений по включённым источникам."),
            ("Настройки датасета…", self._mb_dataset_settings,
             "Описание, автор и тип активного датасета."),
            ("Импортировать в датасет…", self._mb_import_to_dataset,
             "Скопировать .txt из папки внутрь датасета."),
        ):
            b = tk.Button(row, text=txt, command=cmd)
            b.pack(side="left", padx=2)
            add_tooltip(b, tip)

        mid = tk.Frame(parent)
        mid.pack(fill="both", expand=True, padx=6)
        self.mb_ds_list = tk.Listbox(mid, width=40, height=8,
                                     exportselection=False,
                                     font=self._list_font())
        self.mb_ds_list.pack(side="left", fill="y")
        self.mb_ds_list.bind("<<ListboxSelect>>", lambda e: self._mb_select_dataset())
        self.mb_ds_view = tk.Text(mid, wrap="word", height=6,
                                  font=self._text_font())
        self.mb_ds_view.pack(side="left", fill="both", expand=True, padx=6)

        # --- раздел «Источники текстов» (несколько источников в датасете)
        src_box = tk.LabelFrame(parent, text="Источники текстов")
        src_box.pack(fill="x", padx=6, pady=4)
        self.mb_src_info = tk.Label(src_box, text="", anchor="w", justify="left")
        self.mb_src_info.pack(fill="x", padx=4, pady=(2, 0))
        srow = tk.Frame(src_box)
        srow.pack(fill="x", padx=4, pady=2)
        self.mb_src_list = tk.Listbox(srow, height=3, exportselection=False,
                                      font=self._list_font())
        self.mb_src_list.pack(fill="x", expand=True)
        self.mb_src_list.bind("<<ListboxSelect>>", lambda e: self._mb_src_on_select())
        # кнопки — сетка 3 колонки одинаковой ширины (не обрезаются по высоте)
        sgrid = tk.Frame(src_box)
        sgrid.pack(fill="x", padx=4, pady=(2, 4))
        src_buttons = (
            ("Добавить источник…", self._mb_src_add_folder),
            ("Добавить папку…", self._mb_src_add_folder),
            ("Добавить файлы…", self._mb_src_add_files),
            ("Подключить JSONL…", lambda: self._mb_src_add_file_kind("jsonl")),
            ("Подключить CSV…", lambda: self._mb_src_add_file_kind("csv")),
            ("Подключить SQLite…", lambda: self._mb_src_add_file_kind("sqlite")),
            ("Изменить источник…", self._mb_src_edit),
            ("Включить/выключить", self._mb_src_toggle),
            ("Удалить подключение", self._mb_src_remove),
            ("Открыть папку", self._mb_src_open_folder),
            ("Сканировать источник", self._mb_src_scan),
            ("Переиндексировать выбранный", self._mb_src_reindex),
            ("Переиндексировать все", self._mb_src_reindex_all),
        )
        ncols = 3
        for c in range(ncols):
            sgrid.grid_columnconfigure(c, weight=1, uniform="srcbtn")
        for i, (txt, cmd) in enumerate(src_buttons):
            sb = tk.Button(sgrid, text=txt, command=cmd, width=24)
            sb.grid(row=i // ncols, column=i % ncols, sticky="ew", padx=2, pady=1)
            tip = SRC_BUTTON_TIPS.get(txt)
            if tip:
                add_tooltip(sb, tip)

        # --- раздел «Обучение/Экспорт»
        exp = tk.LabelFrame(parent, text="Обучение / Экспорт")
        exp.pack(fill="x", padx=6, pady=4)
        frow = tk.Frame(exp)
        frow.pack(fill="x", padx=4, pady=2)
        tk.Label(frow, text="Формат:").pack(side="left")
        self.mb_tr_fmt = tk.StringVar(value="JSONL")
        ttk.Combobox(frow, textvariable=self.mb_tr_fmt, width=8, state="readonly",
                     values=["JSONL", "CSV"]).pack(side="left", padx=4)
        tk.Label(frow, text="Вердикт:").pack(side="left", padx=(8, 0))
        self.mb_tr_verdict = tk.StringVar(value="все")
        ttk.Combobox(frow, textvariable=self.mb_tr_verdict, width=12, state="readonly",
                     values=["все"] + VERDICTS).pack(side="left", padx=4)
        tk.Label(frow, text="Категории:").pack(side="left", padx=(8, 0))
        self.mb_tr_cat = tk.StringVar(value="все")
        self.mb_tr_cat_box = ttk.Combobox(frow, textvariable=self.mb_tr_cat,
                                          width=18, state="readonly")
        self.mb_tr_cat_box.pack(side="left", padx=4)
        self.mb_tr_balance = tk.BooleanVar(value=False)
        tk.Checkbutton(frow, text="балансировка классов",
                       variable=self.mb_tr_balance).pack(side="left", padx=8)
        brow = tk.Frame(exp)
        brow.pack(fill="x", padx=4, pady=(2, 4))
        b_exp_train = tk.Button(brow, text="Экспортировать датасет…",
                                command=self._mb_export_dataset)
        b_exp_train.pack(side="left", padx=2)
        add_tooltip(b_exp_train, "Экспорт обучения: выгрузить размеченные "
                                 "фрагменты и примеры в JSONL или CSV.")
        b_exp_rep = tk.Button(brow, text="Отчёт о примерах",
                              command=self._mb_export_report)
        b_exp_rep.pack(side="left", padx=2)
        add_tooltip(b_exp_rep, "Сводка по примерам обучения: сколько чего "
                               "попадёт в выгрузку.")
        self.mb_tr_info = tk.Label(brow, text="", anchor="w")
        self.mb_tr_info.pack(side="left", padx=8)

        self._mb_fill_datasets()

    def _mb_fill_datasets(self):
        if self.mb_ds_list is None:
            return
        try:
            if not self.mb_ds_list.winfo_exists():
                return
        except Exception:
            return
        self.mb_ds_list.delete(0, "end")
        self.mb_ds_entries = mb.list_datasets(DATASETS_DIR)
        active = (self.mb_dataset.meta.get("id") if self.mb_dataset else None)
        for meta in self.mb_ds_entries:
            mark = "→ " if meta.get("id") == active else "   "
            kind = "linked" if meta.get("linked") else (
                "external" if meta.get("external") else "свой")
            self.mb_ds_list.insert("end", "%s%s [%s]" % (mark, meta.get("name"), kind))
        if self.mb_ds_view is not None:
            try:
                self.mb_ds_view.delete("1.0", "end")
                if self.mb_dataset is not None:
                    texts = self.mb_dataset.texts()
                    per = {}
                    for t in texts:
                        per[t["verdict"]] = per.get(t["verdict"], 0) + 1
                    if self.mb_base is not None:
                        stale = (" (индекс устарел)"
                                 if self.mb_dataset.index_is_stale(self.mb_base) else "")
                    else:
                        stale = ""
                    self.mb_ds_view.insert("1.0", (
                        "Активный датасет: %s\n"
                        "Путь: %s\n"
                        "Произведений: %d%s\n\n"
                        "По вердиктам: %s\n\n"
                        "Категории базы маркеров и фрагменты — на вкладке «База маркеров».\n"
                        "Индекс вхождений: %s" % (
                            self.mb_dataset.meta.get("name"),
                            self.mb_dataset.root_dir,
                            len(texts), stale,
                            ", ".join("%s: %d" % (v, per.get(v, 0)) for v in VERDICTS),
                            self.mb_dataset.index_file)))
            except Exception:
                pass
        # счётчики текстов и индекс вcombobox категорий экспорта
        if self.mb_base is not None:
            try:
                names = ["все"] + [c["name"] for c in self.mb_base.categories()
                                   if c.get("active", True) and not c.get("archived")]
                if self.mb_tr_cat_box is not None:
                    self.mb_tr_cat_box["values"] = names
                    if self.mb_tr_cat.get() not in names:
                        self.mb_tr_cat.set("все")
            except Exception:
                pass
        try:
            self._mb_src_fill()
        except Exception:
            pass

    # --- источники текстов (DatasetSource) --------------------------------

    def _mb_plural_works(self, n):
        """«1 произведение / 2 произведения / 5 произведений»."""
        if n % 10 == 1 and n % 100 != 11:
            w = "произведение"
        elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
            w = "произведения"
        else:
            w = "произведений"
        return "%d %s" % (n, w)

    def _mb_src_fill(self):
        """Список источников активного датасета: ☑/☐, имя, произведений."""
        lb = self.mb_src_list
        if lb is None:
            return
        try:
            if not lb.winfo_exists():
                return
        except Exception:
            return
        lb.delete(0, "end")
        self.mb_src_entries = []
        if self.mb_dataset is None:
            if self.mb_src_info is not None:
                self.mb_src_info.config(text="Активный датасет не выбран.")
            return
        srcs = self.mb_dataset.sources()
        self.mb_src_entries = srcs
        enabled = 0
        total = 0
        for s in srcs:
            on = bool(s.get("enabled", True))
            if on:
                enabled += 1
            try:
                n = len(self.mb_dataset.texts(source_ids=[s.get("id")]))
            except Exception:
                n = 0
            total += n
            lb.insert("end", "%s %s — %s [%s]" % (
                "☑" if on else "☐", s.get("name", "?"),
                self._mb_plural_works(n), s.get("kind", "folder")))
        stale = "нет"
        if self.mb_base is not None:
            try:
                stale = ("устарел" if self.mb_dataset.index_is_stale(self.mb_base)
                         else "актуален")
            except Exception:
                stale = "?"
        if self.mb_src_info is not None:
            self.mb_src_info.config(text=(
                "Текущий датасет: %s · Источники: %d из %d · "
                "Произведений: %d · Индекс: %s" % (
                    self.mb_dataset.meta.get("name", "?"), enabled, len(srcs),
                    total, stale)))

    def _mb_src_on_select(self):
        """Выделение источника — фильтр счётчиков (ТЗ раздел 11): счётчики
        категорий и фрагментов пересчитываются по выбранным источникам."""
        try:
            self._mb_fill_categories()
            self._mb_fill_fragments()
        except Exception:
            pass

    def _mb_src_by_sel(self):
        lb = self.mb_src_list
        if lb is None:
            return None
        try:
            pos = lb.curselection()
        except Exception:
            return None
        if not pos or pos[0] >= len(self.mb_src_entries):
            return None
        return self.mb_src_entries[pos[0]]

    def _mb_src_add_folder(self):
        if self.mb_dataset is None:
            messagebox.showinfo("Источники", "Сначала выберите датасет.",
                                parent=self.root)
            return
        path = filedialog.askdirectory(title="Папка с текстами (.txt)",
                                       parent=self.root)
        if not path:
            return
        try:
            src = self.mb_dataset.add_source(Path(path).name or "Папка",
                                             path, kind="folder")
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._flash_status("Источник добавлен: %s" % src.get("name"))
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_add_files(self):
        if self.mb_dataset is None:
            messagebox.showinfo("Источники", "Сначала выберите датасет.",
                                parent=self.root)
            return
        paths = filedialog.askopenfilenames(
            title="Файлы текстов",
            filetypes=[("Тексты", "*.txt"), ("Все файлы", "*.*")],
            parent=self.root)
        if not paths:
            return
        added = 0
        try:
            for p in paths:
                self.mb_dataset.add_source(Path(p).stem, p, kind="txt")
                added += 1
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._flash_status("Источников добавлено: %d" % added)
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_add_file_kind(self, kind):
        """Подключить файл-источник (jsonl/csv/sqlite): тексты извлекаются
        в texts/imported/<source_id>/ (исходный файл не изменяется)."""
        if self.mb_dataset is None:
            messagebox.showinfo("Источники", "Сначала выберите датасет.",
                                parent=self.root)
            return
        flt = {"jsonl": ("JSONL", "*.jsonl"), "csv": ("CSV", "*.csv"),
               "sqlite": ("SQLite", "*.sqlite *.db")}.get(kind,
                                                          ("Все файлы", "*.*"))
        path = filedialog.askopenfilename(title="Файл %s" % kind.upper(),
                                          filetypes=[flt, ("Все файлы", "*.*")],
                                          parent=self.root)
        if not path:
            return
        try:
            src = self.mb_dataset.add_source(Path(path).stem, path, kind=kind)
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._flash_status("Источник %s: текстов %s" % (
                kind.upper(), src.get("imported_count", 0)))
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_edit(self):
        src = self._mb_src_by_sel()
        if src is None or self.mb_dataset is None:
            return
        name = simpledialog.askstring("Источник", "Название:",
                                      initialvalue=src.get("name", ""),
                                      parent=self.root)
        if not name or not name.strip():
            return
        label = simpledialog.askstring(
            "Источник", "Метка (необязательно):",
            initialvalue=src.get("label", ""), parent=self.root)
        vd = simpledialog.askstring(
            "Источник", "Вердикт по умолчанию (%s):" % ", ".join(VERDICTS),
            initialvalue=src.get("default_verdict", "на разбор"),
            parent=self.root)
        if vd not in VERDICTS:
            vd = src.get("default_verdict", "на разбор")
        try:
            self.mb_dataset.update_source(src["id"], name=name.strip(),
                                          label=(label or "").strip(),
                                          default_verdict=vd)
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._flash_status("Источник изменён: %s" % name.strip())
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_toggle(self):
        """Включить/выключить источник: выключенный не участвует в
        статистике, данные и индекс сохраняются."""
        src = self._mb_src_by_sel()
        if src is None or self.mb_dataset is None:
            return
        new_state = not bool(src.get("enabled", True))
        try:
            self.mb_dataset.set_source_enabled(src["id"], new_state)
            self._mb_mark_index_dirty()
            self._mb_index_dirty = True
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._flash_status("Источник «%s»: %s" % (
                src.get("name"), "включён" if new_state else "выключен"))
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_remove(self):
        """Удалить ПОДКЛЮЧЕНИЕ источника — файлы на диске не удаляются."""
        src = self._mb_src_by_sel()
        if src is None or self.mb_dataset is None:
            return
        if not messagebox.askyesno(
                "Удалить подключение",
                "Удалить подключение источника «%s»?\n"
                "Файлы на диске НЕ удаляются." % src.get("name"),
                parent=self.root):
            return
        try:
            self.mb_dataset.remove_source(src["id"])
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._flash_status("Подключение удалено: %s" % src.get("name"))
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_scan(self):
        """Прочитать источник заново (для файловых — переимпорт при
        изменении исходного файла)."""
        src = self._mb_src_by_sel()
        if src is None or self.mb_dataset is None:
            return
        try:
            rep = self.mb_dataset.scan_source(src["id"])
            self._mb_mark_index_dirty()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._flash_status("Источник «%s»: %d произведений" % (
                src.get("name"), rep.get("texts", 0)))
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)

    def _mb_src_reindex(self):
        """Переиндексировать только выбранный источник (записи остальных
        источников в индексе сохраняются)."""
        src = self._mb_src_by_sel()
        if src is None or self.mb_dataset is None or self.mb_base is None:
            return
        try:
            rep = self.mb_dataset.build_index(self.mb_base,
                                              source_ids=[src["id"]])
            self._mb_index_dirty = False
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._flash_status("Источник «%s» переиндексирован: записей %d"
                               % (src.get("name"), rep["records"]))
        except Exception as exc:
            messagebox.showerror("Индекс", str(exc), parent=self.root)

    def _mb_src_reindex_all(self):
        self._mb_rebuild_index()

    def _mb_src_open_folder(self):
        src = self._mb_src_by_sel()
        if src is None:
            return
        path = Path(str(src.get("imported_dir") or src.get("path") or ""))
        if path.is_file():
            path = path.parent
        try:
            os.startfile(str(path))
        except Exception as exc:
            messagebox.showerror("Открыть папку", str(exc), parent=self.root)

    def _mb_select_dataset(self):
        if self.mb_ds_list is None:
            return
        pos = self.mb_ds_list.curselection()
        if not pos or pos[0] >= len(getattr(self, "mb_ds_entries", [])):
            return
        meta = self.mb_ds_entries[pos[0]]
        root = Path(meta.get("_dir") or (DATASETS_DIR / meta.get("id", "")))
        try:
            self.mb_dataset = mb.DatasetStore(root)
            self._mb_index_dirty = True
            self._save_settings()
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._flash_status("Активный датасет: %s" % meta.get("name"))
        except Exception as exc:
            self._flash_status("Ошибка выбора датасета: %s" % exc)

    def _mb_create_dataset(self):
        """Диалог создания датасета: имя, папка, описание, автор/проект, тип,
        использовать ли текущую базу маркеров, создавать ли категории."""
        parent = self.base_win if self._base_alive() else self.root
        ask = tk.Toplevel(parent)
        ask.title("Новый датасет")
        activate_window(ask, parent)
        form = tk.Frame(ask)
        form.pack(padx=12, pady=8)
        tk.Label(form, text="Имя:").grid(row=0, column=0, sticky="w")
        name_var = tk.StringVar(value="my_dataset")
        e_dsname = tk.Entry(form, textvariable=name_var, width=36)
        e_dsname.grid(row=0, column=1, pady=2)
        set_placeholder(e_dsname, "Название нового датасета")
        tk.Label(form, text="Папка хранения:").grid(row=1, column=0, sticky="w")
        dir_var = tk.StringVar(value=str(DATASETS_DIR / "my_dataset"))
        e_dsdir = tk.Entry(form, textvariable=dir_var, width=36)
        e_dsdir.grid(row=1, column=1, pady=2)
        set_placeholder(e_dsdir, "Выберите папку или файл с текстами")

        def pick_dir():
            d = filedialog.askdirectory(initialdir=str(DATASETS_DIR), parent=ask)
            if d:
                dir_var.set(d)
        tk.Button(form, text="Обзор…", command=pick_dir).grid(row=1, column=2)

        tk.Label(form, text="Описание:").grid(row=2, column=0, sticky="w")
        desc_var = tk.StringVar(value="")
        tk.Entry(form, textvariable=desc_var, width=36).grid(row=2, column=1, pady=2)
        tk.Label(form, text="Автор / проект:").grid(row=3, column=0, sticky="w")
        author_var = tk.StringVar(value="")
        tk.Entry(form, textvariable=author_var, width=36).grid(row=3, column=1, pady=2)
        tk.Label(form, text="Категория / тип:").grid(row=4, column=0, sticky="w")
        type_var = tk.StringVar(value="")
        tk.Entry(form, textvariable=type_var, width=36).grid(row=4, column=1, pady=2)
        use_base = tk.BooleanVar(value=True)
        tk.Checkbutton(form, text="использовать текущую базу маркеров",
                       variable=use_base).grid(row=5, column=0, columnspan=2, sticky="w")
        make_cats = tk.BooleanVar(value=False)
        tk.Checkbutton(form, text="создать категории по умолчанию (из станка)",
                       variable=make_cats).grid(row=6, column=0, columnspan=2, sticky="w")

        def go():
            name = name_var.get().strip()
            if not name:
                messagebox.showwarning("Датасет", "Укажите имя.", parent=ask)
                return
            folder = Path(dir_var.get().strip() or (DATASETS_DIR / name))
            if (folder / "dataset.json").exists():
                messagebox.showwarning("Датасет",
                                       "В папке уже есть датасет: %s" % folder,
                                       parent=ask)
                return
            try:
                ds = mb.DatasetStore.create(
                    folder, name=name, description=desc_var.get().strip(),
                    author=author_var.get().strip(), type_=type_var.get().strip(),
                    marker_base=(self.mb_base.meta.get("id")
                                 if (use_base.get() and self.mb_base) else ""),
                    create_default_categories=make_cats.get())
                if make_cats.get() and self.mb_base is not None:
                    for c in self.cats:
                        try:
                            self.mb_base.add_category(c["name"],
                                                      c.get("color", "#CCCCCC"),
                                                      cat_id=c.get("id"))
                        except Exception:
                            pass
                self.mb_dataset = ds
                self._save_settings()
                ask.destroy()
                self._mb_fill_datasets()
                self._flash_status("Датасет создан: %s" % name)
            except Exception as exc:
                messagebox.showerror("Датасет", "Не удалось создать: %s" % exc,
                                     parent=ask)
        tk.Button(ask, text="Создать", command=go).pack(pady=6)

    def _mb_open_dataset_folder(self):
        if self.mb_dataset is None:
            return
        folder = self.mb_dataset.root_dir
        try:
            if os.name == "nt":
                os.startfile(str(folder))  # noqa: S606 — Windows
            elif sys.platform == "darwin":
                os.system('open "%s"' % folder)
            else:
                os.system('xdg-open "%s"' % folder)
        except Exception as exc:
            self._flash_status("Не удалось открыть папку: %s" % exc)

    @perf_timed("ui.rebuild_index")
    def _mb_rebuild_index(self):
        if self.mb_dataset is None or self.mb_base is None:
            self._flash_status("Индекс: датасет или база не выбраны")
            return
        try:
            rep = self.mb_dataset.build_index(self.mb_base)
            self._mb_index_dirty = False
            self._flash_status("Индекс: записей %d, произведений %d"
                               % (rep["records"], rep["texts"]))
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._mb_fill_fragments()
        except Exception as exc:
            messagebox.showerror("Индекс", "Ошибка пересборки: %s" % exc,
                                 parent=self.base_win)

    def _mb_dataset_settings(self):
        if self.mb_dataset is None:
            return
        meta = self.mb_dataset.meta
        ask = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        ask.title("Настройки датасета")
        activate_window(ask, self.base_win if self._base_alive() else self.root)
        form = tk.Frame(ask)
        form.pack(padx=12, pady=8)
        tk.Label(form, text="Описание:").grid(row=0, column=0, sticky="w")
        desc = tk.StringVar(value=str(meta.get("description") or ""))
        e_desc = tk.Entry(form, textvariable=desc, width=40)
        e_desc.grid(row=0, column=1)
        set_placeholder(e_desc, "Короткое описание датасета")
        tk.Label(form, text="Автор / проект:").grid(row=1, column=0, sticky="w")
        author = tk.StringVar(value=str(meta.get("author") or ""))
        e_author = tk.Entry(form, textvariable=author, width=40)
        e_author.grid(row=1, column=1)
        set_placeholder(e_author, "Автор произведения")
        tk.Label(form, text="Тип:").grid(row=2, column=0, sticky="w")
        type_ = tk.StringVar(value=str(meta.get("type") or ""))
        e_type = tk.Entry(form, textvariable=type_, width=40)
        e_type.grid(row=2, column=1)
        set_placeholder(e_type, "Например: песни, стихи, проза")

        def go():
            meta["description"] = desc.get().strip()
            meta["author"] = author.get().strip()
            meta["type"] = type_.get().strip()
            try:
                self.mb_dataset.save()
                ask.destroy()
                self._mb_fill_datasets()
                self._flash_status("Настройки датасета сохранены")
            except Exception as exc:
                messagebox.showerror("Датасет", str(exc), parent=ask)
        tk.Button(ask, text="Сохранить", command=go).pack(pady=6)

    def _mb_import_to_dataset(self):
        """Импорт папки .txt в датасет (texts/<вердикт>/), дедуп по хэшу."""
        if self.mb_dataset is None:
            self._flash_status("Сначала выберите датасет")
            return
        src = filedialog.askdirectory(title="Папка с .txt",
                                      parent=self.base_win)
        if not src:
            return
        ask = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        ask.title("Импорт в датасет")
        activate_window(ask, self.base_win if self._base_alive() else self.root)
        var = tk.StringVar(value="на разбор")
        tk.Label(ask, text="Вердикт импортируемых файлов:").pack(padx=12, pady=4)
        for v in VERDICTS:
            tk.Radiobutton(ask, text=v, value=v, variable=var).pack(anchor="w", padx=20)

        def go():
            try:
                rep = self.mb_dataset.import_files(src, var.get())
                self._mb_mark_index_dirty()
                ask.destroy()
                self._mb_fill_datasets()
                messagebox.showinfo(
                    "Импорт в датасет",
                    "Скопировано: %d\nПропущено дублей: %d" % (rep["copied"], rep["skipped"]),
                    parent=self.base_win)
                self._flash_status("В датасет: +%d, дублей %d"
                                   % (rep["copied"], rep["skipped"]))
            except Exception as exc:
                messagebox.showerror("Импорт", str(exc), parent=ask)
        tk.Button(ask, text="Импортировать", command=go).pack(pady=6)

    def _mb_export_dataset(self):
        """Экспорт обучающей разметки: JSONL/CSV, фильтр вердикта/категорий,
        балансировка. Обучение модели НЕ выполняется — только подготовка."""
        if self.mb_dataset is None or self.mb_base is None:
            messagebox.showinfo("Экспорт", "Выберите датасет и базу маркеров.",
                                parent=self.base_win)
            return
        verdicts = [] if self.mb_tr_verdict.get() == "все" else [self.mb_tr_verdict.get()]
        cat_ids = None
        if self.mb_tr_cat.get() != "все":
            cat = self.mb_base.find_category_by_name(self.mb_tr_cat.get())
            cat_ids = [cat["id"]] if cat else []
        try:
            records, report = mb.build_training_export(
                self.mb_dataset, self.mb_base, verdicts=verdicts,
                category_ids=cat_ids, balance=self.mb_tr_balance.get())
        except Exception as exc:
            messagebox.showerror("Экспорт", "Ошибка подготовки: %s" % exc,
                                 parent=self.base_win)
            return
        if not records:
            messagebox.showinfo("Экспорт", "Нет произведений под фильтр.",
                                parent=self.base_win)
            return
        fmt = self.mb_tr_fmt.get()
        ext = ".jsonl" if fmt == "JSONL" else ".csv"
        path = filedialog.asksaveasfilename(
            defaultextension=ext,
            initialfile="training_%s%s" % (self.mb_dataset.meta.get("id", "dataset"), ext),
            filetypes=[("JSONL", "*.jsonl"), ("CSV", "*.csv")],
            parent=self.base_win)
        if not path:
            return
        try:
            if fmt == "JSONL":
                mb.export_training_jsonl(records, path)
            else:
                mb.export_training_csv(records, path)
        except Exception as exc:
            messagebox.showerror("Экспорт", "Ошибка записи: %s" % exc,
                                 parent=self.base_win)
            return
        self._mb_last_export_report = report
        if self.mb_tr_info is not None:
            self.mb_tr_info.config(text="Экспорт: %d произведений, %d аннотаций"
                                   % (report["texts"], report["annotations"]))
        messagebox.showinfo(
            "Экспорт обучения",
            "Файл: %s\nПроизведений: %d\nАннотаций: %d\n\n%s" % (
                path, report["texts"], report["annotations"],
                ", ".join("%s: %d" % (v, n) for v, n in report["by_verdict"].items())),
            parent=self.base_win)
        self._flash_status("Экспорт обучения: %s" % Path(path).name)

    def _mb_export_report(self):
        """Отчёт о количестве примеров по категориям (по текущему индексу)."""
        if self.mb_dataset is None or self.mb_base is None:
            return
        self._mb_index_ensure_fresh()
        counts = self._mb_index_counts()
        lines = ["Отчёт о примерах (индекс вхождений)", ""]
        total_ann = 0
        for cat in self.mb_base.categories():
            if cat.get("archived") or not cat.get("active", True):
                continue
            frags = self.mb_base.fragments(cat["id"])
            act = [f for f in frags if f.get("active", True)]
            used = [(f, counts.get(f.get("id"), (0, 0))) for f in act]
            hits = sum(t for _, (t, _) in used)
            total_ann += hits
            lines.append("%s: фрагментов %d, совпадений в датасете %d"
                         % (cat["name"], len(act), hits))
        lines.append("")
        lines.append("Всего совпадений: %d" % total_ann)
        lines.append("Произведений в датасете: %d" % len(self.mb_dataset.texts()))
        text = "\n".join(lines)
        if self.mb_ds_view is not None:
            try:
                self.mb_ds_view.delete("1.0", "end")
                self.mb_ds_view.insert("1.0", text)
            except Exception:
                pass
        messagebox.showinfo("Отчёт о примерах", text, parent=self.base_win)

    # --- вкладка «База маркеров» ---------------------------------------

    def _build_tab_markers(self, parent):
        # --- левая панель: базы и категории
        left = tk.Frame(parent)
        left.pack(side="left", fill="y", padx=4, pady=4)
        tk.Label(left, text="База маркеров:").pack(anchor="w")
        self.mb_base_var = tk.StringVar(value="")
        self.mb_base_box = ttk.Combobox(left, textvariable=self.mb_base_var,
                                        width=24, state="readonly")
        self.mb_base_box.pack(fill="x")
        self.mb_base_box.bind("<<ComboboxSelected>>", lambda e: self._mb_switch_base())
        brow = tk.Frame(left)
        brow.pack(fill="x", pady=2)
        tk.Button(brow, text="Подключить базу…", command=self._mb_connect_base).pack(side="left")
        tk.Button(brow, text="Объединить с базой…", command=self._mb_merge_base).pack(side="left", padx=2)

        tk.Label(left, text="Категории:").pack(anchor="w", pady=(6, 0))
        frow = tk.Frame(left)
        frow.pack(fill="x")
        self.mb_cat_filter_var = tk.StringVar(value=self.mb_cat_filter)
        for v in ("активные", "архивные", "все"):
            tk.Radiobutton(frow, text=v, value=v, variable=self.mb_cat_filter_var,
                           command=self._mb_fill_categories).pack(side="left")
        srow = tk.Frame(left)
        srow.pack(fill="x", pady=2)
        self.mb_cat_search_var = tk.StringVar(value="")
        e_cat_search = tk.Entry(srow, textvariable=self.mb_cat_search_var, width=20)
        e_cat_search.pack(side="left")
        set_placeholder(e_cat_search, "Поиск по категориям")
        add_tooltip(e_cat_search, "Найдите категорию по названию.")
        b_cat_find = tk.Button(srow, text="Найти", command=self._mb_fill_categories)
        b_cat_find.pack(side="left", padx=2)
        add_tooltip(b_cat_find, "Отфильтровать дерево категорий по строке поиска.")

        # дерево: категории (с раздельными счётчиками) → фрагменты
        self.mb_cat_list = ttk.Treeview(left, show="tree", height=16,
                                        selectmode="browse")
        self.mb_cat_list.column("#0", width=280)
        self.mb_cat_list.pack(fill="both", expand=True, pady=2)
        self.mb_cat_list.bind("<ButtonRelease-1>", self._mb_cat_tree_click)
        self.mb_cat_list.bind("<Motion>", self._mb_cat_tree_motion)
        self.mb_cat_list.bind("<Leave>", lambda e: self._mb_tooltip_hide())
        crow = tk.Frame(left)
        crow.pack(fill="x")
        b_new = tk.Button(crow, text="Новая…", command=self._mb_new_category_base)
        b_new.pack(side="left")
        add_tooltip(b_new, "Создать новую категорию базы маркеров.")
        b_ren = tk.Button(crow, text="Переименовать", command=self._mb_rename_category_base)
        b_ren.pack(side="left", padx=2)
        add_tooltip(b_ren, "Переименовать выбранную категорию (её ID и "
                           "фрагменты сохраняются).")
        crow2 = tk.Frame(left)
        crow2.pack(fill="x", pady=2)
        b_arch = tk.Button(crow2, text="Архивировать", command=self._mb_archive_cat_base)
        b_arch.pack(side="left")
        add_tooltip(b_arch, "Скрыть категорию из рабочего списка, не удаляя "
                            "её данные с диска.")
        b_rest = tk.Button(crow2, text="Восстановить", command=self._mb_restore_cat_base)
        b_rest.pack(side="left", padx=2)
        add_tooltip(b_rest, "Вернуть архивную категорию в рабочий список.")
        crow2b = tk.Frame(left)
        crow2b.pack(fill="x", pady=2)
        b_catsync = tk.Button(crow2b, text="Синхронизировать категории",
                              command=self._mb_category_sync_window)
        b_catsync.pack(side="left")
        add_tooltip(b_catsync, "Синхронизация имён категорий и папок в обе "
                               "стороны: переименование на диске, новые "
                               "папки, конфликты. Только с предпросмотром и "
                               "подтверждением; category_id не меняется.")
        b_catscan = tk.Button(crow2b, text="Сканировать файлы фрагментов",
                              command=self._mb_category_scan_window)
        b_catscan.pack(side="left", padx=2)
        add_tooltip(b_catscan, "Скан папок категорий (в т.ч. cat-…): новые "
                               "папки, новые/изменённые/удалённые/переиме-"
                               "нованные файлы фрагментов. Только "
                               "предпросмотр и подтверждение.")
        b_catfrom = tk.Button(crow2b, text="Категория из папки…",
                              command=self._mb_cat_new_from_folder)
        b_catfrom.pack(side="left", padx=2)
        add_tooltip(b_catfrom, "Создать категорию из существующей папки "
                               "(предпросмотр → подтверждение, цвет "
                               "назначается автоматически).")
        crow3 = tk.Frame(left)
        crow3.pack(fill="x")
        b_rmui = tk.Button(crow3, text="Удалить из интерфейса",
                           command=self._mb_remove_from_ui_cat)
        b_rmui.pack(side="left")
        add_tooltip(b_rmui, "Убрать категорию из списка станка. Данные базы "
                            "на диске не удаляются.")
        b_purge = tk.Button(crow3, text="Удалить с диска…",
                            command=self._mb_purge_cat_base)
        b_purge.pack(side="left", padx=2)
        add_tooltip(b_purge, "Окончательное удаление папки категории с диска "
                             "(двойное подтверждение).")
        crow4 = tk.Frame(left)
        crow4.pack(fill="x", pady=2)
        b_exp = tk.Button(crow4, text="Экспорт категории…", command=self._mb_export_cat)
        b_exp.pack(side="left")
        add_tooltip(b_exp, "Сохранить фрагменты категории в JSONL или CSV.")
        b_imp = tk.Button(crow4, text="Импорт в категорию…",
                          command=self._mb_import_to_cat)
        b_imp.pack(side="left", padx=2)
        add_tooltip(b_imp, "Загрузить список слов или фраз в выбранную "
                           "категорию (TXT/CSV/JSONL, кодировки, рифмовочные "
                           "группы — тип выбирается в диалоге).")
        b_rg = tk.Button(crow4, text="Рифмовочные группы…",
                         command=self._mb_rhyme_groups_window)
        b_rg.pack(side="left", padx=2)
        add_tooltip(b_rg, "Рифмовочные группы: участники — только справочник; "
                          "подтверждённая пара появляется в контексте "
                          "(конец строки, строфа, расстояние).")

        # --- центральная панель: фрагменты
        mid = tk.Frame(parent)
        mid.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        tk.Label(mid, text="Фрагменты категории:").pack(anchor="w")
        uprow = tk.Frame(mid)
        uprow.pack(fill="x", pady=(2, 0))
        b_save_frag = tk.Button(uprow, text="Сохранить фрагменты в базу",
                                command=self._mb_save_marked_fragments)
        b_save_frag.pack(side="left")
        add_tooltip(b_save_frag, "Добавить размеченные фрагменты текущего текста "
                                 "в активную базу маркеров (без дубликатов).")
        b_idx = tk.Button(uprow, text="Обновить индекс",
                          command=self._mb_rebuild_index)
        b_idx.pack(side="left", padx=2)
        add_tooltip(b_idx, "Повторно просканировать выбранные источники и "
                           "пересчитать использования фрагментов.")
        b_stat = tk.Button(uprow, text="Обновить статистику",
                           command=self._mb_refresh_all)
        b_stat.pack(side="left", padx=2)
        add_tooltip(b_stat, "Пересчитать счётчики категорий и фрагментов "
                            "по текущему индексу.")
        b_all = tk.Button(uprow, text="Обновить всё",
                          command=self._mb_refresh_everything)
        b_all.pack(side="left", padx=2)
        add_tooltip(b_all, "Пересобрать индекс и обновить все панели базы.")
        srow2 = tk.Frame(mid)
        srow2.pack(fill="x")
        self.mb_frag_search_var = tk.StringVar(value="")
        e_frag_search = tk.Entry(srow2, textvariable=self.mb_frag_search_var, width=24)
        e_frag_search.pack(side="left")
        set_placeholder(e_frag_search, "Поиск по фрагментам")
        add_tooltip(e_frag_search, "Найдите фрагмент по слову, фразе или заметке.")
        # debounce (задача 15): серия нажатий даёт одну перерисовку списка
        e_frag_search.bind("<KeyRelease>", lambda e: self._debounce(
            "mb_frag_search", 250, self._mb_fill_fragments))
        b_frag_find = tk.Button(srow2, text="Поиск", command=self._mb_fill_fragments)
        b_frag_find.pack(side="left", padx=2)
        add_tooltip(b_frag_find, "Отфильтровать фрагменты категории по строке поиска.")
        self.mb_exact_var = tk.BooleanVar(value=False)
        tk.Checkbutton(srow2, text="точное", variable=self.mb_exact_var,
                       command=self._mb_fill_fragments).pack(side="left")
        # статус фрагментов: активные / архивные / все (задача 15, §14)
        self.mb_frag_status_var = tk.StringVar(value="активные")
        for v in ("активные", "архивные", "все"):
            rb = tk.Radiobutton(srow2, text=v, value=v,
                                variable=self.mb_frag_status_var,
                                command=self._mb_fill_fragments)
            rb.pack(side="left")
            add_tooltip(rb, "Показать фрагменты со статусом «%s»." % v)
        tk.Label(srow2, text="вердикт:").pack(side="left", padx=(6, 0))
        self.mb_verdict_var = tk.StringVar(value=self.mb_verdict_filter)
        cb_verdict = ttk.Combobox(srow2, textvariable=self.mb_verdict_var, width=11,
                                  state="readonly", values=["все"] + VERDICTS)
        cb_verdict.pack(side="left", padx=2)
        # ttk.Combobox не поддерживает опцию command — событие выбора
        cb_verdict.bind("<<ComboboxSelected>>", lambda e: self._mb_fill_fragments())
        add_tooltip(cb_verdict, "Показать фрагменты только из произведений "
                                "с выбранным вердиктом.")
        tk.Label(srow2, text="сортировка:").pack(side="left", padx=(6, 0))
        self.mb_sort_combo = ttk.Combobox(srow2, width=12, state="readonly",
                                          values=["алфавит", "использования",
                                                  "произведения", "дата правки"])
        self.mb_sort_combo.set("алфавит")
        self.mb_sort_combo.pack(side="left", padx=2)
        self.mb_sort_combo.bind("<<ComboboxSelected>>", lambda e: self._mb_fill_fragments())
        self.mb_frag_count_label = tk.Label(mid, text="", anchor="w")
        self.mb_frag_count_label.pack(fill="x")

        self.mb_frag_list = tk.Listbox(mid, exportselection=False,
                                       font=self._list_font())
        self.mb_frag_list.pack(fill="both", expand=True, pady=2)
        self.mb_frag_list.bind("<<ListboxSelect>>", lambda e: self._mb_select_frag())
        self.mb_frag_list.bind("<Double-Button-1>", lambda e: self._mb_open_frag_stats())
        self.mb_frag_list.bind("<Motion>", self._mb_frag_list_motion)
        self.mb_frag_list.bind("<Leave>", lambda e: self._mb_tooltip_hide())
        frow2 = tk.Frame(mid)
        frow2.pack(fill="x")
        b_add = tk.Button(frow2, text="Добавить…", command=self._mb_add_fragment)
        b_add.pack(side="left")
        add_tooltip(b_add, "Добавить слово или фразу в выбранную категорию.")
        b_edit = tk.Button(frow2, text="Изменить…", command=self._mb_edit_fragment)
        b_edit.pack(side="left", padx=2)
        add_tooltip(b_edit, "Изменить текст, тип или заметку фрагмента.")
        b_rm = tk.Button(frow2, text="Удалить из категории",
                         command=self._mb_remove_fragment)
        b_rm.pack(side="left", padx=2)
        add_tooltip(b_rm, "Пометить фрагмент неактивным (данные не стираются).")
        frow3 = tk.Frame(mid)
        frow3.pack(fill="x", pady=2)
        b_move = tk.Button(frow3, text="Переместить в…", command=self._mb_move_fragment)
        b_move.pack(side="left")
        add_tooltip(b_move, "Перенести фрагмент в другую категорию.")
        b_merge = tk.Button(frow3, text="Объединить с…", command=self._mb_merge_fragment)
        b_merge.pack(side="left", padx=2)
        add_tooltip(b_merge, "Добавить вариант написания (алиас) к фрагменту.")
        b_find = tk.Button(frow3, text="Найти в датасете",
                           command=self._mb_find_in_dataset)
        b_find.pack(side="left", padx=2)
        add_tooltip(b_find, "Показать произведения, где встречается фрагмент "
                            "(окно «Использование фрагмента»).")

        # --- редактор фрагментов (задача 15, §10–§19) ---------------------
        erow = tk.Frame(mid)
        erow.pack(fill="x", pady=(4, 0))
        b_add_frag = tk.Button(erow, text="Добавить фрагмент…",
                               command=self._mb_add_fragment_dialog)
        b_add_frag.pack(side="left")
        add_tooltip(b_add_frag, "Добавить слово или фразу: категория, тип, "
                                "полярность, заметка, источник, активность.")
        b_add_cat = tk.Button(erow, text="Добавить в категорию…",
                              command=self._mb_add_to_category)
        b_add_cat.pack(side="left", padx=2)
        add_tooltip(b_add_cat, "Добавить фрагмент ещё и в другую категорию. "
                               "Текст не дублируется — создаётся связь.")
        b_transfer = tk.Button(erow, text="Перенести в категорию…",
                               command=self._mb_transfer_category)
        b_transfer.pack(side="left", padx=2)
        add_tooltip(b_transfer, "Перенести фрагмент: добавить связь с новой "
                                "категорией и убрать старую (после подтверждения).")
        b_del_frag = tk.Button(erow, text="Удалить…",
                               command=self._mb_delete_menu)
        b_del_frag.pack(side="left", padx=2)
        add_tooltip(b_del_frag, "Удалить фрагмент из текущей категории, из всех "
                                "категорий или окончательно (с подтверждением).")
        erow2 = tk.Frame(mid)
        erow2.pack(fill="x", pady=2)
        b_arch_frag = tk.Button(erow2, text="Архивировать",
                                command=self._mb_archive_frag)
        b_arch_frag.pack(side="left")
        add_tooltip(b_arch_frag, "Архивировать фрагмент: он не участвует в "
                                 "автоанализе и активных счётчиках, но остаётся на диске.")
        b_restore_frag = tk.Button(erow2, text="Восстановить",
                                   command=self._mb_restore_frag)
        b_restore_frag.pack(side="left", padx=2)
        add_tooltip(b_restore_frag, "Вернуть архивный фрагмент в активные.")
        b_bulk = tk.Button(erow2, text="Массово…",
                           command=self._mb_bulk_menu)
        b_bulk.pack(side="left", padx=2)
        add_tooltip(b_bulk, "Массовые операции над выбранными фрагментами "
                            "(Ctrl+клик / Shift+клик): добавить в категорию, "
                            "архивировать, восстановить, экспортировать, проверить дубликаты.")
        b_adv_search = tk.Button(erow2, text="Расширенный поиск…",
                                 command=self._mb_adv_search_dialog)
        b_adv_search.pack(side="left", padx=2)
        add_tooltip(b_adv_search, "Поиск по тексту, категории, полярности, "
                                  "источнику, типу, статусу и использованию.")

        # --- правая панель: карточка фрагмента
        right = tk.Frame(parent)
        right.pack(side="left", fill="y", padx=4, pady=4)
        tk.Label(right, text="Фрагмент:").pack(anchor="w")
        self.mb_frag_text = tk.Entry(right, width=30)
        self.mb_frag_text.pack(fill="x")
        set_placeholder(self.mb_frag_text, "Введите слово или фразу")
        add_tooltip(self.mb_frag_text, "Слово или фраза фрагмента. "
                                       "Пустое поле — добавить новый.")
        tk.Label(right, text="Тип:").pack(anchor="w", pady=(4, 0))
        self.mb_kind_var = tk.StringVar(value="слово")
        cb_kind = ttk.Combobox(right, textvariable=self.mb_kind_var, width=12,
                               state="readonly", values=["слово", "фраза"])
        cb_kind.pack(anchor="w")
        add_tooltip(cb_kind, "Слово ищется целиком, фраза — по словам подряд.")
        tk.Label(right, text="Источник:").pack(anchor="w", pady=(4, 0))
        self.mb_source_entry = tk.Entry(right, width=30)
        self.mb_source_entry.pack(fill="x")
        set_placeholder(self.mb_source_entry, "Откуда взят фрагмент")
        add_tooltip(self.mb_source_entry, "Необязательная пометка источника "
                                          "(например: manual, markup).")
        tk.Label(right, text="Заметка:").pack(anchor="w", pady=(4, 0))
        self.mb_note = tk.Text(right, width=30, height=4, wrap="word")
        self.mb_note.pack(fill="x")
        set_placeholder_overlay(self.mb_note, "Необязательная заметка о фрагменте")
        add_tooltip(self.mb_note, "Необязательная заметка о фрагменте.")
        self.mb_stats_label = tk.Label(right, text="", anchor="w", justify="left")
        self.mb_stats_label.pack(fill="x", pady=4)
        b_save_frag2 = tk.Button(right, text="Добавить / Изменить",
                                 command=self._mb_save_fragment)
        b_save_frag2.pack(fill="x", pady=2)
        add_tooltip(b_save_frag2, "Сохранить фрагмент в выбранную категорию.")
        b_stats = tk.Button(right, text="Статистика…",
                            command=self._mb_open_frag_stats)
        b_stats.pack(fill="x", pady=2)
        add_tooltip(b_stats, "Окно «Использование фрагмента»: произведения, "
                             "вердикты и переход к тексту.")

        self._mb_fill_base_box()
        self._mb_fill_categories()

    def _mb_fill_base_box(self):
        if self.mb_base_box is None:
            return
        bases = mb.list_marker_bases(MARKER_BASES_DIR)
        names = [b.get("name") or b.get("id") for b in bases]
        self.mb_base_box["values"] = names
        if self.mb_base is not None:
            cur = self.mb_base.meta.get("name") or self.mb_base.meta.get("id")
            if cur in names:
                self.mb_base_var.set(cur)
            else:
                self.mb_base_var.set("")
        elif names:
            self.mb_base_var.set(names[0])

    def _mb_switch_base(self):
        name = self.mb_base_var.get()
        if not name:
            return
        root = None
        for b in mb.list_marker_bases(MARKER_BASES_DIR):
            if (b.get("name") or b.get("id")) == name:
                root = Path(b.get("_dir"))
                break
        if root is None:
            return
        try:
            self.mb_base = mb.MarkerBase(root)
            self.mb_cat_sel = None
            self.mb_frag_sel = None
            self._save_settings()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._flash_status("База маркеров: %s" % name)
        except Exception as exc:
            self._flash_status("Ошибка базы: %s" % exc)

    def _mb_connect_base(self):
        """Подключить существующую базу (папка с base.json) или создать новую."""
        src = filedialog.askdirectory(title="Папка базы маркеров",
                                      parent=self.base_win)
        if not src:
            return
        root = Path(src)
        try:
            if (root / "base.json").exists():
                self.mb_base = mb.MarkerBase(root)
            else:
                self.mb_base = mb.MarkerBase.create(root, name=root.name)
            self._save_settings()
            self._mb_fill_base_box()
            self._mb_fill_categories()
            self._flash_status("База подключена: %s" % root.name)
        except Exception as exc:
            messagebox.showerror("База маркеров", str(exc), parent=self.base_win)

    def _mb_merge_base(self):
        """Объединить другую базу с активной: категории по stable ID или
        нормализованному имени, фрагменты — дедуп по (category_id, normalized)."""
        if self.mb_base is None:
            return
        src = filedialog.askdirectory(title="Папка базы для объединения",
                                      parent=self.base_win)
        if not src:
            return
        src_root = Path(src)
        if not (src_root / "base.json").exists():
            messagebox.showwarning("Объединение",
                                   "В папке нет base.json — это не база маркеров.",
                                   parent=self.base_win)
            return
        ask = tk.Toplevel(self.base_win)
        ask.title("Объединение баз")
        activate_window(ask, self.base_win)
        tk.Label(ask, text="Конфликт имён категорий:").pack(padx=12, pady=4)
        strategy = tk.StringVar(value="merge")
        for val, label in (("merge", "объединить"), ("rename", "переименовать"),
                           ("separate", "создать отдельную"), ("skip", "пропустить")):
            tk.Radiobutton(ask, text=label, value=val,
                           variable=strategy).pack(anchor="w", padx=20)

        def go():
            try:
                source = mb.MarkerBase(src_root)
                rep = mb.merge_bases(self.mb_base, source, conflict=strategy.get())
                ask.destroy()
                self._mb_mark_index_dirty()
                self._mb_fill_categories()
                self._mb_fill_fragments()
                messagebox.showinfo(
                    "Объединение баз",
                    "Категорий создано: %d, слито: %d, пропущено: %d\n"
                    "Фрагментов добавлено: %d, дублей пропущено: %d" % (
                        rep["categories_created"], rep["categories_merged"],
                        rep["categories_skipped"], rep["fragments_added"],
                        rep["fragments_skipped"]),
                    parent=self.base_win)
                self._flash_status("База объединена: +%d фрагментов"
                                   % rep["fragments_added"])
            except Exception as exc:
                messagebox.showerror("Объединение", str(exc), parent=ask)
        tk.Button(ask, text="Объединить", command=go).pack(pady=6)

    def _mb_cat_by_sel(self):
        if self.mb_base is None or self.mb_cat_list is None:
            return None
        try:
            sel = self.mb_cat_list.selection()
        except Exception:
            sel = ()
        if sel:
            iid = sel[0]
            if iid.startswith("cat:"):
                return self.mb_base.get_category(iid[4:])
            if iid.startswith("frag:"):
                f = self._mb_find_fragment_any(iid[5:])
                if f is not None:
                    return self.mb_base.get_category(f.get("category_id"))
        if self.mb_cat_sel:
            return self.mb_base.get_category(self.mb_cat_sel)
        return None

    def _mb_index_ready(self):
        """Индекс вхождений построен и актуален (файл есть и не помечен
        устаревшим после изменения базы)."""
        if self.mb_dataset is None:
            return False
        try:
            if not self.mb_dataset.index_file.exists():
                return False
            return not bool(getattr(self, "_mb_index_dirty", False))
        except Exception:
            return False

    def _mb_usage_cache_key(self):
        """Ключ кэша использования: mtime индекса + источники + ревизия базы."""
        try:
            st = self.mb_dataset.index_file.stat()
            idx_key = (st.st_mtime_ns, st.st_size)
        except Exception:
            idx_key = None
        try:
            src_key = tuple(sorted(self._mb_active_source_ids() or []))
        except Exception:
            src_key = None
        try:
            base_key = id(self.mb_base)
        except Exception:
            base_key = None
        return (idx_key, src_key, base_key, bool(self._mb_index_dirty))

    def _mb_active_source_ids(self):
        """Фильтр источников: если в списке «Источники текстов» что-то
        выделено — считаем только по этим источникам; иначе None (все
        включённые источники активного датасета)."""
        lb = getattr(self, "mb_src_list", None)
        if lb is None or self.mb_dataset is None:
            return None
        try:
            if not lb.winfo_exists():
                return None
            pos = lb.curselection()
        except Exception:
            return None
        if not pos:
            return None
        entries = getattr(self, "mb_src_entries", [])
        ids = [entries[i].get("id") for i in pos
               if 0 <= i < len(entries)]
        return [i for i in ids if i] or None

    def _mb_category_usage(self):
        """{cat_id: {fragment_count, fragment_usage_count, occurrence_count,
        works_count}} — раздельные величины (ТЗ раздел 2). fragment_count
        всегда из БАЗЫ маркеров, usage — из индекса активного датасета."""
        out = {}
        if self.mb_base is None:
            return out
        if self.mb_dataset is None:
            for cat in self.mb_base.categories():
                act = [f for f in self.mb_base.fragments(cat["id"])
                       if f.get("active", True)]
                out[cat["id"]] = {"fragment_count": len(act),
                                  "fragment_usage_count": 0,
                                  "occurrence_count": 0, "works_count": 0}
            return out
        try:
            with perf.span("ui.category_usage"):
                return self.mb_dataset.category_usage(
                    self.mb_base, source_ids=self._mb_active_source_ids())
        except Exception:
            for cat in self.mb_base.categories():
                act = [f for f in self.mb_base.fragments(cat["id"])
                       if f.get("active", True)]
                out[cat["id"]] = {"fragment_count": len(act),
                                  "fragment_usage_count": 0,
                                  "occurrence_count": 0, "works_count": 0}
            return out

    @perf_timed("ui.fill_categories")
    def _mb_fill_categories(self):
        if self.mb_cat_list is None or self.mb_base is None:
            return
        try:
            if not self.mb_cat_list.winfo_exists():
                return
        except Exception:
            return
        try:
            self.mb_cat_list.delete(*self.mb_cat_list.get_children())
        except Exception:
            pass
        filt = self.mb_cat_filter_var.get() if self.mb_cat_filter_var \
            else self.mb_cat_filter
        query = mb.normalize_fragment(
            self.mb_cat_search_var.get() if self.mb_cat_search_var else "")
        self.mb_cat_entries = []
        usage_map = self._mb_usage_map()
        cu = self._mb_category_usage()
        index_ready = self._mb_index_ready()
        for cat in self.mb_base.categories():
            archived = bool(cat.get("archived")) or not cat.get("active", True)
            if filt == "активные" and archived:
                continue
            if filt == "архивные" and not archived:
                continue
            if query and query not in mb.normalize_fragment(cat.get("name", "")):
                continue
            info = cu.get(cat["id"]) or {}
            frag_count = int(info.get("fragment_count", 0))
            if index_ready:
                label = "%s — %d фрагм. · %d исп. · %d произв." % (
                    cat.get("name", "?"), frag_count,
                    int(info.get("occurrence_count", 0)),
                    int(info.get("works_count", 0)))
            else:
                label = "%s — %d фрагм. · индекс не обновлён" % (
                    cat.get("name", "?"), frag_count)
            if cat.get("missing"):
                label = "[папка отсутствует] " + label
            if archived:
                label = "[архив] " + label
            iid = "cat:" + cat["id"]
            self.mb_cat_list.insert("", "end", iid=iid, text=label,
                                    open=(cat["id"] == self.mb_cat_sel))
            self.mb_cat_entries.append(cat)
            # дети: ВСЕ активные фрагменты категории (нулевые не скрываются)
            frags = [f for f in self.mb_base.fragments(cat["id"])
                     if f.get("active", True)]
            for f in frags[:500]:
                self.mb_cat_list.insert(iid, "end", iid="frag:" + str(f.get("id")),
                                        text=self._mb_frag_line(f, index_ready,
                                                                usage_map))
            if len(frags) > 500:
                self.mb_cat_list.insert(iid, "end",
                                        text="… ещё %d фрагментов" % (len(frags) - 500))
        # выбранная категория — прежняя, если видна, иначе первая
        cur = None
        if self.mb_cat_sel:
            for c in self.mb_cat_entries:
                if c["id"] == self.mb_cat_sel:
                    cur = c["id"]
                    break
        if cur is None and self.mb_cat_entries:
            cur = self.mb_cat_entries[0]["id"]
        if cur is not None:
            self.mb_cat_sel = cur
            try:
                self.mb_cat_list.selection_set("cat:" + cur)
                self.mb_cat_list.item("cat:" + cur, open=True)
            except Exception:
                pass
        else:
            self.mb_cat_sel = None
        self._mb_fill_fragments()

    def _mb_select_cat(self):
        cat = self._mb_cat_by_sel()
        self.mb_cat_sel = cat["id"] if cat else None
        self.mb_frag_sel = None
        self._mb_fill_fragments()

    def _mb_usage_map(self):
        """fragment_id -> usage (ТЗ раздел 5) по активным источникам.
        Вычисляется один раз на отрисовку списка (не на каждый фрагмент) и
        кэшируется на уровне приложения (задача 15)."""
        if self.mb_dataset is None:
            return {}
        try:
            with perf.span("ui.usage_map"):
                return self.mb_dataset.fragment_usage_map(
                    source_ids=self._mb_active_source_ids())
        except Exception:
            return {}

    def _mb_frag_line(self, f, index_ready=True, usage_map=None):
        """Строка фрагмента для дерева/списка (ТЗ разделы 4, 15)."""
        if usage_map is None:
            usage_map = self._mb_usage_map()
        usage = (usage_map or {}).get(f.get("id")) or {}
        total = int(usage.get("total_occurrences", 0))
        works = int(usage.get("works_count", 0))
        kind = "ф" if f.get("kind") == "phrase" else "с"
        if index_ready:
            tail = (" · %d исп. · %d произв." % (total, works)
                    if total else " · не найден")
        else:
            tail = ""
        return "[%s] %s%s" % (kind, f.get("text"), tail)

    def _mb_find_fragment_any(self, frag_id):
        """Найти фрагмент по id (кэш базы, без обхода категорий с диска)."""
        if self.mb_base is None or not frag_id:
            return None
        try:
            return self.mb_base.find_fragment_by_id(frag_id)
        except Exception:
            return None

    def _mb_cat_tree_click(self, event=None):
        """Клик по дереву: категория — выбрать/раскрыть (повторный клик —
        свернуть); фрагмент — открыть окно «Использование фрагмента».
        Поле поиска не очищается (ТЗ раздел 4)."""
        if self.mb_cat_list is None or self.mb_base is None:
            return
        iid = None
        if event is not None:
            try:
                iid = self.mb_cat_list.identify_row(event.y)
            except Exception:
                iid = None
        if not iid:
            try:
                sel = self.mb_cat_list.selection()
            except Exception:
                sel = ()
            iid = sel[0] if sel else None
        if not iid:
            return
        if iid.startswith("cat:"):
            cat_id = iid[4:]
            if self.mb_cat_sel == cat_id:
                # повторный клик — свернуть/раскрыть
                try:
                    is_open = bool(self.mb_cat_list.item(iid, "open"))
                    self.mb_cat_list.item(iid, open=not is_open)
                except Exception:
                    pass
                return
            self.mb_cat_sel = cat_id
            self.mb_frag_sel = None
            try:
                self.mb_cat_list.item(iid, open=True)
                self.mb_cat_list.selection_set(iid)
            except Exception:
                pass
            self._mb_fill_fragments()
        elif iid.startswith("frag:"):
            f = self._mb_find_fragment_any(iid[5:])
            if f is None:
                return
            self.mb_cat_sel = f.get("category_id") or self.mb_cat_sel
            self.mb_frag_sel = f.get("id")
            self._mb_tooltip_hide()
            self._mb_stats_window(f)

    def _mb_cat_tree_motion(self, event=None):
        """Наведение на фрагмент в дереве → tooltip со статистикой (ТЗ
        раздел 6). Наведение не меняет выбранную категорию и текст."""
        if self.mb_cat_list is None or event is None:
            return
        try:
            iid = self.mb_cat_list.identify_row(event.y)
        except Exception:
            iid = None
        if not iid or not iid.startswith("frag:"):
            self._mb_tooltip_hide()
            return
        f = self._mb_find_fragment_any(iid[5:])
        if f is None:
            self._mb_tooltip_hide()
            return
        self._mb_tooltip_show(self._mb_frag_tooltip_text(f),
                              event.x_root, event.y_root)

    def _mb_frag_list_motion(self, event=None):
        """Tooltip для списка фрагментов центральной панели."""
        if self.mb_frag_list is None or event is None:
            return
        try:
            idx = self.mb_frag_list.nearest(event.y)
        except Exception:
            idx = -1
        entries = getattr(self, "mb_frag_entries", [])
        if idx is None or idx < 0 or idx >= len(entries):
            self._mb_tooltip_hide()
            return
        self._mb_tooltip_show(self._mb_frag_tooltip_text(entries[idx]),
                              event.x_root, event.y_root)

    @perf_timed("ui.frag_tooltip")
    def _mb_frag_tooltip_text(self, f):
        """Текст tooltip фрагмента (ТЗ раздел 6)."""
        cat = (self.mb_base.get_category(f.get("category_id"))
               if self.mb_base else None) or {}
        lines = ["Фрагмент: %s" % f.get("text", ""),
                 "Категория: %s" % cat.get("name", "?")]
        if not self._mb_index_ready():
            lines += ["Фрагмент есть в базе.",
                      "Индекс использования ещё не построен.",
                      "Нажмите «Обновить индекс»."]
            return "\n".join(lines)
        u = (self._mb_usage_map().get(f.get("id")) or {})
        lines += ["В текущих источниках:",
                  "Использований: %d" % int(u.get("total_occurrences", 0)),
                  "Произведений: %d" % int(u.get("works_count", 0)),
                  "ИИ: %d" % int(u.get("ai_occurrences", 0)),
                  "Человек: %d" % int(u.get("human_occurrences", 0)),
                  "На разбор: %d" % int(u.get("review_occurrences", 0))]
        return "\n".join(lines)

    def _mb_tooltip_show(self, text, x_root, y_root):
        """Всплывающая подсказка (Toplevel без рамки, не окно)."""
        self._mb_tooltip_hide()
        if not text:
            return
        try:
            tip = tk.Toplevel(self.root)
            tip.wm_overrideredirect(True)
            tip.wm_geometry("+%d+%d" % (int(x_root) + 14, int(y_root) + 14))
            tk.Label(tip, text=text, justify="left", background="#FFFFE0",
                     foreground="#000000", relief="solid", borderwidth=1,
                     padx=6, pady=4).pack()
            self._mb_tooltip = tip
        except Exception:
            self._mb_tooltip = None

    def _mb_tooltip_hide(self):
        tip = getattr(self, "_mb_tooltip", None)
        if tip is not None:
            try:
                tip.destroy()
            except Exception:
                pass
            self._mb_tooltip = None

    def _mb_refresh_everything(self):
        """«Обновить всё»: пересобрать индекс и обновить все панели."""
        if self.mb_dataset is not None and self.mb_base is not None:
            try:
                self.mb_dataset.build_index(self.mb_base)
                self._mb_index_dirty = False
            except Exception as exc:
                messagebox.showerror("Индекс", str(exc), parent=self.root)
                return
        self._mb_refresh_all()
        self._flash_status("Индекс и статистика обновлены")

    def _mb_new_category_base(self):
        if self.mb_base is None:
            return
        name = simpledialog.askstring("Новая категория", "Название:",
                                      parent=self.root)
        if not name or not name.strip():
            return
        try:
            cat = self.mb_base.add_category(name.strip(),
                                            PALETTE[len(self.mb_base.categories()) % len(PALETTE)])
            # категория становится и категорией станка (если ещё нет)
            if not any(c.get("name") == cat["name"] for c in self.cats):
                self.cats.append({"name": cat["name"], "color": cat["color"],
                                  "id": cat["id"]})
                self._save_settings()
                self._refresh_categories()
            self._mb_fill_categories()
        except Exception as exc:
            messagebox.showerror("Категория", str(exc), parent=self.root)

    # --- Задача 17: синхронизация имён категорий и папок --------------------

    def _mb_sync_cats_from_base(self, add_missing=False):
        """Подтянуть имена/цвета категорий из базы маркеров в станок
        (по стабильному category_id) и сохранить настройки.
        add_missing=True — новые категории базы добавляются в список станка
        (после подтверждения синхронизации / создания из папки)."""
        if self.mb_base is None:
            return 0
        changed = 0
        for c in self.cats:
            cat = None
            if c.get("id"):
                cat = self.mb_base.get_category(c["id"])
            if cat is None:
                continue
            if cat.get("name") and c.get("name") != cat.get("name"):
                c["name"] = cat["name"]
                changed += 1
            if cat.get("color") and c.get("color") != cat.get("color"):
                c["color"] = cat["color"]
                changed += 1
        if add_missing:
            known = {c.get("id") for c in self.cats if c.get("id")}
            names = {mb.normalize_fragment(c.get("name", "")) for c in self.cats}
            for cat in self.mb_base.categories():
                if cat.get("archived") or not cat.get("active", True):
                    continue
                if cat.get("id") in known:
                    continue
                if mb.normalize_fragment(cat.get("name", "")) in names:
                    continue
                self.cats.append({"name": cat.get("name", "?"),
                                  "color": cat.get("color", "#CCCCCC"),
                                  "id": cat.get("id")})
                known.add(cat.get("id"))
                changed += 1
        if changed:
            try:
                self._save_settings()
                self._refresh_categories()
            except Exception:
                pass
        return changed

    def _mb_cat_sync_detect(self, direction="both"):
        """Предпросмотр синхронизации категорий (ничего не меняет)."""
        if self.mb_base is None:
            return {"status": "error", "items": [], "renames": [],
                    "new_folders": [], "missing": [], "conflicts": [],
                    "applied": [], "warnings": ["база маркеров не подключена"],
                    "errors": [], "direction": direction}
        try:
            return self.mb_base.sync_category_names(preview=True,
                                                    direction=direction)
        except Exception as exc:
            return {"status": "error", "items": [], "renames": [],
                    "new_folders": [], "missing": [], "conflicts": [],
                    "applied": [], "warnings": [], "errors": [str(exc)],
                    "direction": direction}

    def _mb_cat_sync_text(self, res):
        """Текст предпросмотра синхронизации категорий."""
        lines = []
        renames = res.get("renames") or []
        if renames:
            lines.append("Переименование папки:")
            for r in renames:
                lines.append("  %s → %s" % (r.get("old_folder"),
                                            r.get("new_folder")))
                if r.get("name_equals_folder"):
                    lines.append("    имя категории: %s → %s" % (
                        r.get("old_name"), r.get("new_name")))
                else:
                    lines.append("    имя категории: %s (не меняется)" % (
                        r.get("old_name")))
                lines.append("    category_id: %s (сохраняется)" % (
                    r.get("category_id")))
            lines.append("")
        news = res.get("new_folders") or []
        if news:
            lines.append("Новая папка:")
            for n in news:
                lines.append("  %s — файлов: %d, фрагментов: %d" % (
                    n.get("folder"), len(n.get("files") or []),
                    int(n.get("fragments") or 0)))
                if n.get("unknown"):
                    lines.append("    неизвестные файлы: %s" % (
                        ", ".join(n["unknown"])))
                lines.append("    добавить как категорию можно кнопкой "
                             "«Добавить новые папки»")
            lines.append("")
        confs = res.get("conflicts") or []
        if confs:
            lines.append("Конфликт имени папки и category.json:")
            for c in confs:
                lines.append("  Папка: «%s»" % c.get("new_folder"))
                lines.append("  category.json: «%s»" % c.get("old_name"))
                lines.append("  category_id: %s" % c.get("category_id"))
                lines.append("  (решение — кнопкой «Решить конфликт…»)")
            lines.append("")
        miss = res.get("missing") or []
        if miss:
            lines.append("Отсутствующая папка (категория НЕ удаляется):")
            for m in miss:
                lines.append("  %s (%s)" % (m.get("name"),
                                            m.get("category_id")))
            lines.append("")
        if not lines:
            lines.append("Изменений нет.")
        if res.get("errors"):
            lines.append("")
            lines.append("Ошибки:")
            lines.extend("  %s" % e for e in res["errors"])
        return "\n".join(lines)

    def _mb_cat_sync_refresh_preview(self, direction=None):
        """Пересчитать предпросмотр в окне синхронизации."""
        if self._cat_sync_preview_box is None:
            return None
        direction = direction or (self._cat_sync_mode_var.get()
                                  if self._cat_sync_mode_var else "both")
        res = self._mb_cat_sync_detect(direction)
        self._cat_sync_last = res
        txt = self._mb_cat_sync_text(res)
        try:
            self._cat_sync_preview_box.delete("1.0", "end")
            self._cat_sync_preview_box.insert("1.0", txt)
        except Exception:
            pass
        return res

    def _mb_cat_sync_apply(self, create_new=False, direction=None):
        """Применить синхронизацию категорий (только по кнопке)."""
        if self.mb_base is None:
            return None
        direction = direction or (self._cat_sync_mode_var.get()
                                  if self._cat_sync_mode_var else "both")
        res = self.mb_base.sync_category_names(preview=False,
                                               direction=direction,
                                               create_new=create_new)
        self._mb_sync_cats_from_base(add_missing=bool(create_new))
        try:
            self._mb_fill_categories()
            self._mb_refresh_all()
        except Exception:
            pass
        self._mb_cat_sync_refresh_preview(direction)
        if self._cat_sync_preview_box is not None and res.get("applied"):
            self._flash_status("Синхронизация категорий: применено %d" %
                               len(res.get("applied") or []))
        return res

    def _mb_cat_sync_notify(self):
        """Уведомление при открытии «Базы»: имя папки изменилось на диске."""
        if self.mb_base is None or self._cat_sync_notified:
            return None
        self._cat_sync_notified = True
        try:
            res = self._mb_cat_sync_detect("from_disk")
        except Exception:
            return None
        renames = [r for r in (res.get("renames") or [])
                   if r.get("name_equals_folder")]
        if not renames:
            return res
        r = renames[0]
        try:
            ok = messagebox.askyesno(
                "Синхронизация категорий",
                "Название категории изменено на диске:\n\n%s → %s\n\n"
                "Обновить название в программе?\n"
                "(фрагменты, отчёты и связи сохранятся, category_id не "
                "изменится)" % (r.get("old_name"), r.get("new_name")),
                parent=self.base_win if self._base_alive() else self.root)
        except Exception:
            ok = False
        if ok:
            self._mb_cat_sync_apply(create_new=False, direction="from_disk")
            return res
        self._flash_status("Переименование папки на диске оставлено без "
                           "изменений: %s" % r.get("new_name"))
        return res

    def _mb_cat_sync_resolve_dialog(self):
        """Решение конфликта «имя папки ↔ category.json»."""
        res = self._mb_cat_sync_detect(
            self._cat_sync_mode_var.get() if self._cat_sync_mode_var else "both")
        confs = res.get("conflicts") or []
        if not confs:
            messagebox.showinfo("Конфликт", "Конфликтов нет.",
                                parent=self._cat_sync_win or self.root)
            return None
        c = confs[0]
        ans = messagebox.askyesnocancel(
            "Конфликт имени категории",
            "Имя папки и имя категории расходятся.\n\n"
            "Имя папки: %s\nИмя в category.json: %s\n\n"
            "Да — использовать имя папки\n"
            "Нет — использовать имя из category.json (переименовать папку)\n"
            "Отмена — оставить оба значения до ручного решения" % (
                c.get("new_folder"), c.get("old_name")),
            parent=self._cat_sync_win or self.root)
        if ans is None:
            choice = "keep"
        elif ans:
            choice = "folder"
        else:
            choice = "json"
        r = self.mb_base.resolve_category_sync_conflict(
            c.get("category_id"), choice, folder=c.get("new_folder"),
            json_name=c.get("old_name"))
        self._mb_sync_cats_from_base()
        self._mb_fill_categories()
        self._mb_cat_sync_refresh_preview()
        return r

    def _mb_category_sync_window(self):
        """Окно «Синхронизировать категории»: режим, предпросмотр, применение."""
        if self.mb_base is None:
            messagebox.showwarning("Синхронизация",
                                   "База маркеров не подключена.",
                                   parent=self.root)
            return None
        if self._cat_sync_win is not None:
            try:
                if self._cat_sync_win.winfo_exists():
                    activate_window(self._cat_sync_win, self.root)
                    self._mb_cat_sync_refresh_preview()
                    return self._cat_sync_win
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Синхронизировать категории")
        win.geometry("720x560")
        self._cat_sync_win = win
        activate_window(win, self.root)
        tk.Label(win, text="Синхронизация названий:",
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        self._cat_sync_mode_var = tk.StringVar(value="both")
        for val, text in (("to_disk", "Из программы на диск"),
                          ("from_disk", "С диска в программу"),
                          ("both", "Двусторонняя с предпросмотром")):
            rb = tk.Radiobutton(win, text=text, value=val,
                                variable=self._cat_sync_mode_var,
                                command=self._mb_cat_sync_refresh_preview)
            rb.pack(anchor="w", padx=16)
        add_tooltip(win, "Синхронизация имён категорий и папок. "
                         "category_id не меняется; изменения применяются "
                         "только после предпросмотра и подтверждения.")
        self._cat_sync_preview_box = tk.Text(win, height=18, wrap="word")
        self._cat_sync_preview_box.pack(fill="both", expand=True,
                                        padx=8, pady=6)
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))
        b_ref = tk.Button(row, text="Обновить предпросмотр",
                          command=self._mb_cat_sync_refresh_preview)
        b_ref.pack(side="left")
        add_tooltip(b_ref, "Пересчитать список изменений без применения.")
        b_apply = tk.Button(row, text="Применить",
                            command=self._mb_cat_sync_apply_confirm)
        b_apply.pack(side="left", padx=4)
        add_tooltip(b_apply, "Применить изменения имён (category_id "
                             "сохраняется, резервные копии метаданных "
                             "создаются).")
        b_new = tk.Button(row, text="Добавить новые папки",
                          command=self._mb_cat_sync_create_new_confirm)
        b_new.pack(side="left", padx=4)
        add_tooltip(b_new, "Новые папки в categories/ добавить как категории "
                           "(после подтверждения, с цветом по палитре).")
        b_conf = tk.Button(row, text="Решить конфликт…",
                           command=self._mb_cat_sync_resolve_dialog)
        b_conf.pack(side="left", padx=4)
        b_close = tk.Button(row, text="Отмена", command=win.destroy)
        b_close.pack(side="right")
        self._mb_cat_sync_refresh_preview()
        return win

    def _mb_cat_sync_apply_confirm(self):
        """Подтверждение и применение синхронизации (имён)."""
        direction = (self._cat_sync_mode_var.get()
                     if self._cat_sync_mode_var else "both")
        res = self._mb_cat_sync_detect(direction)
        if not (res.get("renames") or res.get("conflicts")):
            messagebox.showinfo("Синхронизация", "Применять нечего.",
                                parent=self._cat_sync_win or self.root)
            return res
        txt = self._mb_cat_sync_text(res)
        if not messagebox.askyesno(
                "Синхронизация категорий",
                "Применить изменения?\n\n%s\n\nФрагменты, отчёты и связи "
                "сохранятся." % txt, parent=self._cat_sync_win or self.root):
            return None
        return self._mb_cat_sync_apply(create_new=False, direction=direction)

    def _mb_cat_sync_create_new_confirm(self):
        """Подтверждение добавления новых папок как категорий."""
        res = self._mb_cat_sync_detect("both")
        news = res.get("new_folders") or []
        if not news:
            messagebox.showinfo("Новые папки", "Новых папок нет.",
                                parent=self._cat_sync_win or self.root)
            return res
        lines = []
        for n in news:
            lines.append("%s — файлов: %d, фрагментов: %d" % (
                n.get("folder"), len(n.get("files") or []),
                int(n.get("fragments") or 0)))
        if not messagebox.askyesno(
                "Новые папки категорий",
                "Добавить новые папки как категории?\n\n%s\n\n"
                "Цвет будет назначен автоматически, дубликаты не "
                "импортируются." % "\n".join(lines),
                parent=self._cat_sync_win or self.root):
            return None
        return self._mb_cat_sync_apply(create_new=True, direction="both")

    # --- Задача 17.1: сканирование файлов фрагментов ------------------------

    def _mb_cat_light_scan(self):
        """Лёгкий scan только метаданных (без чтения файлов и хешей) при
        открытии вкладки «База». Полный scan — по кнопке."""
        self._cat_light_scan = None
        if self.mb_base is None:
            return None
        try:
            res = self.mb_base.light_scan_metadata()
        except Exception:
            return None
        self._cat_light_scan = res
        parts = []
        if res.get("new_folders"):
            parts.append("новых папок: %d" % len(res["new_folders"]))
        if res.get("renames"):
            parts.append("переименований: %d" % len(res["renames"]))
        if res.get("missing"):
            parts.append("отсутствующих папок: %d" % len(res["missing"]))
        if parts:
            try:
                self._flash_status("Категории: " + ", ".join(parts)
                                   + " — «Сканировать файлы фрагментов»")
            except Exception:
                pass
        return res

    def _mb_cat_scan_preview(self):
        """Полный предпросмотр событий файлов фрагментов (ничего не меняет)."""
        if self.mb_base is None:
            return {"status": "error", "new_categories": [], "new_files": [],
                    "changed_files": [], "removed_files": [],
                    "renamed_files": [], "categories": [], "warnings": [],
                    "errors": ["база маркеров не подключена"]}
        try:
            res = self.mb_base.detect_fragment_file_events()
        except Exception as exc:
            return {"status": "error", "new_categories": [], "new_files": [],
                    "changed_files": [], "removed_files": [],
                    "renamed_files": [], "categories": [], "warnings": [],
                    "errors": [str(exc)]}
        self._cat_scan_last = res
        return res

    def _mb_cat_scan_text(self, ev):
        """Текст предпросмотра событий файлов фрагментов."""
        lines = []
        for item in ev.get("new_categories") or []:
            lines.append("Новая папка категории: %s — файлов: %d, "
                         "фрагментов: %s" % (
                             item.get("folder"), len(item.get("files") or []),
                             item.get("fragments")))
            lines.append("  имя по умолчанию: %s (slug: %s)" % (
                item.get("suggested_name"), item.get("slug")))
            if item.get("unknown"):
                lines.append("  неизвестные файлы: %s" % (
                    ", ".join(item["unknown"])))
        for key, label in (("new_files", "Новый файл фрагментов"),
                           ("changed_files", "Файл фрагментов изменён")):
            for item in ev.get(key) or []:
                lines.append("%s: %s / %s — фрагментов: %s" % (
                    label, item.get("category_name") or item.get("folder"),
                    item.get("rel"), item.get("count")))
        for item in ev.get("renamed_files") or []:
            lines.append("Файл фрагментов переименован: %s / %s → %s" % (
                item.get("category_name") or item.get("folder"),
                item.get("old_rel"), item.get("rel")))
        for item in ev.get("removed_files") or []:
            lines.append("Файл фрагментов удалён: %s / %s "
                         "(фрагменты НЕ удаляются)" % (
                             item.get("category_name") or item.get("folder"),
                             item.get("rel")))
        if ev.get("errors"):
            lines.append("")
            lines.append("Ошибки:")
            lines.extend("  %s" % e for e in ev["errors"])
        if not lines:
            lines.append("Изменений нет.")
        return "\n".join(lines)

    def _mb_cat_scan_refresh(self):
        ev = self._mb_cat_scan_preview()
        txt = self._mb_cat_scan_text(ev)
        try:
            if self._cat_scan_preview_box is not None:
                self._cat_scan_preview_box.delete("1.0", "end")
                self._cat_scan_preview_box.insert("1.0", txt)
        except Exception:
            pass
        return ev

    def _mb_cat_scan_apply(self, events=None, confirm=True, ask_names=True):
        """Применить события файлов фрагментов (только после подтверждения).
        Новая категория добавляется в левую панель, цвет назначается
        автоматически, фрагменты импортируются, кэш обновляется без полной
        переиндексации."""
        if self.mb_base is None:
            return None
        ev = events if events is not None else self._mb_cat_scan_preview()
        total = (len(ev.get("new_categories") or [])
                 + len(ev.get("new_files") or [])
                 + len(ev.get("changed_files") or [])
                 + len(ev.get("renamed_files") or [])
                 + len(ev.get("removed_files") or []))
        if not total:
            return {"status": "ok", "applied": [], "errors": [],
                    "warnings": [], "imported": 0, "created": []}
        if confirm:
            parent = self._cat_scan_win or self.root
            if not messagebox.askyesno(
                    "Сканировать файлы фрагментов",
                    "Применить изменения?\n\n%s\n\nФрагменты импортируются "
                    "без дубликатов, существующие данные не удаляются." % (
                        self._mb_cat_scan_text(ev)), parent=parent):
                return None
        names = {}
        if ask_names:
            parent = self._cat_scan_win or self.root
            for item in ev.get("new_categories") or []:
                nm = simpledialog.askstring(
                    "Новая категория",
                    "Отображаемое имя категории «%s»:" % item.get("folder"),
                    initialvalue=item.get("suggested_name")
                    or item.get("folder"), parent=parent)
                if nm and str(nm).strip():
                    names[item.get("folder")] = str(nm).strip()
        res = self.mb_base.apply_fragment_file_events(
            ev, name_for=lambda f: names.get(f))
        try:
            self._mb_sync_cats_from_base(add_missing=True)
            self._mb_fill_categories()
            self._mb_refresh_all()
        except Exception:
            pass
        try:
            if self._cat_scan_win is not None and \
                    self._cat_scan_win.winfo_exists():
                self._mb_cat_scan_refresh()
        except Exception:
            pass
        if res.get("created") or res.get("imported"):
            try:
                self._flash_status("Файлы фрагментов: создано категорий %d, "
                                   "импортировано фрагментов %d" % (
                                       len(res.get("created") or []),
                                       int(res.get("imported") or 0)))
            except Exception:
                pass
        return res

    def _mb_category_scan_window(self):
        """Окно «Сканировать файлы фрагментов»: предпросмотр и применение."""
        if self.mb_base is None:
            messagebox.showwarning("Сканирование",
                                   "База маркеров не подключена.",
                                   parent=self.root)
            return None
        if self._cat_scan_win is not None:
            try:
                if self._cat_scan_win.winfo_exists():
                    activate_window(self._cat_scan_win, self.root)
                    self._mb_cat_scan_refresh()
                    return self._cat_scan_win
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Сканировать файлы фрагментов")
        win.geometry("740x540")
        self._cat_scan_win = win
        activate_window(win, self.root)
        tk.Label(win, text="События файлов фрагментов (предпросмотр):",
                 anchor="w").pack(fill="x", padx=8, pady=(8, 2))
        self._cat_scan_preview_box = tk.Text(win, height=18, wrap="word")
        self._cat_scan_preview_box.pack(fill="both", expand=True,
                                        padx=8, pady=6)
        add_tooltip(self._cat_scan_preview_box,
                    "Скан папок категорий: корень, phrases/ и одна вложенная "
                    "папка. Файлы *.txt, *.csv, *.tsv, *.json, *.jsonl; "
                    "служебные (category.json, .category_id, *.bak, *.tmp) "
                    "пропускаются. Импорт — только после подтверждения.")
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))
        b_ref = tk.Button(row, text="Обновить предпросмотр",
                          command=self._mb_cat_scan_refresh)
        b_ref.pack(side="left")
        add_tooltip(b_ref, "Пересчитать события файлов без применения.")
        b_apply = tk.Button(row, text="Применить",
                            command=self._mb_cat_scan_apply_confirm)
        b_apply.pack(side="left", padx=4)
        add_tooltip(b_apply, "Импортировать фрагменты из новых/изменённых "
                             "файлов и добавить новые категории (после "
                             "подтверждения).")
        b_close = tk.Button(row, text="Отмена", command=win.destroy)
        b_close.pack(side="right")
        self._mb_cat_scan_refresh()
        return win

    def _mb_cat_scan_apply_confirm(self):
        """Кнопка «Применить» в окне сканирования файлов фрагментов."""
        ev = self._mb_cat_scan_preview()
        return self._mb_cat_scan_apply(events=ev, confirm=True, ask_names=True)

    def _mb_cat_new_from_folder(self):
        """Создать категорию из выбранной папки (с предпросмотром)."""
        if self.mb_base is None:
            return None
        folder = filedialog.askdirectory(
            title="Папка новой категории",
            initialdir=str(self.mb_base.cats_dir)
            if self.mb_base.cats_dir.exists() else str(self.mb_base.root_dir),
            parent=self.base_win if self._base_alive() else self.root)
        if not folder:
            return None
        res = self.mb_base.create_category_from_directory(folder, preview=True)
        if res.get("status") != "error" and not res.get("has_meta_name"):
            try:
                nm = simpledialog.askstring(
                    "Новая категория",
                    "Отображаемое имя категории «%s»:" % res.get("folder"),
                    initialvalue=res.get("suggested_name") or res.get("folder"),
                    parent=self.base_win if self._base_alive() else self.root)
                if nm and str(nm).strip():
                    res["new_name"] = str(nm).strip()
            except Exception:
                pass
        if res.get("status") == "error":
            messagebox.showerror("Новая категория",
                                 "\n".join(res.get("errors") or ["ошибка"]),
                                 parent=self.base_win if self._base_alive()
                                 else self.root)
            return res
        txt = ("Папка: %s\nНовое имя: %s\nФрагментов: %d "
               "(уникальных %d, дубликатов %d)\nЦвет: %s\n%s" % (
                   res.get("path"), res.get("new_name"),
                   int(res.get("fragments") or 0), int(res.get("unique") or 0),
                   int(res.get("duplicates") or 0), res.get("color"),
                   ("Предупреждения: " + "; ".join(res.get("warnings")))
                   if res.get("warnings") else ""))
        if not messagebox.askyesno("Новая категория из папки",
                                   "Создать категорию?\n\n%s" % txt,
                                   parent=self.base_win if self._base_alive()
                                   else self.root):
            return res
        done = self.mb_base.create_category_from_directory(
            folder, preview=False, name=res.get("new_name"))
        self._mb_sync_cats_from_base(add_missing=True)
        try:
            self._mb_fill_categories()
            self._mb_refresh_all()
        except Exception:
            pass
        self._flash_status("Категория «%s» создана из папки" %
                           done.get("new_name"))
        return done


    def _mb_rename_category_base(self):
        cat = self._mb_cat_by_sel()
        if cat is None:
            return
        old_name = cat.get("name") or ""
        name = simpledialog.askstring("Переименовать", "Новое название:",
                                      initialvalue=old_name,
                                      parent=self.root)
        if not name or not name.strip():
            return
        new_name = name.strip()
        if new_name == old_name:
            return
        # задача 17: показываем, какая папка будет переименована
        old_dir = self.mb_base.get_category_folder(cat["id"])
        new_folder = mb.safe_category_folder_name(
            new_name,
            existing=self.mb_base._existing_folder_names(exclude=old_dir))
        if not messagebox.askyesno(
                "Переименовать категорию и папку на диске?",
                "Старое имя: %s\nНовое имя: %s\n\n"
                "Папка будет переименована:\n%s → %s\n\n"
                "Фрагменты, отчёты, цвет, polarity и связи сохранятся "
                "(category_id не изменится)." % (
                    old_name, new_name,
                    old_dir.name if old_dir else "?", new_folder),
                parent=self.root):
            return
        try:
            self.mb_base.rename_category(cat["id"], new_name)
            # синхронизируем имя в категориях станка (по стабильному ID)
            for c in self.cats:
                if c.get("id") == cat["id"]:
                    c["name"] = new_name
            self._save_settings()
            self._refresh_categories()
            self._mb_fill_categories()
            self._mb_refresh_all()
            self._flash_status("Категория «%s» переименована. Папка: "
                               "categories/%s" % (new_name, new_folder))
        except Exception as exc:
            messagebox.showerror(
                "Категория",
                "Не удалось переименовать папку.\nПроверьте, не открыта ли "
                "она в другом приложении.\n\n%s" % exc, parent=self.root)

    def _mb_archive_cat_base(self):
        cat = self._mb_cat_by_sel()
        if cat is None:
            return
        try:
            self.mb_base.archive_category(cat["id"])
            self._mb_fill_categories()
            self._flash_status("Категория «%s» в архиве (данные на диске)" % cat.get("name"))
        except Exception as exc:
            messagebox.showerror("Категория", str(exc), parent=self.root)

    def _mb_restore_cat_base(self):
        cat = self._mb_cat_by_sel()
        if cat is None:
            return
        try:
            self.mb_base.restore_category(cat["id"])
            self._mb_fill_categories()
            self._flash_status("Категория «%s» восстановлена" % cat.get("name"))
        except Exception as exc:
            messagebox.showerror("Категория", str(exc), parent=self.root)

    def _mb_remove_from_ui_cat(self):
        """Мягкое удаление из интерфейса = архивирование: папка и фрагменты
        остаются на диске, категорию можно восстановить."""
        self._mb_archive_cat_base()

    def _mb_purge_cat_base(self):
        """ОКОНЧАТЕЛЬНОЕ удаление с диска — двойное подтверждение."""
        cat = self._mb_cat_by_sel()
        if cat is None:
            return
        if not messagebox.askyesno(
                "Удаление с диска",
                "Удалить категорию «%s» ВМЕСТЕ С фрагментами с диска?\n"
                "Это действие необратимо." % cat.get("name"),
                parent=self.base_win):
            return
        if not messagebox.askyesno(
                "Подтверждение",
                "Ещё раз: удалить «%s» безвозвратно?" % cat.get("name"),
                parent=self.base_win):
            return
        try:
            self.mb_base.purge_category(cat["id"])
            self._mb_fill_categories()
            self._flash_status("Категория «%s» удалена с диска" % cat.get("name"))
        except Exception as exc:
            messagebox.showerror("Категория", str(exc), parent=self.base_win)

    def _mb_export_cat(self):
        cat = self._mb_cat_by_sel()
        if cat is None or self.mb_base is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".jsonl",
            initialfile="%s.jsonl" % (cat.get("slug") or "category"),
            filetypes=[("JSONL", "*.jsonl"), ("CSV", "*.csv")],
            parent=self.base_win)
        if not path:
            return
        try:
            if path.endswith(".csv"):
                n = self.mb_base.export_csv(path, category_ids=[cat["id"]])
            else:
                n = self.mb_base.export_jsonl(path, category_ids=[cat["id"]])
            self._flash_status("Категория экспортирована: %d фрагментов" % n)
        except Exception as exc:
            messagebox.showerror("Экспорт", str(exc), parent=self.base_win)

    def _mb_import_to_cat(self):
        """Импорт файла фрагментов (задача 16): выбор ТИПА импорта
        (обычные фрагменты / рифмовочная группа / группа связанных слов),
        предпросмотр отчёта, затем применение. Тип НЕ угадывается."""
        cat = self._mb_cat_by_sel()
        path = filedialog.askopenfilename(
            title="Файл с фрагментами",
            filetypes=[("Текст/данные", "*.txt *.csv *.json *.jsonl *.tsv"),
                       ("Все файлы", "*.*")],
            parent=self.base_win)
        if not path:
            return
        self._mb_import_dialog(path, cat)

    def _mb_import_dialog(self, path, cat=None):
        """Диалог импорта: тип импорта + предпросмотр (база не меняется,
        пока не нажата кнопка «Импортировать»)."""
        if self.mb_base is None:
            return None
        win = tk.Toplevel(self.base_win or self.root)
        win.title("Импорт фрагментов")
        win.geometry("640x520")
        self._mb_import_win = win
        tk.Label(win, text="Файл: %s" % Path(path).name, anchor="w",
                 font=("Segoe UI", 10, "bold")).pack(fill="x", padx=8, pady=(8, 2))
        tk.Label(win, text="Тип импорта (не угадывается автоматически):",
                 anchor="w").pack(fill="x", padx=8, pady=(6, 2))
        type_var = tk.StringVar(value=mb.IMPORT_TYPE_FRAGMENTS)
        self._mb_import_type_var = type_var
        for key in (mb.IMPORT_TYPE_FRAGMENTS, mb.IMPORT_TYPE_RHYME,
                    mb.IMPORT_TYPE_RELATED):
            tk.Radiobutton(win, text=mb.IMPORT_TYPE_LABELS[key],
                           value=key, variable=type_var,
                           command=lambda: self._mb_import_preview()).pack(
                anchor="w", padx=14)
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=4)
        tk.Label(row, text="Название группы:").pack(side="left")
        name_var = tk.StringVar(value=Path(path).stem)
        self._mb_import_name_var = name_var
        tk.Entry(row, textvariable=name_var, width=30).pack(side="left", padx=4)
        self._mb_import_filecat_var = tk.BooleanVar(value=False)
        tk.Checkbutton(win, text="Использовать категорию из файла (CSV/JSONL)",
                       variable=self._mb_import_filecat_var).pack(anchor="w",
                                                                  padx=14)
        tk.Label(win, text="Отчёт импорта (предпросмотр):",
                 anchor="w").pack(fill="x", padx=8, pady=(6, 2))
        box = tk.Text(win, height=16, wrap="word")
        box.pack(fill="both", expand=True, padx=8, pady=4)
        self._mb_import_report_box = box
        btns = tk.Frame(win)
        btns.pack(fill="x", padx=8, pady=6)
        tk.Button(btns, text="Обновить предпросмотр",
                  command=lambda: self._mb_import_preview()).pack(side="left")
        tk.Button(btns, text="Импортировать",
                  command=lambda: self._mb_import_apply(
                      path, cat, type_var.get(), name_var.get(),
                      self._mb_import_filecat_var.get(), win)).pack(side="left",
                                                                    padx=4)
        tk.Button(btns, text="Закрыть", command=win.destroy).pack(side="right")
        self._mb_import_preview(path)
        return win

    def _mb_import_preview(self, path=None):
        """Предпросмотр импорта: база НЕ меняется (apply=False)."""
        if self.mb_base is None:
            return None
        if path is None:
            path = getattr(self, "_mb_import_path", None)
        self._mb_import_path = path
        if not path:
            return None
        itype = getattr(self, "_mb_import_type_var", None)
        itype = itype.get() if itype is not None else mb.IMPORT_TYPE_FRAGMENTS
        cat = self._mb_cat_by_sel()
        name = getattr(self, "_mb_import_name_var", None)
        name = name.get() if name is not None else None
        filecat = getattr(self, "_mb_import_filecat_var", None)
        filecat = bool(filecat.get()) if filecat is not None else False
        try:
            rep = mb.import_fragment_file(
                self.mb_base, (cat or {}).get("id"), path,
                import_type=itype, apply=False, group_name=name,
                use_file_categories=filecat)
        except Exception as exc:
            rep = {"ok": False, "error": str(exc)}
        self._mb_import_last_report = rep
        txt = self._mb_import_report_text(rep)
        box = getattr(self, "_mb_import_report_box", None)
        if box is not None:
            try:
                box.configure(state="normal")
                box.delete("1.0", "end")
                box.insert("1.0", txt)
                box.configure(state="disabled")
            except Exception:
                pass
        return rep

    def _mb_import_report_text(self, rep):
        """Текст отчёта импорта (раздел 3 ТЗ 16)."""
        rep = rep or {}
        lines = [
            "Файл: %s" % (rep.get("file") or ""),
            "Формат: %s" % (rep.get("format") or ""),
            "Кодировка: %s" % (rep.get("encoding") or ""),
            "Прочитано строк: %d" % int(rep.get("lines_read") or 0),
            "Получено фрагментов: %d" % int(rep.get("fragments") or 0),
            "Пустых значений: %d" % int(rep.get("empty") or 0),
            "Дубликатов: %d" % int(rep.get("duplicates") or 0),
            "Ошибок: %d" % int(rep.get("errors") or 0),
        ]
        grp = rep.get("group")
        if grp:
            lines.append("")
            lines.append("Группа: %s" % (grp.get("name") or ""))
            lines.append("Участников: %d" % len(grp.get("members") or []))
            cname = ""
            if grp.get("category_id") and self.mb_base is not None:
                c = self.mb_base.get_category(grp["category_id"])
                cname = (c or {}).get("name") or ""
            lines.append("Категория: %s" % cname)
            lines.append("Тип связи: %s" % mb.IMPORT_TYPE_LABELS.get(
                rep.get("import_type") or mb.IMPORT_TYPE_RHYME, ""))
            lines.append("Участники: %s" % ", ".join(
                str(m.get("text") if isinstance(m, dict) else m)
                for m in (grp.get("members") or [])[:40]))
        if rep.get("category_mismatch"):
            lines.append("")
            lines.append("Категория в файле не совпадает с текущей: %d"
                         % len(rep["category_mismatch"]))
        for w in rep.get("warnings") or []:
            lines.append("Предупреждение: %s" % w)
        if rep.get("error"):
            lines.append("ОШИБКА: %s" % rep["error"])
        return "\n".join(lines)

    def _mb_import_apply(self, path, cat, import_type, group_name=None,
                         use_file_categories=False, win=None):
        """Применить импорт (база изменяется ТОЛЬКО здесь)."""
        if self.mb_base is None:
            return None
        try:
            rep = mb.import_fragment_file(
                self.mb_base, (cat or {}).get("id"), path,
                import_type=import_type, apply=True,
                group_name=group_name,
                use_file_categories=bool(use_file_categories))
        except Exception as exc:
            messagebox.showerror("Импорт", str(exc), parent=self.base_win)
            return None
        self._mb_import_last_report = rep
        if import_type == mb.IMPORT_TYPE_FRAGMENTS:
            self._mb_mark_index_dirty()
        self._mb_fill_fragments()
        self._mb_fill_categories()
        if import_type in (mb.IMPORT_TYPE_RHYME, mb.IMPORT_TYPE_RELATED):
            self._rhyme_cache_key = None
            try:
                self._rhyme_analyze(force=True)
                self._rhyme_apply_tags()
            except Exception:
                pass
            self._flash_status(
                "Рифмовочная группа: %s (участников %d)"
                % ((rep.get("group") or {}).get("name", ""),
                   len((rep.get("group") or {}).get("members") or [])))
        else:
            self._flash_status("Импорт: +%d, уже было %d, дублей %d"
                               % (int(rep.get("added") or 0),
                                  int(rep.get("existing") or 0),
                                  int(rep.get("duplicates") or 0)))
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        return rep

    # --- задача 16: рифмовочные группы в редакторе базы -------------------

    def _mb_rhyme_groups_window(self):
        """Окно «Рифмовочные группы»: список групп, участники, параметры
        контекстного анализа, архивирование, использования, дубликаты."""
        if self.mb_base is None:
            messagebox.showinfo("Рифмовочные группы",
                                "Активная база маркеров не подключена.",
                                parent=self.base_win or self.root)
            return None
        win = getattr(self, "rhyme_groups_win", None)
        try:
            if win is not None and win.winfo_exists():
                win.destroy()
        except Exception:
            pass
        win = tk.Toplevel(self.base_win or self.root)
        win.title("Рифмовочные группы")
        win.geometry("760x560")
        self.rhyme_groups_win = win
        tk.Label(win, anchor="w",
                 text="Рифмовочная группа — справочник возможных участников. "
                      "Подтверждённая пара появляется только в контексте "
                      "(конец строки, одна строфа, расстояние).").pack(
            fill="x", padx=8, pady=4)
        lb = tk.Listbox(win, height=12, exportselection=False)
        lb.pack(fill="both", expand=True, padx=8, pady=4)
        self._rg_listbox = lb
        self._rg_entries = []
        self._rg_fill_list()
        lb.bind("<<ListboxSelect>>", lambda e: self._rg_show_details())
        det = tk.Text(win, height=10, wrap="word")
        det.pack(fill="both", expand=True, padx=8, pady=4)
        self._rg_details = det
        btns = tk.Frame(win)
        btns.pack(fill="x", padx=8, pady=6)
        for label, cmd in (
                ("Добавить группу (импорт)…", self._rg_import_new),
                ("Добавить участника…", self._rg_add_member),
                ("Удалить участника…", self._rg_remove_member),
                ("Переименовать…", self._rg_rename),
                ("Изменить параметры…", self._rg_edit_params),
                ("Архивировать / Восстановить", self._rg_toggle_archive),
                ("Дубликаты", self._rg_duplicates),
                ("Использования", self._rg_usage),
                ("Синхронизировать с файлом…", self._rg_sync_file)):
            tk.Button(btns, text=label, command=cmd).pack(side="left", padx=2,
                                                           pady=2)
        tk.Button(win, text="Закрыть", command=win.destroy).pack(pady=4)
        return win

    def _rg_fill_list(self):
        lb = getattr(self, "_rg_listbox", None)
        if lb is None or self.mb_base is None:
            return []
        lb.delete(0, "end")
        groups = self.mb_base.rhyme_groups(include_archived=True)
        self._rg_entries = groups
        for g in groups:
            status = "архив" if g.get("archived") else (
                "вкл" if g.get("active", True) else "выкл")
            lb.insert("end", "%s [%s] · участников %d" % (
                g.get("name") or g.get("group_id"),
                status, len(g.get("members") or [])))
        return groups

    def _rg_selected(self):
        lb = getattr(self, "_rg_listbox", None)
        entries = getattr(self, "_rg_entries", None) or []
        if lb is None:
            return None
        try:
            sel = lb.curselection()
        except Exception:
            return None
        if not sel or sel[0] >= len(entries):
            return None
        return entries[sel[0]]

    def _rg_show_details(self):
        det = getattr(self, "_rg_details", None)
        if det is None:
            return
        g = self._rg_selected()
        det.delete("1.0", "end")
        if g is None:
            return
        prm = mb.rhyme_params_for(g, mb.RHYME_MODE_STRICT)
        det.insert("end", "Название: %s\n" % (g.get("name") or ""))
        cname = ""
        if g.get("category_id") and self.mb_base is not None:
            cname = (self.mb_base.get_category(g["category_id"])
                     or {}).get("name") or ""
        det.insert("end", "Категория: %s\n" % cname)
        det.insert("end", "Тип группы: %s\n" % (g.get("group_type") or ""))
        det.insert("end", "Участников: %d\n" % len(g.get("members") or []))
        det.insert("end", "Источник: %s\n" % (g.get("source") or ""))
        det.insert("end", "Активна: %s · Архив: %s\n" % (
            "да" if g.get("active", True) else "нет",
            "да" if g.get("archived") else "нет"))
        det.insert("end", "Параметры (строгий режим): конец строки=%s, "
                          "одна строфа=%s, расстояние=%s, одна строка=%s, "
                          "мин. уверенность=%s\n" % (
                              prm.get("line_end_only"),
                              prm.get("same_stanza_only"),
                              prm.get("max_line_distance"),
                              prm.get("allow_same_line"),
                              prm.get("min_confidence")))
        det.insert("end", "Участники: %s\n" % ", ".join(
            m.get("text") for m in (g.get("members") or [])))
        det.insert("end", "Подтверждённых связей в текущем тексте: %d\n" % len(
            [r for r in (getattr(self, "rhyme_relations", []) or [])
             if r.get("group_id") == g.get("group_id")]))

    def _rg_import_new(self):
        path = filedialog.askopenfilename(
            title="Файл рифмовочной группы",
            filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")],
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if not path:
            return None
        try:
            rep = mb.import_fragment_file(
                self.mb_base, None, path,
                import_type=mb.IMPORT_TYPE_RHYME, apply=True,
                group_name=Path(path).stem)
        except Exception as exc:
            messagebox.showerror(
                "Импорт группы", str(exc),
                parent=getattr(self, "rhyme_groups_win", None) or self.root)
            return None
        self._rg_fill_list()
        self._rhyme_cache_key = None
        try:
            self._rhyme_analyze(force=True)
            self._rhyme_apply_tags()
        except Exception:
            pass
        return rep

    def _rg_add_member(self):
        g = self._rg_selected()
        if g is None:
            return None
        from tkinter import simpledialog
        text = simpledialog.askstring(
            "Участник группы", "Слово или фраза:",
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if not text:
            return None
        res = self.mb_base.add_rhyme_member(g["group_id"], text)
        self._rg_fill_list()
        self._rg_show_details()
        self._rhyme_cache_key = None
        return res

    def _rg_remove_member(self):
        g = self._rg_selected()
        if g is None:
            return None
        members = [m.get("text") for m in (g.get("members") or [])]
        if not members:
            return None
        from tkinter import simpledialog
        text = simpledialog.askstring(
            "Удалить участника",
            "Какой участник? (только связь с группой; обычные категории "
            "сохраняются)\n" + ", ".join(members),
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if not text:
            return None
        if not messagebox.askyesno(
                "Удалить участника",
                "Убрать «%s» из группы «%s»?\nОбычные категории и фрагмент "
                "не изменяются." % (text, g.get("name") or ""),
                parent=getattr(self, "rhyme_groups_win", None) or self.root):
            return None
        res = self.mb_base.remove_rhyme_member(g["group_id"], text=text)
        self._rg_fill_list()
        self._rg_show_details()
        self._rhyme_cache_key = None
        return res

    def _rg_rename(self):
        g = self._rg_selected()
        if g is None:
            return None
        from tkinter import simpledialog
        name = simpledialog.askstring(
            "Переименовать группу", "Название:",
            initialvalue=g.get("name") or "",
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if not name:
            return None
        res = self.mb_base.update_rhyme_group(g["group_id"], name=name.strip())
        self._rg_fill_list()
        self._rg_show_details()
        return res

    def _rg_edit_params(self):
        g = self._rg_selected()
        if g is None:
            return None
        from tkinter import simpledialog
        prm = mb.rhyme_params_for(g, mb.RHYME_MODE_NORMAL)
        dist = simpledialog.askinteger(
            "Параметры группы", "Максимальное расстояние между строками:",
            initialvalue=int(prm.get("max_line_distance") or 2), minvalue=0,
            maxvalue=50,
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if dist is None:
            return None
        res = self.mb_base.update_rhyme_group(
            g["group_id"], params={"max_line_distance": int(dist)})
        self._rg_fill_list()
        self._rg_show_details()
        self._rhyme_cache_key = None
        return res

    def _rg_toggle_archive(self):
        g = self._rg_selected()
        if g is None:
            return None
        res = self.mb_base.archive_rhyme_group(
            g["group_id"], archived=not bool(g.get("archived")))
        self._rg_fill_list()
        self._rg_show_details()
        self._rhyme_cache_key = None
        try:
            self._rhyme_analyze(force=True)
            self._rhyme_apply_tags()
        except Exception:
            pass
        return res

    def _rg_duplicates(self):
        g = self._rg_selected()
        if g is None:
            return None
        seen, dups = set(), []
        for m in g.get("members") or []:
            norm = mb.normalize_fragment(m.get("text"))
            if norm in seen:
                dups.append(m.get("text"))
            seen.add(norm)
        # межкатегорийные совпадения — НЕ дубликаты (задача 13.1)
        msg = ("Дубликаты внутри группы: %s"
               % (", ".join(dups) if dups else "нет"))
        try:
            messagebox.showinfo(
                "Дубликаты группы", msg,
                parent=getattr(self, "rhyme_groups_win", None) or self.root)
        except Exception:
            pass
        return dups

    def _rg_usage(self):
        g = self._rg_selected()
        if g is None:
            return None
        usage = self.mb_base.rhyme_group_usage(g["group_id"])
        lines = ["%s — %s" % (u.get("text"),
                              ", ".join(u.get("categories") or [])
                              or "нет в категориях")
                 for u in usage]
        try:
            messagebox.showinfo(
                "Использования группы", "\n".join(lines) or "нет данных",
                parent=getattr(self, "rhyme_groups_win", None) or self.root)
        except Exception:
            pass
        return usage

    def _rg_sync_file(self):
        g = self._rg_selected()
        if g is None:
            return None
        path = filedialog.askopenfilename(
            title="Файл группы для синхронизации",
            filetypes=[("Текст", "*.txt"), ("Все файлы", "*.*")],
            parent=getattr(self, "rhyme_groups_win", None) or self.root)
        if not path:
            return None
        prev = mb.sync_rhyme_group(self.mb_base, g["group_id"], path,
                                   apply=False)
        msg = ("Добавлено: %s\nУдалено из файла (НЕ удаляется "
               "автоматически): %s\nБез изменений: %d" % (
                   ", ".join(prev.get("added") or []) or "нет",
                   ", ".join(prev.get("removed") or []) or "нет",
                   int(prev.get("unchanged") or 0)))
        if not messagebox.askyesno(
                "Синхронизация группы",
                msg + "\n\nПрименить изменения? (будет создана резервная "
                      "копия)",
                parent=getattr(self, "rhyme_groups_win", None) or self.root):
            return prev
        res = mb.sync_rhyme_group(self.mb_base, g["group_id"], path, apply=True)
        self._rg_fill_list()
        self._rg_show_details()
        self._rhyme_cache_key = None
        return res

    # --- фрагменты: список и карточка ----------------------------------

    def _mb_frag_by_sel(self):
        if self.mb_base is None or self.mb_frag_sel is None:
            return None
        for f in getattr(self, "mb_frag_entries", []) or []:
            if f.get("id") == self.mb_frag_sel:
                return f
        if self.mb_cat_sel is None:
            return None
        cat = self.mb_base.get_category(self.mb_cat_sel)
        if cat is None:
            return None
        for f in self.mb_base.fragments(cat["id"]):
            if f.get("id") == self.mb_frag_sel:
                return f
        return None

    @perf_timed("ui.fill_fragments")
    def _mb_fill_fragments(self):
        if self.mb_frag_list is None or self.mb_base is None:
            return
        try:
            if not self.mb_frag_list.winfo_exists():
                return
        except Exception:
            return
        self.mb_frag_list.delete(0, "end")
        self.mb_frag_entries = []
        cat = self.mb_base.get_category(self.mb_cat_sel) if self.mb_cat_sel else None
        if cat is None:
            if self.mb_frag_count_label is not None:
                self.mb_frag_count_label.config(text="")
            return
        self._mb_index_ensure_fresh()
        usage_map = self._mb_usage_map()
        index_ready = self._mb_index_ready()
        query = mb.normalize_fragment(
            self.mb_frag_search_var.get() if self.mb_frag_search_var else "")
        exact = bool(self.mb_exact_var.get()) if self.mb_exact_var else False
        status = (self.mb_frag_status_var.get()
                  if getattr(self, "mb_frag_status_var", None) else "активные")
        frags = list(self.mb_base.fragments(cat["id"]))
        if status == "активные":
            frags = [f for f in frags if f.get("active", True)]
        elif status == "архивные":
            frags = [f for f in frags if not f.get("active", True)]
        if query:
            if exact:
                frags = [f for f in frags
                         if f.get("normalized") == query
                         or query in [mb.normalize_fragment(a)
                                      for a in (f.get("aliases") or [])]]
            else:
                def matches(f):
                    hay = [f.get("text", ""), f.get("normalized", ""),
                           f.get("note", ""), f.get("source", "")]
                    hay += [a for a in (f.get("aliases") or [])]
                    return any(query in mb.normalize_fragment(h) for h in hay)
                frags = [f for f in frags if matches(f)]
        # сортировка
        sort_mode = self.mb_sort_combo.get() if self.mb_sort_combo else "алфавит"
        if sort_mode == "использования":
            frags.sort(key=lambda f: -int(
                (usage_map.get(f.get("id")) or {}).get("total_occurrences", 0)))
        elif sort_mode == "произведения":
            frags.sort(key=lambda f: -int(
                (usage_map.get(f.get("id")) or {}).get("works_count", 0)))
        elif sort_mode == "дата правки":
            frags.sort(key=lambda f: f.get("updated_at") or "", reverse=True)
        else:
            frags.sort(key=lambda f: mb.normalize_fragment(f.get("text", "")))
        for f in frags:
            # фрагмент НЕ скрывается при нулевом использовании (ТЗ раздел 5)
            self.mb_frag_list.insert(
                "end", self._mb_frag_row_text(f, index_ready, usage_map))
            self.mb_frag_entries.append(f)
        if self.mb_frag_count_label is not None:
            info = self._mb_category_usage().get(cat["id"]) or {}
            self.mb_frag_count_label.config(
                text="Категория: %s · фрагментов: %d · использований: %d · произведений: %d%s" % (
                    cat.get("name", "?"), int(info.get("fragment_count", len(frags))),
                    int(info.get("occurrence_count", 0)),
                    int(info.get("works_count", 0)),
                    " · найдено по фильтру" if query else ""))
        cur = None
        if self.mb_frag_sel:
            for i, f in enumerate(self.mb_frag_entries):
                if f.get("id") == self.mb_frag_sel:
                    cur = i
                    break
        if cur is None and self.mb_frag_entries:
            cur = 0
        if cur is not None:
            self.mb_frag_list.selection_set(cur)
            self.mb_frag_list.activate(cur)
            self.mb_frag_sel = self.mb_frag_entries[cur].get("id")
        else:
            self.mb_frag_sel = None
        self._mb_fill_editor()

    def _mb_select_frag(self):
        if self.mb_frag_list is None:
            return
        pos = self.mb_frag_list.curselection()
        if not pos or pos[0] >= len(getattr(self, "mb_frag_entries", [])):
            return
        self.mb_frag_sel = self.mb_frag_entries[pos[0]].get("id")
        self._mb_fill_editor()

    def _mb_fill_editor(self):
        """Правая панель: карточка выбранного фрагмента + статистика."""
        if self.mb_frag_text is None:
            return
        f = self._mb_frag_by_sel()
        if f is None:
            self.mb_frag_text.delete(0, "end")
            self.mb_source_entry.delete(0, "end")
            self.mb_note.delete("1.0", "end")
            if self.mb_stats_label is not None:
                self.mb_stats_label.config(text="")
            return
        self.mb_frag_text.delete(0, "end")
        self.mb_frag_text.insert(0, f.get("text", ""))
        self.mb_kind_var.set("фраза" if f.get("kind") == "phrase" else "слово")
        self.mb_source_entry.delete(0, "end")
        self.mb_source_entry.insert(0, f.get("source", "manual"))
        self.mb_note.delete("1.0", "end")
        self.mb_note.insert("1.0", f.get("note", ""))
        if self.mb_stats_label is not None:
            stats = None
            if self.mb_dataset is not None:
                try:
                    stats = self.mb_dataset.fragment_stats(self.mb_base, f["id"])
                except Exception:
                    stats = None
            if stats:
                bv = stats["by_verdict"]
                self.mb_stats_label.config(text=(
                    "Всего: %d · произведений: %d\nИИ: %d · человек: %d\n"
                    "на разбор: %d · пропуск: %d\nПравка: %s" % (
                        stats["total"], stats["works_count"],
                        bv.get("ИИ", 0), bv.get("человек", 0),
                        bv.get("на разбор", 0), bv.get("пропуск", 0),
                        (f.get("updated_at") or "")[:10])))
            else:
                self.mb_stats_label.config(text="Индекс пуст — нажмите «Обновить индекс».")

    def _mb_save_fragment(self):
        """Добавить (без выбранного) или изменить (с выбранным) фрагмент."""
        cat = self.mb_base.get_category(self.mb_cat_sel) if self.mb_base else None
        if cat is None:
            messagebox.showinfo("Фрагмент", "Сначала выберите категорию.",
                                parent=self.root)
            return
        text = self.mb_frag_text.get().strip() if self.mb_frag_text else ""
        if not text:
            return
        kind = "phrase" if (self.mb_kind_var.get() == "фраза") else "word"
        source = (self.mb_source_entry.get().strip()
                  if self.mb_source_entry else "") or "manual"
        note = self.mb_note.get("1.0", "end-1c").strip() if self.mb_note else ""
        try:
            if self.mb_frag_sel:
                f = self._mb_frag_by_sel()
                if f:
                    self.mb_base.update_fragment(cat["id"], f["id"],
                                                 text=text, kind=kind,
                                                 source=source, note=note)
            else:
                self.mb_base.add_fragment(cat["id"], text, kind=kind,
                                          source=source, note=note)
            self._mb_mark_index_dirty()
            self._mb_fill_fragments()
            self._mb_fill_categories()
            self._flash_status("Фрагмент сохранён: %s" % text)
        except Exception as exc:
            messagebox.showerror("Фрагмент", str(exc), parent=self.root)

    def _mb_add_fragment(self):
        """Быстрое добавление: поле ввода списка («бетон, неон» или по строкам)."""
        cat = self.mb_base.get_category(self.mb_cat_sel) if self.mb_base else None
        if cat is None:
            return
        blob = simpledialog.askstring(
            "Добавить фрагменты",
            "Введите фрагменты (через запятую или по строкам):\n"
            "бетон, неон, моветон",
            parent=self.root)
        if not blob or not blob.strip():
            return
        as_phrases = "\n" in blob and "," not in blob.split("\n")[0]
        res = self.mb_base.add_lines(cat["id"], blob, as_phrases=as_phrases)
        self._mb_mark_index_dirty()
        self._mb_fill_fragments()
        self._mb_fill_categories()
        self._flash_status("Добавлено: %d, дублей пропущено: %d"
                           % (res["added"], res["skipped"]))

    def _mb_edit_fragment(self):
        """§15: «Изменить фрагмент» — диалог правки текста/типа/заметки."""
        self._mb_fill_editor()
        return self._mb_edit_fragment_dialog()

    def _mb_remove_fragment(self):
        """§13: удалить фрагмент ТОЛЬКО из текущей категории.

        Физический файл базы не удаляется; другие связи сохраняются.
        """
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        text = f.get("text", "")
        cat = self.mb_base.get_category(f.get("category_id")) or {}
        links = self.mb_base.fragment_links(text)
        usage = self._mb_usage_map().get(f.get("id")) or {}
        parent = self.base_win if self._base_alive() else self.root
        if not messagebox.askyesno(
                "Удалить из категории",
                "База: %s\nКатегория: %s\nФрагмент: «%s»\n"
                "Категорий: %d · использований: %d · произведений: %d\n\n"
                "Удалить «%s» только из категории «%s»?\n"
                "Физический файл базы удалён не будет."
                % (self.mb_base.meta.get("name", "?"), cat.get("name", "?"),
                   text, len(links), int(usage.get("total_occurrences", 0)),
                   int(usage.get("works_count", 0)), text, cat.get("name", "?")),
                parent=parent):
            return
        try:
            self.mb_base.remove_fragment(f["category_id"], f["id"])
            self.mb_frag_sel = None
            left = [l for l in links if l.get("category_id") != f.get("category_id")]
            if left:
                msg = ("Фрагмент «%s» удалён из категории «%s». "
                       "В других категориях он сохранён."
                       % (text, cat.get("name", "?")))
            else:
                msg = ("Фрагмент «%s» удалён из категории «%s». "
                       "Фрагмент больше не относится ни к одной категории."
                       % (text, cat.get("name", "?")))
                if messagebox.askyesno(
                        "Архивирование",
                        "Фрагмент больше не относится ни к одной категории. "
                        "Архивировать его?", parent=parent):
                    try:
                        self.mb_base.archive_fragment(f["category_id"], f["id"])
                    except Exception:
                        pass
            self._mb_after_fragment_change(msg, ask_reindex=False)
        except Exception as exc:
            messagebox.showerror("Фрагмент", str(exc), parent=parent)

    def _mb_move_fragment(self):
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        cats = [c for c in self.mb_base.categories()
                if c.get("active", True) and not c.get("archived")
                and c["id"] != f["category_id"]]
        if not cats:
            messagebox.showinfo("Перемещение", "Других активных категорий нет.",
                                parent=self.base_win)
            return
        ask = tk.Toplevel(self.base_win)
        ask.title("Переместить в категорию")
        activate_window(ask, self.base_win)
        var = tk.StringVar(value=cats[0]["id"])
        for c in cats:
            tk.Radiobutton(ask, text=c["name"], value=c["id"],
                           variable=var).pack(anchor="w", padx=16)

        def go():
            try:
                self.mb_base.move_fragment(f["category_id"], f["id"], var.get())
                self.mb_frag_sel = None
                ask.destroy()
                self._mb_mark_index_dirty()
                self._mb_fill_categories()
                self._mb_fill_fragments()
            except Exception as exc:
                messagebox.showerror("Перемещение", str(exc), parent=ask)
        tk.Button(ask, text="Переместить", command=go).pack(pady=6)

    def _mb_merge_fragment(self):
        f = self._mb_frag_by_sel()
        if f is None:
            return
        other = simpledialog.askstring(
            "Объединить с фрагментом",
            "Вариант написания, который объединяется с «%s»:" % f.get("text"),
            initialvalue="", parent=self.root)
        if not other or not other.strip():
            return
        try:
            self.mb_base.merge_fragment(f["category_id"], f["id"], other.strip())
            self._mb_fill_fragments()
            self._flash_status("Алиас добавлен: %s" % other.strip())
        except Exception as exc:
            messagebox.showerror("Объединение", str(exc), parent=self.root)

    def _mb_find_in_dataset(self):
        """Найти в датасете: открыть окно статистики (список произведений
        с совпадениями и кнопкой «Открыть текст»)."""
        self._mb_open_frag_stats()

    # ============================================ РЕДАКТОР ФРАГМЕНТОВ
    # (задача 15, §10–§19): строка фрагмента со всеми полями, добавление,
    # добавление в другую категорию, перенос, удаление/архивирование,
    # восстановление, правка текста, расширенный поиск, массовые операции.

    def _mb_frag_row_text(self, f, index_ready=True, usage_map=None):
        """Строка фрагмента для списка (§10): текст, тип, категории,
        полярность, использования, произведения, источник, даты, статус,
        наличие в других категориях (дубликат внутри категории)."""
        if usage_map is None:
            usage_map = self._mb_usage_map()
        usage = (usage_map or {}).get(f.get("id")) or {}
        total = int(usage.get("total_occurrences", 0))
        works = int(usage.get("works_count", 0))
        cat = (self.mb_base.get_category(f.get("category_id"))
               if self.mb_base else None) or {}
        kind = "фраза" if f.get("kind") == "phrase" else "слово"
        pol = mb.cat_polarity(cat) if cat else mb.POLARITY_NEUTRAL
        pol_icon = mb.POLARITY_ICONS.get(pol, "")
        parts = ["«%s»" % f.get("text", ""), kind,
                 "кат.: %s" % (cat.get("name") or "?")]
        if pol_icon:
            parts.append(pol_icon)
        if not f.get("active", True):
            parts.append("архив")
        if index_ready:
            parts.append("%d исп." % total)
            parts.append("%d произв." % works)
        else:
            parts.append("индекс не обновлён")
        parts.append("источник: %s" % (f.get("source") or "manual"))
        added = (f.get("created_at") or "")[:10]
        changed = (f.get("updated_at") or "")[:10]
        if added:
            parts.append("доб.: %s" % added)
        if changed:
            parts.append("изм.: %s" % changed)
        try:
            others = [x for x in (self.mb_base.fragment_links(f.get("text", ""))
                                  or []) if x.get("category_id") != f.get("category_id")]
        except Exception:
            others = []
        if others:
            parts.append("ещё в: %s" % ", ".join(
                str(o.get("category_name") or "?") for o in others))
        return " | ".join(parts)

    def _mb_selected_frags(self):
        """Все выбранные фрагменты списка (множественный выбор §17)."""
        out = []
        if self.mb_frag_list is None:
            return out
        try:
            sel = self.mb_frag_list.curselection()
        except Exception:
            sel = ()
        entries = getattr(self, "mb_frag_entries", [])
        for i in sel:
            if 0 <= i < len(entries):
                out.append(entries[i])
        if not out:
            f = self._mb_frag_by_sel()
            if f is not None:
                out.append(f)
        return out

    def _mb_active_cats(self):
        if self.mb_base is None:
            return []
        return [c for c in self.mb_base.categories()
                if c.get("active", True) and not c.get("archived")]

    def _mb_after_fragment_change(self, message="", ask_reindex=True):
        """§18: сохранить базу, обновить списки и счётчики, инвалидировать
        кэш, пометить индекс устаревшим и НЕ переиндексировать автоматически."""
        try:
            if self.mb_base is not None:
                self.mb_base.invalidate()
        except Exception:
            pass
        self._mb_index_dirty = True
        self._mb_usage_cache = None
        try:
            if self.mb_dataset is not None:
                self.mb_dataset.invalidate_cache()
        except Exception:
            pass
        self._mb_fill_categories()
        self._mb_fill_fragments()
        if message:
            self._flash_status(message)
        if ask_reindex:
            self._mb_prompt_reindex()

    def _mb_prompt_reindex(self):
        """§18: сообщение об устаревшем индексе с выбором действия."""
        if getattr(self, "_mb_skip_index_prompt", False):
            return False
        try:
            ans = messagebox.askyesnocancel(
                "Индекс использования",
                "База фрагментов обновлена. Индекс использования устарел.\n"
                "Переиндексировать подключённые источники сейчас?\n\n"
                "«Да» — переиндексировать сейчас\n"
                "«Нет» — позже (кнопка «Обновить индекс»)\n"
                "«Отмена» — больше не спрашивать для этой операции",
                parent=self.base_win if self._base_alive() else self.root)
        except Exception:
            return False
        if ans is None:
            self._mb_skip_index_prompt = True
            return False
        if ans:
            self._mb_rebuild_index()
            return True
        return False

    def _mb_validate_fragment_text(self, text):
        """Проверки §11: пустой текст, только пробелы/знаки."""
        t = (text or "").strip()
        if not t:
            return None, "Текст фрагмента пуст. Введите слово или фразу."
        if not mb.normalize_fragment(t):
            return None, "Фрагмент не содержит букв или цифр."
        return t, ""

    def _mb_add_fragment_dialog(self):
        """§11: диалог «Добавить фрагмент» (поля: текст, категория, тип,
        заметка, источник, активность; полярность наследуется от категории)."""
        if self.mb_base is None:
            return
        cats = self._mb_active_cats()
        if not cats:
            messagebox.showinfo("Добавить фрагмент",
                                "Сначала создайте активную категорию.",
                                parent=self.root)
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Добавить фрагмент")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        form = tk.Frame(win)
        form.pack(padx=12, pady=8)
        tk.Label(form, text="Текст:").grid(row=0, column=0, sticky="w")
        v_text = tk.StringVar(value="")
        e_text = tk.Entry(form, textvariable=v_text, width=36)
        e_text.grid(row=0, column=1, sticky="we")
        tk.Label(form, text="Категория:").grid(row=1, column=0, sticky="w")
        names = [c.get("name", "?") for c in cats]
        v_cat = tk.StringVar(value=names[0])
        if self.mb_cat_sel:
            for c in cats:
                if c["id"] == self.mb_cat_sel:
                    v_cat.set(c.get("name", "?"))
                    break
        cb_cat = ttk.Combobox(form, textvariable=v_cat, values=names,
                              state="readonly", width=34)
        cb_cat.grid(row=1, column=1, sticky="we")
        tk.Label(form, text="Тип:").grid(row=2, column=0, sticky="w")
        v_kind = tk.StringVar(value="слово")
        ttk.Combobox(form, textvariable=v_kind, values=["слово", "фраза"],
                     state="readonly", width=12).grid(row=2, column=1, sticky="w")
        tk.Label(form, text="Источник:").grid(row=3, column=0, sticky="w")
        v_src = tk.StringVar(value="manual")
        tk.Entry(form, textvariable=v_src, width=36).grid(row=3, column=1, sticky="we")
        tk.Label(form, text="Заметка:").grid(row=4, column=0, sticky="nw")
        t_note = tk.Text(form, width=36, height=4, wrap="word")
        t_note.grid(row=4, column=1, sticky="we")
        v_active = tk.BooleanVar(value=True)
        tk.Checkbutton(form, text="Активен", variable=v_active).grid(
            row=5, column=1, sticky="w")
        tk.Label(form, text="Полярность наследуется от категории.",
                 foreground="#777").grid(row=6, column=0, columnspan=2, sticky="w")

        def go():
            text, err = self._mb_validate_fragment_text(v_text.get())
            if err:
                messagebox.showinfo("Добавить фрагмент", err, parent=win)
                return
            cat = None
            for c in cats:
                if c.get("name", "?") == v_cat.get():
                    cat = c
                    break
            if cat is None:
                return
            kind = "phrase" if v_kind.get() == "фраза" else "word"
            res = self.mb_base.add_fragment_to_category(
                cat["id"], text, kind=kind, source=v_src.get().strip() or "manual",
                note=t_note.get("1.0", "end-1c").strip())
            others = res.get("other_categories") or []
            if res.get("status") == "exists":
                msg = ("Фрагмент «%s» уже существует в категории «%s». "
                       "Дубликат не создан." % (text, cat.get("name", "?")))
                win.destroy()
                self._flash_status(msg)
                messagebox.showinfo("Добавить фрагмент", msg, parent=self.root)
                return
            if others:
                other = others[0]
                if not messagebox.askyesno(
                        "Добавить фрагмент",
                        "Фрагмент «%s» уже есть в категории «%s». "
                        "Добавить его также в категорию «%s»?"
                        % (text, other.get("category_name", "?"),
                           cat.get("name", "?")), parent=win):
                    win.destroy()
                    return
            msg = "Фрагмент «%s» добавлен в категорию «%s»." % (
                text, cat.get("name", "?"))
            win.destroy()
            self._mb_after_fragment_change(msg)
        tk.Button(form, text="Добавить", command=go).grid(row=7, column=1, sticky="e", pady=6)
        tk.Button(form, text="Отмена", command=win.destroy).grid(row=7, column=0, sticky="w")
        return win

    def _mb_add_to_category(self):
        """§12: «Добавить в категорию» — список категорий с отметками уже
        подключённых; создаётся связь, текст не дублируется."""
        frags = self._mb_selected_frags()
        if not frags or self.mb_base is None:
            return
        f = frags[0]
        text = f.get("text", "")
        links = self.mb_base.fragment_links(text)
        linked = {l.get("category_id") for l in links}
        cats = self._mb_active_cats()
        if not cats:
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Добавить в категорию")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        tk.Label(win, text="Фрагмент: «%s»" % text,
                 font=("", 10, "bold")).pack(anchor="w", padx=12, pady=(8, 2))
        vars_ = []
        for c in cats:
            v = tk.BooleanVar(value=(c["id"] in linked))
            cb = tk.Checkbutton(win, text="%s%s" % (
                c.get("name", "?"), "  (уже подключена)" if c["id"] in linked else ""),
                variable=v)
            cb.pack(anchor="w", padx=16)
            if c["id"] in linked:
                cb.configure(state="disabled")
            vars_.append((c, v))

        def go():
            added = 0
            already = 0
            for c, v in vars_:
                if not v.get():
                    continue
                if c["id"] in linked:
                    already += 1
                    continue
                res = self.mb_base.add_fragment_to_category(
                    c["id"], text, kind=f.get("kind"), source=f.get("source") or "manual",
                    note=f.get("note") or "")
                if res.get("status") == "added":
                    added += 1
                else:
                    already += 1
            win.destroy()
            if added:
                msg = "Фрагмент «%s» добавлен в категорию «%s»." % (
                    text, ", ".join(c.get("name", "?") for c, v in vars_ if v.get()
                                    and c["id"] not in linked))
                self._mb_after_fragment_change(msg)
            elif already:
                msg = "Фрагмент уже относится к категории «%s». Связь не изменена." % (
                    ", ".join(c.get("name", "?") for c, v in vars_ if v.get()))
                self._flash_status(msg)
        tk.Button(win, text="Добавить", command=go).pack(pady=6)
        return win

    def _mb_transfer_category(self):
        """§16: «Перенести в категорию» — добавить новую связь и удалить
        старую после подтверждения; старые отчёты не меняются."""
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        text = f.get("text", "")
        cur_cat = self.mb_base.get_category(f.get("category_id")) or {}
        cats = [c for c in self._mb_active_cats() if c["id"] != f.get("category_id")]
        if not cats:
            messagebox.showinfo("Перенести в категорию",
                                "Других активных категорий нет.", parent=self.root)
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Перенести в категорию")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        tk.Label(win, text="Фрагмент «%s» из «%s»" % (text, cur_cat.get("name", "?")),
                 font=("", 10, "bold")).pack(anchor="w", padx=12, pady=(8, 2))
        v_cat = tk.StringVar(value=cats[0]["id"])
        for c in cats:
            tk.Radiobutton(win, text=c.get("name", "?"), value=c["id"],
                           variable=v_cat).pack(anchor="w", padx=16)

        def go():
            target = None
            for c in cats:
                if c["id"] == v_cat.get():
                    target = c
                    break
            if target is None:
                return
            if not messagebox.askyesno(
                    "Перенести в категорию",
                    "Перенести «%s» из «%s» в «%s»?\n\n"
                    "После переноса автоанализ будет использовать новую категорию. "
                    "Старые отчёты не изменятся."
                    % (text, cur_cat.get("name", "?"), target.get("name", "?")),
                    parent=win):
                return
            try:
                res = self.mb_base.add_fragment_to_category(
                    target["id"], text, kind=f.get("kind"),
                    source=f.get("source") or "manual", note=f.get("note") or "")
                if res.get("status") in ("added", "exists"):
                    self.mb_base.remove_fragment(f["category_id"], f["id"])
                win.destroy()
                self.mb_frag_sel = None
                self._mb_after_fragment_change(
                    "Фрагмент «%s» перенесён в категорию «%s»." % (
                        text, target.get("name", "?")))
            except Exception as exc:
                messagebox.showerror("Перенести в категорию", str(exc), parent=win)
        tk.Button(win, text="Перенести", command=go).pack(pady=6)
        return win

    def _mb_delete_menu(self, event=None):
        """§13: меню удаления — удалить из категории / из всех категорий /
        архивировать связь / архивировать фрагмент / отмена."""
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        win = self.base_win if self._base_alive() else self.root
        menu = tk.Menu(win, tearoff=0)
        menu.add_command(label="Удалить из текущей категории",
                         command=self._mb_remove_fragment)
        menu.add_command(label="Удалить фрагмент из всех категорий…",
                         command=self._mb_purge_frag_forever)
        menu.add_separator()
        menu.add_command(label="Архивировать связь", command=self._mb_archive_frag)
        menu.add_command(label="Архивировать фрагмент", command=self._mb_archive_frag)
        menu.add_separator()
        menu.add_command(label="Отмена", command=menu.destroy)
        try:
            menu.tk_popup(event.x_root, event.y_root) if event is not None \
                else menu.tk_popup(win.winfo_rootx() + 40, win.winfo_rooty() + 80)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass
        return menu

    def _mb_archive_frag(self):
        """§14: архивировать фрагмент (не участвует в автоанализе и
        активных счётчиках, но остаётся на диске)."""
        frags = self._mb_selected_frags()
        if not frags or self.mb_base is None:
            return
        n = 0
        for f in frags:
            try:
                if self.mb_base.archive_fragment(f["category_id"], f["id"]):
                    n += 1
            except Exception:
                pass
        if n:
            self._mb_after_fragment_change(
                "Архивировано фрагментов: %d." % n, ask_reindex=False)

    def _mb_restore_frag(self):
        """§14: восстановить архивный фрагмент."""
        frags = self._mb_selected_frags()
        if not frags or self.mb_base is None:
            return
        n = 0
        for f in frags:
            try:
                if self.mb_base.restore_fragment(f["category_id"], f["id"]):
                    n += 1
            except Exception:
                pass
        if n:
            self._mb_after_fragment_change(
                "Восстановлено фрагментов: %d." % n, ask_reindex=False)

    def _mb_purge_frag_forever(self):
        """§13/§19: физическое удаление фрагмента из всех категорий —
        отдельное действие, двойное подтверждение, ввод слова УДАЛИТЬ,
        резервная копия. По умолчанию — архивирование."""
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        text = f.get("text", "")
        links = self.mb_base.fragment_links(text)
        cat = self.mb_base.get_category(f.get("category_id")) or {}
        usage = self._mb_usage_map().get(f.get("id")) or {}
        detail = (
            "База: %s\nКатегория: %s\nФрагмент: «%s»\n"
            "Категорий: %d · использований: %d · произведений: %d\n\n"
            "Действие: удалить фрагмент «%s» из ВСЕХ категорий (физически, "
            "из файла базы).\nПеред удалением будет создана резервная копия.\n\n"
            "Продолжить?"
            % (self.mb_base.meta.get("name", "?"), cat.get("name", "?"), text,
               len(links), int(usage.get("total_occurrences", 0)),
               int(usage.get("works_count", 0)), text))
        if not messagebox.askyesno("Удалить фрагмент из всех категорий", detail,
                                   parent=self.base_win if self._base_alive() else self.root):
            return
        word = simpledialog.askstring(
            "Подтверждение удаления",
            "Для окончательного удаления введите слово УДАЛИТЬ:",
            parent=self.base_win if self._base_alive() else self.root)
        if (word or "").strip().upper() != "УДАЛИТЬ":
            self._flash_status("Удаление отменено.")
            return
        try:
            res = self.mb_base.delete_fragment_everywhere(
                text, backup_root=BACKUPS_DIR, purge=True)
            self.mb_frag_sel = None
            self._mb_after_fragment_change(
                "Фрагмент «%s» удалён из базы. Резервная копия: %s"
                % (text, res.get("backup") or "—"), ask_reindex=False)
        except Exception as exc:
            messagebox.showerror("Удаление", str(exc),
                                 parent=self.base_win if self._base_alive() else self.root)

    def _mb_edit_fragment_dialog(self):
        """§15: «Изменить фрагмент» — текст, тип, заметка, активность;
        предупреждение о влиянии на будущий автоанализ."""
        f = self._mb_frag_by_sel()
        if f is None or self.mb_base is None:
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Изменить фрагмент")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        form = tk.Frame(win)
        form.pack(padx=12, pady=8)
        tk.Label(form, text="Текст:").grid(row=0, column=0, sticky="w")
        v_text = tk.StringVar(value=f.get("text", ""))
        tk.Entry(form, textvariable=v_text, width=36).grid(row=0, column=1, sticky="we")
        tk.Label(form, text="Тип:").grid(row=1, column=0, sticky="w")
        v_kind = tk.StringVar(value="фраза" if f.get("kind") == "phrase" else "слово")
        ttk.Combobox(form, textvariable=v_kind, values=["слово", "фраза"],
                     state="readonly", width=12).grid(row=1, column=1, sticky="w")
        tk.Label(form, text="Заметка:").grid(row=2, column=0, sticky="nw")
        t_note = tk.Text(form, width=36, height=4, wrap="word")
        t_note.insert("1.0", f.get("note", ""))
        t_note.grid(row=2, column=1, sticky="we")
        v_active = tk.BooleanVar(value=bool(f.get("active", True)))
        tk.Checkbutton(form, text="Активен", variable=v_active).grid(
            row=3, column=1, sticky="w")
        tk.Label(form, text="Категория меняется отдельной операцией "
                            "(«Перенести в категорию»).",
                 foreground="#777").grid(row=4, column=0, columnspan=2, sticky="w")

        def go():
            new_text, err = self._mb_validate_fragment_text(v_text.get())
            if err:
                messagebox.showinfo("Изменить фрагмент", err, parent=win)
                return
            old_text = f.get("text", "")
            if new_text != old_text:
                if not messagebox.askyesno(
                        "Изменить фрагмент",
                        "Изменение текста фрагмента повлияет на будущий "
                        "автоанализ. Существующие отчёты и уже сохранённая "
                        "разметка не будут переписаны автоматически. "
                        "Продолжить?", parent=win):
                    return
            res = self.mb_base.edit_fragment(
                f["category_id"], f["id"], text=new_text,
                kind=("phrase" if v_kind.get() == "фраза" else "word"),
                note=t_note.get("1.0", "end-1c").strip(),
                active=bool(v_active.get()))
            if res.get("status") == "duplicate":
                messagebox.showinfo(
                    "Изменить фрагмент",
                    "Фрагмент «%s» уже существует в категории. "
                    "Дубликат не создан." % new_text, parent=win)
                return
            win.destroy()
            self._mb_after_fragment_change(
                "Фрагмент изменён: «%s» → «%s»." % (old_text, new_text))
        tk.Button(form, text="Сохранить", command=go).grid(row=5, column=1,
                                                           sticky="e", pady=6)
        tk.Button(form, text="Отмена", command=win.destroy).grid(row=5, column=0,
                                                                 sticky="w")
        return win

    def _mb_adv_search_dialog(self):
        """§17: расширенный поиск по полям (текст, категория, полярность,
        источник, тип, статус, использование)."""
        if self.mb_base is None:
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Расширенный поиск фрагментов")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        form = tk.Frame(win)
        form.pack(padx=12, pady=8)
        v_q = tk.StringVar(value="")
        tk.Label(form, text="Текст:").grid(row=0, column=0, sticky="w")
        tk.Entry(form, textvariable=v_q, width=30).grid(row=0, column=1, sticky="we")
        cats = [""] + [c.get("name", "?") for c in self._mb_active_cats()]
        tk.Label(form, text="Категория:").grid(row=1, column=0, sticky="w")
        v_cat = tk.StringVar(value="")
        ttk.Combobox(form, textvariable=v_cat, values=cats,
                     state="readonly", width=28).grid(row=1, column=1, sticky="we")
        tk.Label(form, text="Полярность:").grid(row=2, column=0, sticky="w")
        v_pol = tk.StringVar(value="")
        ttk.Combobox(form, textvariable=v_pol,
                     values=["", mb.POLARITY_POSITIVE, mb.POLARITY_NEGATIVE,
                             mb.POLARITY_NEUTRAL],
                     state="readonly", width=16).grid(row=2, column=1, sticky="w")
        tk.Label(form, text="Тип:").grid(row=3, column=0, sticky="w")
        v_kind = tk.StringVar(value="")
        ttk.Combobox(form, textvariable=v_kind, values=["", "word", "phrase"],
                     state="readonly", width=16).grid(row=3, column=1, sticky="w")
        tk.Label(form, text="Статус:").grid(row=4, column=0, sticky="w")
        v_status = tk.StringVar(value="active")
        ttk.Combobox(form, textvariable=v_status,
                     values=["active", "archived", "all"],
                     state="readonly", width=16).grid(row=4, column=1, sticky="w")
        tk.Label(form, text="Использование:").grid(row=5, column=0, sticky="w")
        v_used = tk.StringVar(value="")
        ttk.Combobox(form, textvariable=v_used,
                     values=["", "используется", "не используется"],
                     state="readonly", width=18).grid(row=5, column=1, sticky="w")
        v_src = tk.StringVar(value="")
        tk.Label(form, text="Источник:").grid(row=6, column=0, sticky="w")
        tk.Entry(form, textvariable=v_src, width=30).grid(row=6, column=1, sticky="we")

        def go():
            cat_id = None
            for c in self._mb_active_cats():
                if c.get("name", "?") == v_cat.get():
                    cat_id = c["id"]
                    break
            used = None
            if v_used.get() == "используется":
                used = True
            elif v_used.get() == "не используется":
                used = False
            rows = self.mb_base.search_fragments(
                query=v_q.get(), category_id=cat_id,
                polarity=v_pol.get() or None, source=v_src.get().strip() or None,
                kind=v_kind.get() or None, status=v_status.get() or "active",
                used=used)
            win.destroy()
            self._mb_show_search_results(rows)
        tk.Button(form, text="Найти", command=go).grid(row=7, column=1,
                                                       sticky="e", pady=6)
        tk.Button(form, text="Отмена", command=win.destroy).grid(row=7, column=0,
                                                                 sticky="w")
        return win

    def _mb_show_search_results(self, rows):
        """Показать результаты расширенного поиска в списке фрагментов."""
        if self.mb_frag_list is None:
            return
        self.mb_frag_list.delete(0, "end")
        self.mb_frag_entries = []
        usage_map = self._mb_usage_map()
        index_ready = self._mb_index_ready()
        for row in rows:
            f = dict(row.get("fragment") or {})
            cat = row.get("category") or {}
            f.setdefault("category_id", cat.get("id"))
            f.setdefault("category_name", cat.get("name"))
            self.mb_frag_list.insert("end", self._mb_frag_row_text(
                f, index_ready, usage_map))
            self.mb_frag_entries.append(f)
        if self.mb_frag_count_label is not None:
            self.mb_frag_count_label.config(
                text="Найдено фрагментов: %d" % len(self.mb_frag_entries))
        self.mb_frag_sel = (self.mb_frag_entries[0].get("id")
                            if self.mb_frag_entries else None)
        if self.mb_frag_entries:
            self.mb_frag_list.selection_set(0)
            self._mb_fill_editor()

    def _mb_bulk_menu(self, event=None):
        """§17: массовые операции над выбранными фрагментами с preview."""
        frags = self._mb_selected_frags()
        if not frags or self.mb_base is None:
            return
        win = self.base_win if self._base_alive() else self.root
        menu = tk.Menu(win, tearoff=0)
        menu.add_command(label="Добавить в категорию… (%d)" % len(frags),
                         command=self._mb_bulk_add)
        menu.add_command(label="Удалить из категории…", command=self._mb_bulk_remove)
        menu.add_command(label="Архивировать", command=self._mb_bulk_archive)
        menu.add_command(label="Восстановить", command=self._mb_bulk_restore)
        menu.add_separator()
        menu.add_command(label="Проверить дубликаты", command=self._mb_bulk_dups)
        try:
            menu.tk_popup(event.x_root, event.y_root) if event is not None \
                else menu.tk_popup(win.winfo_rootx() + 60, win.winfo_rooty() + 120)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass
        return menu

    def _mb_bulk_refs(self, frags=None):
        frags = frags if frags is not None else self._mb_selected_frags()
        return [{"category_id": f.get("category_id"), "fragment_id": f.get("id"),
                 "text": f.get("text", "")} for f in frags]

    def _mb_bulk_add(self):
        frags = self._mb_selected_frags()
        if not frags:
            return
        cats = self._mb_active_cats()
        if not cats:
            return
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Массово: добавить в категорию")
        activate_window(win, self.base_win if self._base_alive() else self.root)
        tk.Label(win, text="Выбрано фрагментов: %d" % len(frags)).pack(
            anchor="w", padx=12, pady=(8, 2))
        v_cat = tk.StringVar(value=cats[0]["id"])
        for c in cats:
            tk.Radiobutton(win, text=c.get("name", "?"), value=c["id"],
                           variable=v_cat).pack(anchor="w", padx=16)

        def go():
            target = None
            for c in cats:
                if c["id"] == v_cat.get():
                    target = c
                    break
            if target is None:
                return
            texts = [f.get("text", "") for f in frags]
            pv = self.mb_base.bulk_preview(self._mb_bulk_refs(frags), target["id"], "add")
            if not messagebox.askyesno(
                    "Массово: добавить в категорию",
                    "Выбрано фрагментов: %d\nБудет добавлено связей: %d\n"
                    "Уже существующих связей: %d\nДубликатов: %d\nПродолжить?"
                    % (pv.get("selected", 0), pv.get("added", 0),
                       pv.get("existing", 0), pv.get("duplicates", 0)),
                    parent=win):
                return
            res = self.mb_base.bulk_add_to_category(texts, target["id"])
            win.destroy()
            self._mb_after_fragment_change(
                "Добавлено связей: %d, уже было: %d." % (
                    res.get("added", 0), res.get("existing", 0)),
                ask_reindex=False)
        tk.Button(win, text="Продолжить", command=go).pack(pady=6)
        return win

    def _mb_bulk_remove(self):
        frags = self._mb_selected_frags()
        if not frags:
            return
        n = 0
        for f in frags:
            try:
                if self.mb_base.remove_fragment(f["category_id"], f["id"]):
                    n += 1
            except Exception:
                pass
        if n:
            self._mb_after_fragment_change(
                "Удалено из категории фрагментов: %d." % n, ask_reindex=False)

    def _mb_bulk_archive(self):
        frags = self._mb_selected_frags()
        if not frags:
            return
        n = self.mb_base.bulk_set_active(self._mb_bulk_refs(frags), False)
        if n:
            self._mb_after_fragment_change("Архивировано фрагментов: %d." % n,
                                           ask_reindex=False)

    def _mb_bulk_restore(self):
        frags = self._mb_selected_frags()
        if not frags:
            return
        n = self.mb_base.bulk_set_active(self._mb_bulk_refs(frags), True)
        if n:
            self._mb_after_fragment_change("Восстановлено фрагментов: %d." % n,
                                           ask_reindex=False)

    def _mb_bulk_dups(self):
        frags = self._mb_selected_frags()
        if not frags:
            return
        dups = 0
        for f in frags:
            links = self.mb_base.fragment_links(f.get("text", ""))
            same = [l for l in links
                    if l.get("category_id") == f.get("category_id")]
            if len(same) > 1:
                dups += 1
        messagebox.showinfo(
            "Проверка дубликатов",
            "Проверено фрагментов: %d\nДубликатов внутри категории: %d\n\n"
            "Одинаковый фрагмент в разных категориях дубликатом не считается."
            % (len(frags), dups), parent=self.base_win if self._base_alive() else self.root)

    def _mb_open_frag_stats(self):
        f = self._mb_frag_by_sel()
        if f is None:
            return
        self._mb_stats_window(f)

    # --- окно статистики фрагмента ------------------------------------

    @perf_timed("ui.stats_window")
    def _mb_stats_window(self, f):
        """Окно «Использование фрагмента» (ТЗ раздел 7): счётчики, разбивка
        по вердиктам, фильтры Все/ИИ/Человек/На разбор/Пропуск/Другие и
        кликабельный список произведений (клик по строке открывает текст)."""
        cat = self.mb_base.get_category(f.get("category_id")) if self.mb_base else None
        stats = None
        if self.mb_dataset is not None:
            try:
                self._mb_index_ensure_fresh()
                stats = self.mb_dataset.fragment_stats(
                    self.mb_base, f["id"],
                    source_ids=self._mb_active_source_ids())
            except Exception:
                stats = None
        if stats is None:
            stats = {"total": 0, "works_count": 0,
                     "by_verdict": {v: 0 for v in VERDICTS}, "works": []}
        win = tk.Toplevel(self.base_win if self._base_alive() else self.root)
        win.title("Использование фрагмента: %s" % f.get("text"))
        win.geometry("620x500")
        self.mb_stats_win = win
        activate_window(win, self.base_win if self._base_alive() else self.root)
        head = tk.Frame(win)
        head.pack(fill="x", padx=8, pady=4)
        tk.Label(head, text="Фрагмент: %s" % f.get("text"),
                 font=("TkDefaultFont", 11, "bold")).pack(anchor="w")
        tk.Label(head, text="Категория: %s · тип: %s · источник: %s" % (
            cat.get("name", "?") if cat else "?",
            "фраза" if f.get("kind") == "phrase" else "слово",
            f.get("source", ""))).pack(anchor="w")
        tk.Label(head, text="Всего совпадений: %d · произведений: %d" % (
            stats["total"], stats["works_count"])).pack(anchor="w")
        bv = stats["by_verdict"]
        tk.Label(head, text="ИИ: %d · человек: %d · на разбор: %d · пропуск: %d" % (
            bv.get("ИИ", 0), bv.get("человек", 0),
            bv.get("на разбор", 0), bv.get("пропуск", 0))).pack(anchor="w")
        if f.get("note"):
            tk.Label(head, text="Заметка: %s" % f.get("note")).pack(anchor="w")

        frow = tk.Frame(win)
        frow.pack(fill="x", padx=8, pady=(2, 0))
        tk.Label(frow, text="Фильтр:").pack(side="left")
        v_filter = tk.StringVar(value=self._mb_stats_filter or "Все")
        opts = ["Все"] + list(VERDICTS) + ["Другие"]
        cb = ttk.Combobox(frow, textvariable=v_filter, values=opts,
                          state="readonly", width=12)
        cb.pack(side="left", padx=4)
        lb = tk.Listbox(win, exportselection=False, font=self._list_font())
        lb.pack(fill="both", expand=True, padx=8, pady=4)
        state = {"works": []}

        def works_for(label):
            if label == "Все":
                return list(stats["works"])
            if label == "Другие":
                return [w for w in stats["works"]
                        if w.get("verdict") not in VERDICTS]
            return [w for w in stats["works"] if w.get("verdict") == label]

        def refill(*_a):
            self._mb_stats_filter = v_filter.get()
            lb.delete(0, "end")
            works = works_for(v_filter.get())
            state["works"] = works
            for i, w in enumerate(works, 1):
                title = w.get("title") or Path(w.get("file") or "?").stem
                lb.insert("end", "%d. %s — %s — %d совпадений" % (
                    i, title, w.get("verdict") or "?",
                    int(w.get("count") or 0)))
        try:
            v_filter.trace_add("write", lambda *a: refill())
        except Exception:
            pass
        cb.bind("<<ComboboxSelected>>", lambda e: refill())
        refill()

        def open_work(event=None):
            pos = lb.curselection()
            if not pos or pos[0] >= len(state["works"]):
                return
            w = state["works"][pos[0]]
            self._mb_open_work(w.get("file_path"), w.get("verdict"), f)
        lb.bind("<ButtonRelease-1>", open_work)
        lb.bind("<Double-Button-1>", open_work)
        brow = tk.Frame(win)
        brow.pack(fill="x", padx=8, pady=4)
        tk.Button(brow, text="Открыть текст", command=open_work).pack(side="left")
        tk.Button(brow, text="Закрыть", command=win.destroy).pack(side="right")
        self._mb_stats_state = {"frag": f, "listbox": lb, "state": state,
                                "filter": v_filter, "refill": refill}
        win.protocol("WM_DELETE_WINDOW",
                     lambda: setattr(self, "mb_stats_win", None) or win.destroy())

    # --- открытие произведения и подсветка совпадений ------------------

    def _mb_open_work(self, file_path, verdict, frag):
        """Открыть текст в редакторе, восстановить вердикт (без переноса
        файла), подсветить ВСЕ вхождения фрагмента тегом search_hit,
        показать счётчик и кнопки «Предыдущее»/«Следующее»."""
        if not file_path:
            return
        path = Path(file_path)
        if not path.exists():
            messagebox.showwarning("Открыть текст",
                                   "Файл не найден: %s" % path,
                                   parent=self.base_win)
            return
        try:
            text = read_text_file(path)
        except Exception as exc:
            messagebox.showerror("Открыть текст", str(exc), parent=self.base_win)
            return
        self._load_text(text, path)
        # текущий dataset_id (ТЗ раздел 8) и вердикт — атрибутом, файл НЕ переносим
        self.current_dataset_id = (self.mb_dataset.meta.get("id")
                                   if self.mb_dataset is not None else None)
        self.current_verdict = verdict if verdict in VERDICTS else None

        needle = frag.get("normalized") or mb.normalize_fragment(frag.get("text", ""))
        kind = frag.get("kind") or ("word" if " " not in needle else "phrase")
        hits = mb.find_matches(text, needle, word_boundary=(kind == "word"))

        # перед новым поиском удаляем ТОЛЬКО старую поисковую подсветку
        try:
            self.text.tag_delete("search_hit")
        except Exception:
            pass
        self.search_hits = hits
        self.search_hit_idx = -1
        if hits:
            try:
                self.text.tag_configure("search_hit", background="#FFF176")
                for s, e in hits:
                    self.text.tag_add("search_hit", self._to_linecol(s),
                                      self._to_linecol(e))
                self.text.see(self._to_linecol(hits[0][0]))
                self.text.mark_set("insert", self._to_linecol(hits[0][0]))
            except Exception:
                pass
        self._mb_show_search_nav(len(hits), frag)
        self._flash_status("Совпадений «%s»: %d" % (frag.get("text"), len(hits)))

    def _mb_show_search_nav(self, count, frag):
        """Панель навигации по совпадениям (низ главного окна)."""
        if self.search_nav is not None:
            try:
                self.search_nav.destroy()
            except Exception:
                pass
            self.search_nav = None
        if count <= 0:
            return
        nav = tk.Frame(self.root)
        self.search_nav = nav
        tk.Label(nav, text="Совпадения «%s»:" % frag.get("text")).pack(side="left", padx=4)
        self._mb_nav_label = tk.Label(nav, text="1 из %d" % count, width=10)
        self._mb_nav_label.pack(side="left")
        tk.Button(nav, text="◀ Предыдущее", width=14,
                  command=lambda: self._mb_search_nav_go(-1)).pack(side="left", padx=2)
        tk.Button(nav, text="Следующее ▶", width=14,
                  command=lambda: self._mb_search_nav_go(1)).pack(side="left", padx=2)
        tk.Button(nav, text="Закрыть подсветку", width=18,
                  command=self._mb_clear_search_nav).pack(side="left", padx=6)
        try:
            nav.pack(side="bottom", fill="x", before=self.hint_bar)
        except Exception:
            nav.pack(side="bottom", fill="x")
        self.search_hit_idx = 0 if count else -1
        if count:
            self._mb_nav_label.config(text="1 из %d" % count)

    def _mb_search_nav_go(self, delta):
        if not self.search_hits:
            return
        n = len(self.search_hits)
        self.search_hit_idx = (self.search_hit_idx + delta) % n
        s, e = self.search_hits[self.search_hit_idx]
        try:
            self.text.see(self._to_linecol(s))
            self.text.mark_set("insert", self._to_linecol(s))
        except Exception:
            pass
        if self.search_nav is not None:
            try:
                self._mb_nav_label.config(text="%d из %d"
                                          % (self.search_hit_idx + 1, n))
            except Exception:
                pass

    def _mb_clear_search_nav(self):
        try:
            self.text.tag_delete("search_hit")
        except Exception:
            pass
        self.search_hits = []
        self.search_hit_idx = -1
        if self.search_nav is not None:
            try:
                self.search_nav.destroy()
            except Exception:
                pass
            self.search_nav = None

    def _mb_refresh_all(self):
        """Полное обновление вкладок «БАЗА» (после изменений на диске)."""
        self._mb_index_ensure_fresh()
        self._mb_fill_datasets()
        self._mb_fill_categories()

    # --- библиотека -------------------------------------------------------

    def _refresh_lib_list(self):
        self.lib_list.delete(0, "end")
        for p in self.library:
            self.lib_list.insert("end", p)

    def _refresh_phrase_list(self):
        self.phrase_list.delete(0, "end")
        for p in self.library:
            self.phrase_list.insert("end", p)

    def _add_phrase(self):
        val = self.phrase_entry.get().strip()
        if val and val not in self.library:
            self.library.append(val)
            save_library(self.library)
            self._refresh_lib_list()
            self._refresh_phrase_list()
        self.phrase_entry.delete(0, "end")

    def _insert_phrase(self):
        pos = self.phrase_list.curselection()
        if not pos:
            return
        phrase = self.library[pos[0]]
        try:
            self.text.insert("insert", phrase + " ")
            self._rebuild_after_insert()
        except Exception:
            pass

    def _rebuild_after_insert(self):
        text = self.text.get("1.0", "end-1c")
        self.words, self.spans = [], []
        for m in re.finditer(r"\S+", text):
            self.words.append(m.group(0))
            self.spans.append((m.start(), m.end()))
        self.marks = {}
        self.pairs = []
        self._render_marks()
        self._refresh_report()

    def _edit_lib_item(self, event):
        pos = self.lib_list.nearest(event.y)
        if not (0 <= pos < len(self.library)):
            return
        val = simpledialog.askstring("Правка фразы", "Текст фразы:",
                                     initialvalue=self.library[pos], parent=self.root)
        if val is not None and val.strip():
            self.library[pos] = val.strip()
            save_library(self.library)
            self._refresh_lib_list()
            self._refresh_phrase_list()

    def _del_lib_item(self):
        pos = self.lib_list.curselection()
        if not pos:
            return
        del self.library[pos[0]]
        save_library(self.library)
        self._refresh_lib_list()
        self._refresh_phrase_list()

    # --- экспорт, справка, опции -------------------------------------------

    def _compose_export(self, title, author, verdict, fmt, length,
                        comment="", include_comment=False, attach_text=True,
                        view=None):
        """Текст для выгрузки: review | social | list | html.
        Все форматы строятся из ОДНОГО набора фактов (build_review_all).
        comment — комментарий рецензента (пусто → блока нет); в соцсети
        попадает только при include_comment=True.
        attach_text — блок «Текст с пометками» в «Рецензии»/HTML (галочка
        «Приложить текст с пометками», по умолчанию ВКЛ).
        view — вид отчёта (компактный/расширенный); None → из настроек.
        Бренд-подпись (brand_line · crafted by ПараТел) — последняя строка
        всех форматов; статичная часть выводится всегда."""
        brand = self._brand()
        if fmt == "list":
            lines = ["Файл: %s" % (self.current_path.name if self.current_path else "(без файла)"), ""]
            lines.extend(self.report_labels)
            lines.append("")
            lines.append(brand)
            return "\n".join(lines) + "\n"
        text = self.text.get("1.0", "end-1c")
        date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        emoji_style, use_emoji = self._social_emoji_opts()
        bundle = build_review_all(
            text, self.words, self.marks, self.pairs, self.cats,
            verdict, title, author, self.var_reviewer.get(), length, date,
            comment=comment, include_comment=include_comment,
            attach_text=attach_text, brand=brand,
            reviewer_info=self._reviewer_info(),
            reviewer_info_pos=self._reviewer_info_pos(),
            view=view if view else self._report_view(),
            emoji_style=emoji_style, use_emoji=use_emoji,
            meta=getattr(self, "mark_meta", None),
            rhyme=self._rhyme_current())
        if fmt == "html":
            return bundle["html"]
        return bundle["review"] if fmt == "review" else bundle["social"]

    def _store_report_record(self, title, author, verdict, length,
                             comment="", include_comment=False, attach_text=True,
                             view=None):
        """Сохраняет произведение в data\\reports\\<slug>.json и <slug>.html
        (текст, соцсети и HTML — из одного набора фактов). В записи хранится
        полный текст, marks/pairs (индексы слов), char_spans (офсеты слов) и
        mark_spans (офсеты размеченных фрагментов) — достаточны для
        восстановления пометок; reviewer_comment — комментарий рецензента;
        attach_text — был ли блок «Текст с пометками»; brand — бренд-подпись.
        fragments — структура фрагментов отчёта (мультикатегорийность,
        позиции, источник метки, число повторов)."""
        text = self.text.get("1.0", "end-1c")
        date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        comment = (comment or "").strip()
        brand = self._brand()
        emoji_style, use_emoji = self._social_emoji_opts()
        bundle = build_review_all(
            text, self.words, self.marks, self.pairs, self.cats,
            verdict, title, author, self.var_reviewer.get(), length, date,
            comment=comment, include_comment=include_comment,
            attach_text=attach_text, brand=brand,
            reviewer_info=self._reviewer_info(),
            reviewer_info_pos=self._reviewer_info_pos(),
            view=view if view else self._report_view(),
            emoji_style=emoji_style, use_emoji=use_emoji,
            meta=getattr(self, "mark_meta", None),
            rhyme=self._rhyme_current())
        fallback = self.current_path.stem if self.current_path else "report"
        slug = report_slug(title, fallback=fallback)
        # mark_spans — объединённые ВИЗУАЛЬНЫЕ диапазоны (те же границы, что
        # в редакторе и HTML): start/end — офсеты в полном тексте, cat/name —
        # основная категория, categories/category_names — все категории
        # диапазона, word_indexes — индексы слов. Старые поля сохранены.
        mark_spans = []
        for seg in mark_segments(
            text,
            self.words,
            self.spans,
            self.marks,
            self.cats,
        ):
            ci = seg["cat"]
            # источник метки: auto, если ВСЕ слова диапазона по всем его
            # категориям пришли из автоанализа, иначе manual
            src = SRC_MANUAL
            if getattr(self, "mark_meta", None):
                srcs = set()
                for i in seg["word_indexes"]:
                    for c2 in seg["cats"]:
                        m = (self.mark_meta.get((i, cat_key(self.cats[c2]))) or {})
                        srcs.add(m.get("source") or SRC_MANUAL)
                if srcs == {SRC_AUTO}:
                    src = SRC_AUTO
            mark_spans.append({
                "start": int(seg["start"]),
                "end": int(seg["end"]),
                "cat": int(ci),
                "name": self.cats[ci]["name"],
                "categories": [int(c2) for c2 in seg["cats"]],
                "category_names": list(seg["cat_names"]),
                "category_ids": [self.cats[c2].get("id") or ""
                                 for c2 in seg["cats"]],
                "word_indexes": [int(i) for i in seg["word_indexes"]],
                "source": src,
            })
        rec = {
            "slug": slug,
            "title": title,
            "author": author,
            "verdict": verdict,
            "date": date,
            "reviewer": self.var_reviewer.get(),
            "filename": self.current_path.name if self.current_path else None,
            "text": text,
            "char_spans": [[int(s), int(e)] for s, e in self.spans],
            "marks": {str(k): list(v) for k, v in norm_marks(self.marks).items()},
            "mark_spans": mark_spans,
            "pairs": [list(pr) for pr in self.pairs],
            "review": bundle["review"],
            "social": bundle["social"],
            "html": bundle["html"],
            "html_file": slug + ".html",
            "social_length": length,
            "reviewer_comment": comment,
            "reviewer_comment_in_social": bool(include_comment),
            "attach_text": bool(attach_text),
            "brand": brand,
            # задача 13.1: структура фрагментов (все категории, позиции,
            # источник метки, число повторов), информация о рецензенте,
            # вид отчёта и смайлики версии для соцсетей
            "fragments": list(bundle["facts"].get("fragments") or []),
            "reviewer_info": self._reviewer_info(),
            "reviewer_info_pos": self._reviewer_info_pos(),
            "view": view if view else self._report_view(),
            "social_emoji": bool(use_emoji),
            "social_emoji_style": emoji_style,
            # Задача 14: снимок категорий (polarity, marker_group, weight) —
            # исторический отчёт не меняется при смене типа категории; плюс
            # фильтр просмотра, с которым сформирован отчёт.
            "category_meta": list(bundle["facts"].get("category_meta") or []),
            "view_filter": dict(getattr(self, "view_filter", {}) or {}),
        }
        save_report_record(rec)
        save_report_html(slug, bundle["html"])
        # отчёт сохранён → фрагменты разметки уходят в активную базу маркеров
        self._mb_after_markup_saved()
        # Задача 13.3: сохранённый итоговый отчёт с финальным вердиктом
        # (ИИ / человек) → статус reviewed + счётчик сессии. Автоанализ сам
        # по себе статус reviewed НЕ ставит.
        try:
            self._note_report_status(verdict)
        except Exception:
            pass
        return rec

    def _note_report_status(self, verdict):
        """Статус произведения после сохранения итогового отчёта."""
        if self.current_path is None:
            return
        name = self.current_path.name
        vd = (verdict or "").strip()
        if vd in ("ИИ", "человек"):
            prev = mb.get_product_status(name, self._statuses_store())
            self._set_status(name, mb.STATUS_REVIEWED, verdict=vd,
                             last_saved=self._now_str(),
                             marks_count=len(self.marks))
            if prev != mb.STATUS_REVIEWED:
                self.session_reviewed = getattr(self, "session_reviewed", 0) + 1
                self._update_nav_ui()
        elif vd == "на разбор":
            # остаётся в очереди «На разбор»: отображается красным
            cur = mb.get_product_status(name, self._statuses_store())
            if cur == mb.STATUS_NOT_REVIEWED:
                self._set_status(name, mb.STATUS_IN_PROGRESS,
                                 last_saved=self._now_str(),
                                 marks_count=len(self.marks))

    def _export_report(self):
        """Диалог выгрузки: название, автор, вердикт, формат, длина,
        комментарий, галочки «Приложить текст с пометками» (ВКЛ) и «Включить
        комментарий в соцсети» (ВЫКЛ), вид отчёта (компактный/расширенный),
        зона предпросмотра (живьём). Кнопки: Копировать, .txt, HTML, PDF.
        Все элементы снабжены подсказками (tooltip)."""
        text = self.text.get("1.0", "end-1c")
        if not text.strip():
            messagebox.showinfo("Экспорт отчёта", "Нет текста для отчёта.", parent=self.root)
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("Экспорт отчёта")
        dlg.geometry("720x840")
        dlg.minsize(620, 660)
        self.export_win = dlg
        activate_window(dlg, self.root)
        tips = []   # виджеты с подсказками (проверяется тестом)

        def tip(widget, text):
            add_tooltip(widget, text)
            tips.append(widget)
            return widget

        default_title = self.last_title or (self.current_path.stem if self.current_path else "")
        default_author = self.last_author or ""
        custom = load_custom_verdicts().get(self.current_path.name) if self.current_path else None
        default_verdict = custom or self.current_verdict or "на разбор"

        tk.Label(dlg, text="Название произведения:").pack(anchor="w", padx=10, pady=(8, 0))
        v_title = tk.StringVar(value=default_title)
        e_title = tip(tk.Entry(dlg, textvariable=v_title, width=60),
                      "Название произведения — попадёт в заголовок отчёта и PDF.")
        e_title.pack(fill="x", padx=10)
        tk.Label(dlg, text="Автор:").pack(anchor="w", padx=10, pady=(6, 0))
        v_author = tk.StringVar(value=default_author)
        e_author = tip(tk.Entry(dlg, textvariable=v_author, width=60),
                       "Автор произведения — попадёт в шапку отчёта.")
        e_author.pack(fill="x", padx=10)
        tk.Label(dlg, text="Вердикт (можно свой — автодополнение из введённых ранее):").pack(
            anchor="w", padx=10, pady=(6, 0))
        v_verdict = tk.StringVar(value=default_verdict)
        tip(ttk.Combobox(dlg, textvariable=v_verdict,
                         values=self._verdict_choices(), width=30),
            "Вердикт — итоговая оценка текста (можно вписать свой).").pack(
            anchor="w", padx=10)

        tk.Label(dlg, text="Вид отчёта:").pack(anchor="w", padx=10, pady=(8, 0))
        v_view = tk.StringVar(value=self._report_view())
        vrow = tk.Frame(dlg)
        vrow.pack(anchor="w", padx=10)
        for val in REVIEW_VIEWS:
            rb = tip(tk.Radiobutton(vrow, text=REVIEW_VIEW_LABELS[val], value=val,
                                    variable=v_view),
                     REVIEW_VIEW_TOOLTIPS.get(val, REVIEW_VIEW_HINT))
            rb.pack(side="left", padx=4)
        lbl_view = tip(tk.Label(dlg, text="Компактный — короткий обзор. "
                                          "Расширенный — полный отчёт со всеми деталями.",
                                anchor="w", fg="#777777"),
                       REVIEW_VIEW_HINT)
        lbl_view.pack(anchor="w", padx=10)

        tk.Label(dlg, text="Формат:").pack(anchor="w", padx=10, pady=(8, 0))
        v_format = tk.StringVar(value="review")
        frow = tk.Frame(dlg)
        frow.pack(anchor="w", padx=10)
        for val, lab, hint in (
                ("review", "Рецензия",
                 "Вкладка «Рецензия» — полный текстовый отчёт (секции, цитаты)."),
                ("social", "Для соцсетей",
                 "Вкладка «Для соцсетей» — компактная версия с эмодзи и разделителями."),
                ("list", "Список меток",
                 "Список меток — плоский перечень размеченных фрагментов.")):
            tip(tk.Radiobutton(frow, text=lab, value=val, variable=v_format),
                hint).pack(side="left", padx=4)

        tk.Label(dlg, text="Длина для соцсетей:").pack(anchor="w", padx=10, pady=(6, 0))
        v_length = tk.StringVar(value="средний")
        lrow = tk.Frame(dlg)
        lrow.pack(anchor="w", padx=10)
        for lab in ("короткий", "средний", "полный"):
            tip(tk.Radiobutton(lrow, text=lab, value=lab, variable=v_length),
                "Длина версии для соцсетей: короткий — без цитат, средний — "
                "по одной цитате, полный — все цитаты.").pack(side="left", padx=4)

        # Комментарий рецензента (необязательно) — отдельная сущность от вердикта.
        # Пустое поле → блока «Комментарий рецензента» нет нигде.
        lbl_comment = tip(tk.Label(dlg, text="Комментарий рецензента (необязательно):"),
                          "Комментарий рецензента — личный комментарий, который "
                          "будет добавлен в экспортируемую рецензию.")
        lbl_comment.pack(anchor="w", padx=10, pady=(8, 0))
        hrow = tk.Frame(dlg)
        hrow.pack(anchor="w", fill="x", padx=10)
        tk.Label(hrow, text="из истории:").pack(side="left")
        v_history = tk.StringVar(value="")
        hist_combo = ttk.Combobox(hrow, textvariable=v_history,
                                  values=list(self.reviewer_comments),
                                  width=52, state="readonly")
        hist_combo.pack(side="left", padx=(4, 0))
        comment_box = tk.Text(dlg, height=3, width=70, wrap="word")
        comment_box.pack(fill="x", padx=10, pady=(4, 0))
        tip(comment_box, "Поле комментария — пустое поле: блока в отчёте нет.")
        v_social_comment = tk.BooleanVar(value=False)
        tip(tk.Checkbutton(dlg, text="Включить комментарий в соцсети",
                           variable=v_social_comment),
            "По галочке комментарий попадает и в версию для соцсетей.").pack(
            anchor="w", padx=10, pady=(2, 0))
        # «Приложить текст с пометками» — блок «Текст с пометками» в «Рецензии»
        # и HTML (между «Разбором» и «Выводом»). По умолчанию ВКЛ.
        v_attach_text = tk.BooleanVar(value=True)
        tip(tk.Checkbutton(dlg, text="Приложить текст с пометками (>>фрагмент<< (Категория))",
                           variable=v_attach_text),
            "Блок «Текст с пометками» в «Рецензии» и HTML "
            "(в компактном виде и в соцсетях не выводится).").pack(anchor="w", padx=10)

        def _insert_history(event=None):
            val = v_history.get()
            if val:
                comment_box.delete("1.0", "end")
                comment_box.insert("1.0", val)
                refresh_preview()
        hist_combo.bind("<<ComboboxSelected>>", _insert_history)

        # Зона предпросмотра: мини-Text (8–10 строк), вертикальная прокрутка,
        # живьём показывает итог выбранного формата/длины.
        tip(tk.Label(dlg, text="Предпросмотр:"),
            "Предпросмотр — итог выбранного формата; обновляется при любых "
            "изменениях настроек отчёта.").pack(anchor="w", padx=10, pady=(8, 0))
        pv_wrap = tk.Frame(dlg)
        pv_wrap.pack(fill="both", expand=True, padx=10, pady=(2, 0))
        pv_ysb = tk.Scrollbar(pv_wrap, orient="vertical")
        pv_ysb.pack(side="right", fill="y")
        preview = tk.Text(pv_wrap, height=9, width=70, wrap="word",
                          state="disabled", padx=4, pady=2,
                          yscrollcommand=pv_ysb.set)
        preview.pack(side="left", fill="both", expand=True)
        pv_ysb.configure(command=preview.yview)
        tip(preview, "Блок предпросмотра — показывает ровно то, что будет "
                     "скопировано или сохранено.")

        info = tk.Label(dlg, text="", anchor="w", fg="#666666")
        info.pack(fill="x", padx=10, pady=(4, 0))

        def collect(commit=False):
            """Значения диалога. commit=True — запомнить в settings.json
            (только при копировании/сохранении, не при предпросмотре)."""
            title = v_title.get().strip()
            author = v_author.get().strip()
            verdict = v_verdict.get().strip() or "на разбор"
            comment = comment_box.get("1.0", "end-1c").strip()
            include_comment = bool(v_social_comment.get())
            if commit:
                self.last_title, self.last_author = title, author
                self.last_comment = comment
                self._remember_custom_verdict(verdict)
                self._remember_comment(comment)
                self._save_settings()
                # обновляем список истории в выпадающем списке
                try:
                    hist_combo.configure(values=list(self.reviewer_comments))
                except Exception:
                    pass
            return title, author, verdict, comment, include_comment

        preview_state = {"content": ""}

        def refresh_preview(event=None):
            """Пересобирает предпросмотр под текущие значения диалога."""
            try:
                title, author, verdict, comment, include_comment = collect(False)
                content = self._compose_export(
                    title, author, verdict, v_format.get(), v_length.get(),
                    comment, include_comment, bool(v_attach_text.get()),
                    view=v_view.get())
            except Exception as exc:  # предпросмотр не должен ронять диалог
                content = "Ошибка предпросмотра: %s" % exc
            preview_state["content"] = content
            try:
                preview.configure(state="normal")
                preview.delete("1.0", "end")
                preview.insert("1.0", content)
                preview.configure(state="disabled")
                preview.yview_moveto(0.0)
            except Exception:
                pass
            return content

        # Живая перегенерация: смена формата/длины/вида/галочек и ввод комментария
        for var in (v_title, v_author, v_verdict, v_format, v_length, v_view,
                    v_social_comment, v_attach_text):
            try:
                var.trace_add("write", lambda *a: refresh_preview())
            except Exception:
                pass
        comment_box.bind("<KeyRelease>", refresh_preview)

        def do_copy():
            title, author, verdict, comment, include_comment = collect(True)
            fmt = v_format.get()
            refresh_preview()
            # копируем ровно то, что сейчас в предпросмотре
            content = preview.get("1.0", "end-1c") or preview_state["content"]
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(content)
            except Exception:
                pass
            if fmt in ("review", "social"):
                self._store_report_record(title, author, verdict, v_length.get(),
                                          comment, include_comment,
                                          bool(v_attach_text.get()),
                                          view=v_view.get())
                self._reports_fill()
            info.config(text="Скопировано в буфер (%d симв.)" % len(content))
            self._flash_status("Отчёт скопирован в буфер")

        def do_save():
            title, author, verdict, comment, include_comment = collect(True)
            fmt = v_format.get()
            content = self._compose_export(title, author, verdict, fmt, v_length.get(),
                                           comment, include_comment,
                                           bool(v_attach_text.get()),
                                           view=v_view.get())
            path = filedialog.asksaveasfilename(
                defaultextension=".txt",
                initialfile=(report_slug(title, fallback="отчёт")) + ".txt",
                filetypes=[("Текст", "*.txt")])
            if not path:
                return
            Path(path).write_text(content, encoding="utf-8")
            if fmt in ("review", "social"):
                self._store_report_record(title, author, verdict, v_length.get(),
                                          comment, include_comment,
                                          bool(v_attach_text.get()),
                                          view=v_view.get())
                self._reports_fill()
            info.config(text="Сохранено: %s" % Path(path).name)
            self._flash_status("Отчёт сохранён: %s" % Path(path).name)

        def do_save_html():
            title, author, verdict, comment, include_comment = collect(True)
            content = self._compose_export(title, author, verdict, "html",
                                           v_length.get(), comment, include_comment,
                                           bool(v_attach_text.get()),
                                           view=v_view.get())
            path = filedialog.asksaveasfilename(
                defaultextension=".html",
                initialfile=(report_slug(title, fallback="отчёт")) + ".html",
                filetypes=[("HTML", "*.html")])
            if not path:
                return
            Path(path).write_text(content, encoding="utf-8")
            self._store_report_record(title, author, verdict, v_length.get(),
                                      comment, include_comment,
                                      bool(v_attach_text.get()),
                                      view=v_view.get())
            self._reports_fill()
            info.config(text="HTML сохранён: %s" % Path(path).name)
            self._flash_status("Отчёт сохранён: %s" % Path(path).name)

        def do_save_pdf():
            """Экспорт PDF: печатная версия текущего отчёта (рецензия).
            Бэкенд — собственный генератор (pdf_export); если шрифт с
            кириллицей не найден — понятное сообщение и подсказка про HTML."""
            title, author, verdict, comment, include_comment = collect(True)
            ok, reason = self._pdf_available()
            if not ok:
                messagebox.showinfo(
                    "Экспорт PDF",
                    reason + "\n\nАльтернатива: «Сохранить HTML» — откройте файл "
                             "в браузере и распечатайте в PDF (Ctrl+P).",
                    parent=dlg)
                info.config(text="PDF недоступен")
                return None
            content = self._compose_export(title, author, verdict, "review",
                                           v_length.get(), comment, include_comment,
                                           bool(v_attach_text.get()),
                                           view=v_view.get())
            path = filedialog.asksaveasfilename(
                defaultextension=".pdf",
                initialfile=(report_slug(title, fallback="отчёт")) + ".pdf",
                filetypes=[("PDF", "*.pdf")])
            if not path:
                return None
            try:
                data = self._build_pdf_bytes(content, title)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("Экспорт PDF", "Не удалось создать PDF: %s" % exc,
                                     parent=dlg)
                info.config(text="Ошибка PDF")
                return None
            Path(path).write_bytes(data)
            self._store_report_record(title, author, verdict, v_length.get(),
                                      comment, include_comment,
                                      bool(v_attach_text.get()),
                                      view=v_view.get())
            self._reports_fill()
            info.config(text="PDF сохранён: %s" % Path(path).name)
            self._flash_status("PDF сохранён: %s" % Path(path).name)
            return path

        brow = tk.Frame(dlg)
        brow.pack(fill="x", padx=10, pady=10)
        tip(tk.Button(brow, text="Копировать в буфер", command=do_copy),
            "Копировать в буфер — скопировать ровно то, что в предпросмотре.").pack(
            side="left", padx=2)
        tip(tk.Button(brow, text="Сохранить .txt", command=do_save),
            "Сохранить .txt — записать текущий отчёт в текстовый файл.").pack(
            side="left", padx=2)
        tip(tk.Button(brow, text="Сохранить HTML", command=do_save_html),
            "Сохранить HTML — самодостаточный файл для просмотра в браузере.").pack(
            side="left", padx=2)
        tip(tk.Button(brow, text="Экспорт PDF", command=do_save_pdf),
            "PDF — создать печатную версию текущего отчёта.").pack(side="left", padx=2)
        tip(tk.Button(brow, text="Закрыть", command=dlg.destroy),
            "Закрыть окно экспорта (отчёт остаётся в предпросмотре).").pack(
            side="right", padx=2)

        refresh_preview()

        # ссылки на переменные для тестов/автоматизации
        dlg.v_title, dlg.v_author = v_title, v_author
        dlg.v_verdict, dlg.v_format, dlg.v_length = v_verdict, v_format, v_length
        dlg.v_view = v_view
        dlg.do_copy, dlg.do_save = do_copy, do_save
        dlg.do_save_html = do_save_html
        dlg.do_save_pdf = do_save_pdf
        dlg.comment_box = comment_box
        dlg.v_social_comment = v_social_comment
        dlg.v_attach_text = v_attach_text
        dlg.comment_combo = hist_combo
        dlg.preview = preview
        dlg.refresh_preview = refresh_preview
        dlg.tooltip_widgets = tips
        dlg.report_view_label = lbl_view

    def _help(self, event=None):
        existing = getattr(self, "help_win", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    activate_window(existing, self.root)
                    return
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Справка")
        activate_window(win, self.root)
        txt = (
            "Горячие клавиши:\n"
            "  Ctrl+V — вставить текст в редактор\n"
            "  1–9 — выбрать категорию\n"
            "  клик по слову — поставить метку, Ctrl+клик — снять\n"
            "  правый клик по двум меткам подряд — пара\n"
            "  Esc — отменить выбор пары\n"
            "  Ctrl+Z — откат последнего действия\n"
            "  Целая строка / Целая строфа — метки на диапазон\n"
            "  Ctrl+S — сохранить разметку (фразы сами лягут в библиотеку)\n"
            "  Ctrl+1..4 — вердикт текущего текста (ИИ/человек/на разбор/пропуск)\n"
            "  Ctrl+Alt+1..4 — отправить текст из буфера обмена сразу в базу\n"
            "  «↯ буфер» — открыть окно сортировки для текущего буфера\n\n"
            "Куда всё падает:\n"
            "  data\\labeled\\ИИ|человек|на разбор|пропуск — файлы с вердиктами\n"
            "  data\\labels.csv — реестр (имя, вердикт)\n"
            "  data\\markers\\marks — разметки (JSON)\n"
            "  data\\texts — очередь скачанных файлов\n"
            "  data\\reports — сохранённые рецензии (JSON)\n"
            "  Кнопка «База [N]» в левой панели подсвечена, пока в «на разбор» есть файлы.\n\n"
            "Что нового:\n"
            "  • Вердикты — ряд кнопок под полем текста, со счётчиками.\n"
            "  • «База» — крупная кнопка в левой панели (по центру).\n"
            "  • В «Базе»: поиск по тексту, вкладка «Отчёты», «Подключить датасет…»,\n"
            "    кнопка «→ свой» — собственный вердикт с автодополнением.\n"
            "  • «Экспорт отчёта» — диалог: название, автор, формат\n"
            "    (Рецензия / Для соцсетей / Список меток), комментарий рецензента\n"
            "    (необязательно, история последних 10 в выпадающем списке),\n"
            "    галочка «Включить комментарий в соцсети» (по умолчанию ВЫКЛ),\n"
            "    галочка «Приложить текст с пометками» (по умолчанию ВКЛ — блок\n"
            "    >>фрагмент<< (Категория) в «Рецензии» и HTML). Зона\n"
            "    предпросмотра обновляется живьём; «Копировать в буфер» копирует\n"
            "    то, что в предпросмотре.\n"
            "  • Правая панель: переключатель «Рецензия» / «Текст с пометками».\n"
            "    «Текст с пометками» — полный текст с подсветкой категорий; клик\n"
            "    по пометке переключает на «Рецензию» и прыгает к категории.\n"
            "    В цитатах «Разбора» фрагмент подсвечен цветом категории.\n"
            "    Перенос по словам, только вертикальная прокрутка; кнопка\n"
            "    «Копировать» кладёт в буфер текущий вид панели.\n"
            "  • Бренд-подпись — последняя строка всех выгрузок и панели\n"
            "    (задаётся в «Настройках»; пустой brand_line — подписи нет).\n"
            "  • «Настройки» (кнопка в шапке): тема, шрифт, теплота дизайна,\n"
            "    рецензент, папка датасетов, сворачивание в трей.\n\n"
            "Документация:\n"
            "  Кнопка «FAQ» в шапке и кнопки ниже открывают файлы из папки docs\n"
            "  прямо в окне программы (кнопка «Открыть в Блокноте» — если нужно\n"
            "  внешним редактором; .md в Windows обычно ни с чем не связан):\n"
            "  FAQ.md — частые вопросы и все разделы программы,\n"
            "  USER_GUIDE.md — руководство пользователя,\n"
            "  DATASETS.md — датасеты и источники текстов,\n"
            "  TROUBLESHOOTING.md — 12 типовых проблем и решения."
        )
        t = tk.Text(win, width=90, height=26)
        t.pack(padx=6, pady=6)
        t.insert("1.0", txt)
        t.config(state="disabled")

        # Кнопки документации: FAQ, руководство, датасеты, решение проблем.
        docs_row = tk.Frame(win)
        docs_row.pack(pady=(0, 4))
        for name, label in DOCS_LINKS:
            b = tk.Button(docs_row, text=label,
                          command=lambda n=name: self._open_docs(n))
            b.pack(side="left", padx=2)
            add_tooltip(b, "Открыть docs\\%s в окне программы." % name)
            if docs_file(name) is None:
                try:
                    b.configure(state="disabled")
                except Exception:
                    pass
        row = tk.Frame(win)
        row.pack(pady=(0, 6))
        b_settings_help = tk.Button(row, text="Настройки…", command=self._open_settings)
        b_settings_help.pack(side="left", padx=2)
        add_tooltip(b_settings_help, "Тема, шрифт, подсказки, папка датасетов.")
        b_folder_help = tk.Button(row, text="Открыть папку docs",
                                  command=self._open_docs_folder)
        b_folder_help.pack(side="left", padx=2)
        add_tooltip(b_folder_help, "Открыть папку с документацией в проводнике.")
        self.help_win = win

    def _open_docs(self, name="FAQ.md"):
        """Показать документ из docs/ В ОКНЕ ПРОГРАММЫ (кнопка «FAQ» и «Справка»).

        На чистой Windows .md ни с чем не ассоциирован, поэтому свой просмотрщик
        надёжнее: окно с текстом, прокруткой и кнопками «Открыть в Блокноте» и
        «Открыть папку docs». Окно на каждый документ — одно (повторное нажатие
        поднимает его наверх)."""
        text = read_docs(name)
        if not text:
            messagebox.showinfo(
                "Документация",
                "Файл docs\\%s не найден. Ожидается папка docs рядом с "
                "marker_tool.py." % name, parent=self.root)
            return False
        docs_wins = getattr(self, "docs_wins", None)
        if docs_wins is None:
            docs_wins = self.docs_wins = {}
        existing = docs_wins.get(name)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    activate_window(existing, self.root)
                    return True
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Документация — %s" % name)
        win.geometry("980x760")
        win.minsize(700, 500)
        docs_wins[name] = win
        activate_window(win, self.root)

        head = tk.Frame(win)
        head.pack(fill="x", padx=8, pady=(8, 0))
        tk.Label(head, text="docs\\%s" % name, anchor="w").pack(side="left")
        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=8, pady=6)
        txt = tk.Text(body, wrap="word", font=self._text_font())
        ysb = tk.Scrollbar(body, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=ysb.set)
        ysb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.insert("1.0", text)
        txt.config(state="disabled")
        win.doc_text = txt

        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))
        b_np = tk.Button(row, text="Открыть в Блокноте",
                         command=lambda n=name: open_docs(n, external=True))
        b_np.pack(side="left", padx=2)
        add_tooltip(b_np, "Открыть этот документ в Блокноте (notepad.exe).")
        b_copy = tk.Button(row, text="Копировать текст",
                           command=lambda t=txt: self._copy_widget_text(t))
        b_copy.pack(side="left", padx=2)
        add_tooltip(b_copy, "Скопировать весь документ в буфер обмена.")
        b_folder = tk.Button(row, text="Открыть папку docs",
                             command=self._open_docs_folder)
        b_folder.pack(side="left", padx=2)
        add_tooltip(b_folder, "Открыть папку с документацией в проводнике.")
        b_close = tk.Button(row, text="Закрыть", command=win.destroy)
        b_close.pack(side="right", padx=2)
        add_tooltip(b_close, "Закрыть окно документа.")

        self._flash_status("Открыт документ docs\\%s" % name)
        return True

    def _copy_widget_text(self, widget):
        """Скопировать весь текст виджета Text в буфер обмена."""
        try:
            data = widget.get("1.0", "end-1c")
        except Exception:
            return False
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(data)
            self._flash_status("Текст скопирован в буфер обмена")
            return True
        except Exception:
            return False

    def _open_docs_folder(self):
        """Открыть папку docs/ в проводнике Windows."""
        d = DOCS_DIR
        try:
            if not d.exists():
                messagebox.showinfo("Документация",
                                    "Папка docs не найдена рядом с marker_tool.py.",
                                    parent=self.root)
                return False
        except Exception:
            return False
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(d))
                return True
        except Exception:
            pass
        try:
            messagebox.showinfo("Документация", "Папка: %s" % d, parent=self.root)
        except Exception:
            pass
        return False

    # --- окно настроек -----------------------------------------------------

    def _choose_dataset_dir(self):
        start = self.var_dataset_dir.get() or DEFAULT_DATASET_DIR
        path = filedialog.askdirectory(title="Папка датасетов", initialdir=start,
                                       parent=self.settings_win or self.root)
        if path:
            self.var_dataset_dir.set(path)

    def _on_warmth(self, val):
        try:
            self.var_warmth.set(int(float(val)))
        except Exception:
            return
        self._apply_accent()

    def _settings_apply(self):
        # многострочное поле «Информация о рецензенте» переносим в настройку
        box = getattr(self, "settings_reviewer_info_box", None)
        if box is not None:
            try:
                if box.winfo_exists():
                    self.var_reviewer_info.set(box.get("1.0", "end-1c").strip())
            except Exception:
                pass
        self._save_settings()
        set_tooltips_enabled(self.var_show_tooltips.get())
        self._apply_accent()
        self._apply_fonts()
        self._refresh_review_view()
        self._update_counters()
        if self.var_tray.get() and self.tray_available and self.tray_icon is None:
            self._setup_tray()
        self._flash_status("Настройки сохранены")

    def _open_settings(self):
        if self.settings_win is not None:
            try:
                if self.settings_win.winfo_exists():
                    activate_window(self.settings_win, self.root)
                    return
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("Настройки")
        win.geometry("640x860")
        self.settings_win = win
        activate_window(win, self.root)

        tk.Label(win, text="Тема:").pack(anchor="w", padx=10, pady=(8, 0))
        trow = tk.Frame(win)
        trow.pack(anchor="w", padx=10)
        for key in THEME_ORDER:
            tk.Radiobutton(trow, text=THEMES[key]["name"], value=key,
                           variable=self.var_theme).pack(side="left", padx=4)

        tk.Label(win, text="Шрифт текста:").pack(anchor="w", padx=10, pady=(8, 0))
        frow = tk.Frame(win)
        frow.pack(anchor="w", padx=10)
        try:
            families = sorted(tkfont.families(self.root))
        except Exception:
            families = ["Consolas", "Arial", "Times New Roman"]
        if self.var_font_family.get() not in families:
            families = [self.var_font_family.get()] + families
        self.settings_font_box = ttk.Combobox(frow, textvariable=self.var_font_family,
                                              values=families, width=30, state="readonly")
        self.settings_font_box.pack(side="left")
        self.settings_font_size = tk.Spinbox(frow, from_=8, to=28, width=4,
                                             textvariable=self.var_font_size)
        self.settings_font_size.pack(side="left", padx=(6, 0))

        tk.Label(win, text="Теплота дизайна (акцент: холодный → тёплый):").pack(
            anchor="w", padx=10, pady=(8, 0))
        self.warmth_scale = tk.Scale(win, from_=0, to=100, orient="horizontal",
                                     length=300, command=self._on_warmth)
        self.warmth_scale.set(int(self.var_warmth.get()))
        self.warmth_scale.pack(anchor="w", padx=10)

        tk.Label(win, text="ФИО / псевдоним рецензента:").pack(anchor="w", padx=10, pady=(8, 0))
        e_reviewer = tk.Entry(win, textvariable=self.var_reviewer, width=60)
        e_reviewer.pack(fill="x", padx=10)
        set_placeholder(e_reviewer, "ФИО или псевдоним рецензента")
        add_tooltip(e_reviewer, "Подставляется в подпись рецензии и HTML.")

        # Бренд-подпись: последняя строка всех выгрузок и панели.
        # Пустой brand_line → остаётся только статичная часть «crafted by ПараТел».
        tk.Label(win, text="Бренд-подпись (brand_line; пусто — только crafted by):").pack(
            anchor="w", padx=10, pady=(8, 0))
        e_brand = tk.Entry(win, textvariable=self.var_brand_line, width=60)
        e_brand.pack(fill="x", padx=10)
        set_placeholder(e_brand, "Например: Рецензия создана в «SLOPOBLUD»")
        add_tooltip(e_brand, "Последняя строка всех выгрузок и панели. "
                             "Пустое поле — остаётся только подпись "
                             "«crafted by ПараТел».")
        lbl_crafted = tk.Label(win, anchor="w",
                               text="Статичная подпись: %s (не изменяется)" % DEFAULT_CRAFTED_BY)
        lbl_crafted.pack(anchor="w", padx=10, pady=(4, 0))
        add_tooltip(lbl_crafted, "Подпись «crafted by ПараТел» всегда выводится "
                                 "внизу отчёта и в PDF, её нельзя изменить.")

        # Информация о рецензенте (многострочная, необязательная).
        tk.Label(win, text="Информация о рецензенте (необязательно):").pack(
            anchor="w", padx=10, pady=(8, 0))
        info_box = tk.Text(win, height=3, width=60, wrap="word")
        info_box.pack(fill="x", padx=10)
        try:
            info_box.insert("1.0", self.var_reviewer_info.get())
        except Exception:
            pass
        add_tooltip(info_box, "Этот текст будет отображаться в экспортируемой рецензии.")
        self.settings_reviewer_info_box = info_box
        tk.Label(win, text="Положение информации о рецензенте:").pack(
            anchor="w", padx=10, pady=(4, 0))
        rirow = tk.Frame(win)
        rirow.pack(anchor="w", padx=10)
        for pos in REVIEWER_INFO_POSITIONS:
            rb = tk.Radiobutton(rirow, text=REVIEWER_INFO_LABELS[pos], value=pos,
                                variable=self.var_reviewer_info_pos)
            rb.pack(side="left", padx=4)
            add_tooltip(rb, "По умолчанию — снизу рецензии, перед crafted by ПараТел.")

        # Смайлики версии для соцсетей.
        tk.Label(win, text="Смайлики для соцсетей:").pack(anchor="w", padx=10, pady=(8, 0))
        cb_emoji = tk.Checkbutton(win, text="Использовать смайлики в версии для соцсетей",
                                  variable=self.var_social_emoji)
        cb_emoji.pack(anchor="w", padx=10)
        add_tooltip(cb_emoji, "Отключение убирает эмодзи только из версии для "
                              "соцсетей; факты и числа не меняются.")
        self.settings_emoji_check = cb_emoji
        tk.Label(win, text="Стиль:").pack(anchor="w", padx=10, pady=(4, 0))
        erow = tk.Frame(win)
        erow.pack(anchor="w", padx=10)
        for st_name in EMOJI_STYLES:
            rb = tk.Radiobutton(erow, text=st_name, value=st_name,
                                variable=self.var_social_emoji_style)
            rb.pack(side="left", padx=4)
            add_tooltip(rb, "Стиль смайликов версии для соцсетей: минимальный / "
                            "стандартный / выразительный / без смайликов.")

        tk.Label(win, text="Папка датасетов:").pack(anchor="w", padx=10, pady=(8, 0))
        drow = tk.Frame(win)
        drow.pack(fill="x", padx=10)
        e_dsdir = tk.Entry(drow, textvariable=self.var_dataset_dir)
        e_dsdir.pack(side="left", fill="x", expand=True)
        set_placeholder(e_dsdir, "Выберите папку или файл с текстами")
        add_tooltip(e_dsdir, "Укажите папку или файл, содержащий тексты датасета.")
        b_browse = tk.Button(drow, text="Обзор…", command=self._choose_dataset_dir)
        b_browse.pack(side="left", padx=(6, 0))
        add_tooltip(b_browse, "Выбрать папку датасетов на диске.")

        tk.Label(win, text="Сворачивание в трей:").pack(anchor="w", padx=10, pady=(8, 0))
        tk.Checkbutton(win, text="сворачивать в трей при закрытии окна",
                       variable=self.var_tray).pack(anchor="w", padx=10)
        if not self.tray_available:
            tk.Label(win, fg="#A05000", anchor="w", text=(
                "pystray/Pillow не установлены — трей недоступен, галочка игнорируется.\n"
                "Установить: pip install pystray Pillow")).pack(anchor="w", padx=10)

        tk.Label(win, text="База маркеров:").pack(anchor="w", padx=10, pady=(8, 0))
        tk.Checkbutton(win, text=(
            "добавлять новые фрагменты в активную базу автоматически "
            "(при сохранении разметки/отчёта, без дубликатов)"),
            variable=self.var_auto_add_fragments).pack(anchor="w", padx=10)

        # Подсказки интерфейса (tooltip при наведении) — общий переключатель.
        tk.Label(win, text="Подсказки:").pack(anchor="w", padx=10, pady=(8, 0))
        cb_tips = tk.Checkbutton(
            win, text="Показывать подсказки интерфейса",
            variable=self.var_show_tooltips)
        cb_tips.pack(anchor="w", padx=10)
        add_tooltip(cb_tips, "Включает или отключает пояснения при наведении "
                             "на элементы интерфейса.")
        self.settings_tips_check = cb_tips

        brow = tk.Frame(win)
        brow.pack(fill="x", padx=10, pady=10)
        tk.Button(brow, text="Применить", command=self._settings_apply).pack(side="left", padx=2)
        tk.Button(brow, text="Закрыть", command=lambda: (self._settings_apply(), win.destroy())).pack(
            side="left", padx=2)

    # --- трей ---------------------------------------------------------------

    def _setup_tray(self):
        """Иконка в трее (pystray). При недоступности — тихо деградируем."""
        if not self.tray_available or self.tray_icon is not None:
            return
        try:
            image = _PILImage.new("RGB", (64, 64), accent_color(self.var_warmth.get()))
            menu = _pystray.Menu(
                _pystray.MenuItem("Развернуть",
                                  lambda icon, item: self.root.after(0, self._restore_from_tray),
                                  default=True),
                _pystray.MenuItem("Выход",
                                  lambda icon, item: self.root.after(0, self._quit_app)),
            )
            icon = _pystray.Icon("aidetector_marker_tool", image, "Станок разметки", menu)
            icon.run_detached()
            self.tray_icon = icon
        except Exception:
            self.tray_icon = None
            self.tray_available = False

    def _restore_from_tray(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def _quit_app(self):
        """Реальный выход: остановить трей, отменить таймеры, закрыть окно."""
        try:
            self._save_settings()
        except Exception:
            pass
        # задача 15: отменить отложенные обновления и фоновые операции
        try:
            self._cancel_debounces()
        except Exception:
            pass
        try:
            self._bg_cancel_all()
        except Exception:
            pass
        for attr in ("_clip_after", "_counter_after", "_hint_after"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.root.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        try:
            self.root.destroy()
        except Exception:
            pass

    def _toggle_hints(self):
        if not hasattr(self, "hint_bar"):
            return
        self.hint_bar.pack_forget()
        if self.opt_hints.get():
            self.hint_bar.pack(side="bottom", fill="x")
        self._save_settings()

    def _toggle_topmost(self):
        self.root.attributes("-topmost", self.opt_topmost.get())
        self._save_settings()

    def _on_alpha(self, val):
        self.opt_alpha.set(int(val) / 100.0)
        self._apply_alpha()

    def _apply_alpha(self):
        try:
            self.root.attributes("-alpha", self.opt_alpha.get())
        except Exception:
            pass
        self._save_settings()

    def _flash_status(self, msg):
        if hasattr(self, "hint_bar"):
            self.hint_bar.config(text=msg)

        # Не накапливать отложенные callbacks подсказки.
        old_after = getattr(self, "_hint_after", None)
        if old_after is not None:
            try:
                self.root.after_cancel(old_after)
            except Exception:
                pass
            self._hint_after = None

        try:
            self._hint_after = self.root.after(4000, self._restore_hints)
        except Exception:
            self._hint_after = None

    def _restore_hints(self):
        if not hasattr(self, "hint_bar"):
            return
        self.hint_bar.config(text=(
            "Ctrl+V вставить текст · 1–9 категория · клик — метка · Ctrl+клик — снять · правый клик — пара · "
            "выделение + категория (или категория + выделение) — метка диапазона · "
            "Esc — снять пару · Ctrl+Z откат · Ctrl+Y повтор · Ctrl+S сохранить · Ctrl+1–4 — вердикт · "
            "Ctrl+Alt+1–4 — буфер в базу · 2x клик по отчёту — удалить метку"))
        self._hint_after = None

    # --- хоткеи ------------------------------------------------------------

    def _setup_hotkeys(self):
        self.root.bind("<Control-z>", lambda e: self._undo())
        self.root.bind("<Control-y>", lambda e: self._redo())
        self.root.bind("<Control-s>", lambda e: (self._save_marks(), "break")[1])
        self.root.bind("<Control-v>", lambda e: self._paste_text())
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<F1>", self._help)
        for k in range(9):
            self.root.bind("<Key-%d>" % (k + 1), lambda e, kk=k: self._select_cat(kk))
        for k, v in enumerate(VERDICTS):
            self.root.bind("<Control-Key-%d>" % (k + 1), lambda e, vv=v: self._set_verdict(vv))
        if _kb is not None:
            for k, v in enumerate(VERDICTS):
                try:
                    _kb.add_hotkey("ctrl+alt+%d" % (k + 1),
                                   lambda vv=v: self.root.after(0, lambda: self._clip_hotkey(vv)))
                except Exception:
                    pass

    def _clip_hotkey(self, verdict):
        try:
            clip = self.root.clipboard_get()
        except Exception:
            clip = ""
        if clip.strip() and not is_path_like(clip):
            self._write_to_base(clip, verdict)
            self._update_counters()
            self._refresh_base_if_open()
            self._flash_status("Ctrl+Alt: буфер → %s" % verdict)

    def _on_close(self):
        self._save_settings()
        if self.var_tray.get() and self.tray_available and self.tray_icon is not None:
            # Сворачивание в трей: окно прячется, иконка в трее разворачивает.
            try:
                self.root.withdraw()
                return
            except Exception:
                pass
        self._quit_app()

    # ============================================ ПОДКЛЮЧЁННЫЕ ДАННЫЕ (ТЗ 11)

    DATA_HELP_TEXT = (
        "1. Папка с произведениями подключается в разделе «Датасеты текстов».\n"
        "2. Папка со словами и фразами подключается в разделе «Базы фрагментов».\n"
        "3. Файлы JSONL/CSV с разметкой подключаются в разделе «Обучающие данные» "
        "или через импорт.\n"
        "4. После добавления файлов нажмите «Проверить изменения», затем "
        "«Синхронизировать».\n"
        "5. После синхронизации при необходимости нажмите «Обновить индекс».")

    def _build_tab_data(self, parent):
        """Вкладка «Данные» окна «База»: раздел «Подключённые данные» с тремя
        независимыми блоками — датасеты текстов, базы фрагментов, обучающие
        данные — плюс мини-инструкция и резервные копии."""
        self.data_tab = parent
        top = tk.Frame(parent)
        top.pack(fill="x", padx=6, pady=(6, 2))
        tk.Label(top, text="Подключённые данные",
                 font=("", 12, "bold")).pack(side="left")
        self.data_status = tk.Label(top, text="", anchor="w")
        self.data_status.pack(side="left", padx=10)
        srow = tk.Frame(parent)
        srow.pack(fill="x", padx=6, pady=2)
        for txt, cmd, tip in (
            ("Проверить изменения сейчас", self._data_check_now,
             "Быстрое сканирование подключённых папок без изменения данных."),
            ("Синхронизировать", self._data_sync_all,
             "Синхронизировать всё: сначала предпросмотр, потом подтверждение."),
            ("Синхронизировать тексты", self._data_sync_texts,
             "Предпросмотр и применение изменений в папках текстов."),
            ("Синхронизировать базы фрагментов", self._data_sync_base,
             "Предпросмотр и применение изменений в файлах фрагментов."),
            ("Синхронизировать всё", self._data_sync_all,
             "Тексты + фрагменты + обучающие файлы."),
            ("Обновить индекс", self._mb_rebuild_index,
             "Пересобрать индекс вхождений по включённым источникам."),
        ):
            b = tk.Button(srow, text=txt, command=cmd)
            b.pack(side="left", padx=2)
            add_tooltip(b, tip)

        # ---------------- блок 1: датасеты текстов
        tbox = tk.LabelFrame(parent, text="Датасеты текстов")
        tbox.pack(fill="x", padx=6, pady=3)
        tk.Label(tbox, justify="left", anchor="w", wraplength=960,
                 text="Здесь подключаются папки и файлы с произведениями: "
                      "ИИ-тексты, человеческие тексты, тексты на разбор и "
                      "другие корпуса.").pack(fill="x", padx=4, pady=(2, 0))
        self.data_src_text = tk.Text(tbox, height=6, wrap="word")
        self.data_src_text.pack(fill="x", padx=4, pady=2)
        self.data_src_text.configure(state="disabled")
        tgrid = tk.Frame(tbox)
        tgrid.pack(fill="x", padx=4, pady=(0, 4))
        self._data_grid(tgrid, (
            ("Создать датасет", self._data_create_dataset,
             "Создать новый датасет текстов (папка data/datasets/<id>)."),
            ("Подключить датасет", self._data_connect_dataset,
             "Подключить существующую папку как датасет текстов."),
            ("Добавить папку с текстами", self._data_add_text_folder,
             "Подключить папку с .txt как источник текстов. Содержимое в базу "
             "фрагментов не попадает."),
            ("Добавить файлы", self._data_add_files,
             "Подключить отдельные файлы (txt/jsonl/csv/sqlite) как источники."),
            ("Синхронизировать тексты", self._data_sync_texts,
             "Проверить и синхронизировать папки текстов (с предпросмотром)."),
            ("Отключить источник", lambda: self._data_toggle_source(False),
             "Отключить источник: файлы остаются на диске, но не участвуют в "
             "статистике и автоанализе."),
            ("Подключить источник", lambda: self._data_toggle_source(True),
             "Включить источник обратно."),
            ("Открыть папку", self._data_open_source_folder,
             "Открыть папку выбранного источника в проводнике."),
            ("Удалить подключение", self._data_remove_source,
             "Убрать подключение источника. Файлы на диске НЕ удаляются."),
            ("Удалить с диска окончательно", self._data_hard_delete_selected,
             "Физическое удаление папки источника. Требует двойного "
             "подтверждения и ввода слова УДАЛИТЬ НАВСЕГДА."),
        ))

        # ---------------- блок 2: базы фрагментов
        bbox = tk.LabelFrame(parent, text="Базы фрагментов и маркеров")
        bbox.pack(fill="x", padx=6, pady=3)
        tk.Label(bbox, justify="left", anchor="w", wraplength=960,
                 text="Здесь подключаются слова, фразы и фрагменты, по которым "
                      "выполняется ручная разметка и автоанализ.").pack(
            fill="x", padx=4, pady=(2, 0))
        self.data_base_text = tk.Text(bbox, height=5, wrap="word")
        self.data_base_text.pack(fill="x", padx=4, pady=2)
        self.data_base_text.configure(state="disabled")
        bgrid = tk.Frame(bbox)
        bgrid.pack(fill="x", padx=4, pady=(0, 4))
        self._data_grid(bgrid, (
            ("Создать базу фрагментов", self._data_create_base,
             "Создать новую базу фрагментов (data/marker_bases/<id>)."),
            ("Подключить существующую базу", self._data_connect_base,
             "Подключить существующую базу фрагментов (папку с base.json)."),
            ("Добавить категорию", self._data_add_category,
             "Создать новую категорию в активной базе фрагментов."),
            ("Импортировать файл фрагментов", self._data_import_fragment_file,
             "Импорт txt/csv/jsonl с фрагментами: сначала предпросмотр "
             "дубликатов, потом подтверждение."),
            ("Синхронизировать базу", self._data_sync_base,
             "Проверить файлы фрагментов и показать новые строки и дубликаты."),
            ("Отключить базу", lambda: self._data_toggle_base(False),
             "Отключить активную базу фрагментов: файлы остаются, база не "
             "используется автоанализом."),
            ("Подключить базу", lambda: self._data_toggle_base(True),
             "Включить активную базу фрагментов обратно."),
            ("Открыть папку", self._data_open_base_folder,
             "Открыть папку активной базы фрагментов в проводнике."),
            ("Экспортировать базу", self._data_export_base,
             "Выгрузить фрагменты базы в JSONL."),
        ))

        # ---------------- блок 3: обучающие данные
        trbox = tk.LabelFrame(parent, text="Обучающие данные")
        trbox.pack(fill="x", padx=6, pady=3)
        tk.Label(trbox, justify="left", anchor="w", wraplength=960,
                 text="Здесь находятся экспортированные JSONL/CSV-файлы для "
                      "последующего обучения или анализа. Эти файлы не заменяют "
                      "рабочую базу маркеров и не изменяют исходные тексты "
                      "автоматически.").pack(fill="x", padx=4, pady=(2, 0))
        self.data_train_text = tk.Text(trbox, height=4, wrap="word")
        self.data_train_text.pack(fill="x", padx=4, pady=2)
        self.data_train_text.configure(state="disabled")
        trgrid = tk.Frame(trbox)
        trgrid.pack(fill="x", padx=4, pady=(0, 4))
        self._data_grid(trgrid, (
            ("Открыть папку экспортов", self._data_open_training_folder,
             "Открыть data/training/exports в проводнике."),
            ("Создать обучающий экспорт", self._data_create_training_export,
             "Собрать обучающий экспорт из датасета и разметки в "
             "data/training/exports."),
            ("Импортировать подготовленные данные",
             self._data_import_prepared,
             "Подключить JSONL/CSV как файловый источник текстов."),
            ("Показать последний экспорт", self._data_show_last_export,
             "Показать сведения о последнем обучающем экспорте."),
            ("Открыть отчёт", self._data_open_training_report,
             "Открыть папку data/training/reports."),
        ))

        # ---------------- мини-инструкция
        hbox = tk.LabelFrame(parent, text="Как подключить данные")
        hbox.pack(fill="x", padx=6, pady=3)
        self.data_help_text = tk.Label(hbox, justify="left", anchor="w",
                                       text=self.DATA_HELP_TEXT)
        self.data_help_text.pack(fill="x", padx=4, pady=2)
        hgrid = tk.Frame(hbox)
        hgrid.pack(fill="x", padx=4, pady=(0, 4))
        self._data_grid(hgrid, (
            ("Показать инструкцию", self._data_show_instruction,
             "Показать инструкцию по подключению данных."),
            ("Открыть FAQ", lambda: self._open_docs("FAQ.md"),
             "Открыть FAQ со разделом про разделение данных."),
            ("Открыть папку датасетов", self._data_open_datasets_folder,
             "Открыть data/datasets в проводнике."),
            ("Открыть папку баз фрагментов", self._data_open_bases_folder,
             "Открыть data/marker_bases в проводнике."),
            ("Открыть папку обучающих экспортов", self._data_open_training_folder,
             "Открыть data/training/exports в проводнике."),
        ))

        # ---------------- резервные копии
        rbox = tk.LabelFrame(parent, text="Резервные копии")
        rbox.pack(fill="x", padx=6, pady=3)
        self.data_backup_text = tk.Label(rbox, justify="left", anchor="w",
                                         text="")
        self.data_backup_text.pack(fill="x", padx=4, pady=2)
        rgrid = tk.Frame(rbox)
        rgrid.pack(fill="x", padx=4, pady=(0, 4))
        self._data_grid(rgrid, (
            ("Создать резервную копию сейчас", self._data_backup_now,
             "Скопировать датасеты, базы фрагментов и обучение в data/backups."),
            ("Открыть резервные копии", self._data_open_backups,
             "Открыть папку data/backups в проводнике."),
            ("Восстановить из резервной копии", self._data_restore_backup,
             "Восстановить файлы из выбранной резервной копии (manifest.json)."),
        ))

        self._data_refresh()

    def _all_data_button_labels(self):
        """Подписи всех кнопок вкладки «Данные» (для тестов и подсказок)."""
        out = []
        tab = getattr(self, "data_tab", None)
        if tab is None:
            return out
        stack = [tab]
        while stack:
            w = stack.pop()
            try:
                children = list(w.winfo_children())
            except Exception:
                continue
            for ch in children:
                try:
                    if ch.winfo_class() == "Button":
                        out.append(ch.cget("text"))
                except Exception:
                    pass
                stack.append(ch)
        return out

    def _data_grid(self, parent, items, ncols=3):
        """Сетка кнопок одинаковой ширины (как на вкладке «Датасеты»)."""
        for c in range(ncols):
            parent.grid_columnconfigure(c, weight=1, uniform="databtn")
        for i, (txt, cmd, tip) in enumerate(items):
            b = tk.Button(parent, text=txt, command=cmd, width=28)
            b.grid(row=i // ncols, column=i % ncols, sticky="ew",
                   padx=2, pady=1)
            if tip:
                add_tooltip(b, tip)

    def _data_set_text(self, widget, text):
        try:
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", text)
            widget.configure(state="disabled")
        except Exception:
            pass

    def _data_set_status(self, text):
        try:
            if self.data_status is not None:
                self.data_status.config(text=text)
        except Exception:
            pass

    def _data_source_has_changes(self, source_id):
        rep = getattr(self, "_sync_report", None) or {}
        for s in (rep.get("texts", {}) or {}).get("sources", []):
            if s.get("source_id") == source_id:
                return bool(s.get("has_changes"))
        return False

    def _sync_source_scan(self, source_id):
        """Отчёт сканирования одного источника из последней проверки."""
        rep = getattr(self, "_sync_report", None) or {}
        for s in (rep.get("texts", {}) or {}).get("sources", []):
            if s.get("source_id") == source_id:
                return s
        return None

    def _data_refresh(self):
        """Заполнить три блока вкладки «Данные»: индикаторы источников,
        состояние базы фрагментов, обучающие экспорты, резервные копии."""
        # --- датасеты текстов
        lines = []
        if self.mb_dataset is None:
            lines.append("Активный датасет не выбран. Нажмите «Создать датасет» "
                         "или «Подключить датасет».")
        else:
            lines.append("Датасет: %s" % self.mb_dataset.meta.get("name", "?"))
            srcs = self.mb_dataset.sources()
            if not srcs:
                lines.append("Источники не подключены.")
            for s in srcs:
                st = mb.source_status(s, self._data_source_has_changes(s.get("id")))
                try:
                    n = len(self.mb_dataset.texts(source_ids=[s.get("id")]))
                except Exception:
                    n = 0
                lines.append("%s %s" % (st["text"], s.get("name", "?")))
                lines.append("   Путь: %s" % s.get("path", ""))
                lines.append("   Файлов: %d" % n)
                # индикатор синхронизации (ТЗ 12 раздел 16)
                try:
                    scan = self._sync_source_scan(s.get("id"))
                    state = mb.get_source_sync_state(self.mb_dataset, s.get("id"))
                    sinfo = mb.sync_status_info(s, scan, state)
                    lines.append("   %s" % sinfo["text"])
                    if scan and scan.get("missing"):
                        for rec in scan.get("missing", [])[:5]:
                            lines.append("      удалён: %s" % (
                                rec.get("relative_path") or rec.get("file")))
                except Exception:
                    pass
        self._data_set_text(self.data_src_text, "\n".join(lines))

        # --- базы фрагментов
        blines = []
        if self.mb_base is None:
            blines.append("Активная база фрагментов не подключена.")
        else:
            cats = self.mb_base.categories()
            n_frag = 0
            for c in cats:
                n_frag += len(self.mb_base.fragments(c["id"]))
            enabled = bool(self.var_base_enabled.get())
            blines.append("%s %s" % ("🟢 Включена" if enabled else "🔴 Отключена",
                                     self.mb_base.meta.get("name", "?")))
            blines.append("   Путь: %s" % self.mb_base.root_dir)
            blines.append("   Категорий: %d · Фрагментов: %d" % (len(cats), n_frag))
            frep = (getattr(self, "_sync_report", None) or {}).get("fragments", {})
            if frep.get("new") or frep.get("duplicates") or frep.get("deleted"):
                blines.append("   Новых после проверки: %d · Дубликатов: %d"
                              % (frep.get("new", 0), frep.get("duplicates", 0)))
            if frep.get("deleted"):
                blines.append("   🟠 Удалённых фрагментов: %d (требуется "
                              "подтверждение)" % len(frep["deleted"]))
            elif frep.get("new"):
                blines.append("   🟡 Требуется синхронизация базы")
            else:
                st_b = mb.get_fragment_sync_state(self.mb_base)
                if st_b.get("last_sync_at"):
                    blines.append("   🟢 Актуально · Последняя синхронизация: %s"
                                  % st_b.get("last_sync_at"))
        self._data_set_text(self.data_base_text, "\n".join(blines))

        # --- обучающие данные
        try:
            exps = mb.training_exports(TRAINING_DIR)
        except Exception:
            exps = []
        tlines = ["Папка обучающих экспортов: %s" % TRAINING_DIR]
        if not exps:
            tlines.append("Экспортов пока нет.")
        else:
            last = exps[-1]
            tlines.append("Экспортов: %d · Последний: %s" % (len(exps), last["name"]))
        self._data_set_text(self.data_train_text, "\n".join(tlines))

        # --- резервные копии
        try:
            bks = mb.list_backups(BACKUPS_DIR)
        except Exception:
            bks = []
        if bks:
            self.data_backup_text.config(
                text="Резервных копий: %d · Последняя: %s (%s)" % (
                    len(bks), bks[0]["name"], bks[0].get("operation", "")))
        else:
            self.data_backup_text.config(text="Резервных копий пока нет.")

    # --- построение отчёта и предпросмотр синхронизации

    def _data_build_report(self, scope="all"):
        """Отчёт синхронизации (только чтение, данные не меняются)."""
        ds = self.mb_dataset if scope in ("all", "texts") else None
        base = self.mb_base if scope in ("all", "fragments") else None
        rep = mb.build_sync_report(ds, base, TRAINING_DIR if scope == "all" else None)
        return rep

    def _sync_changes_count(self, report):
        t = report.get("texts", {})
        f = report.get("fragments", {})
        tr = report.get("training", {})
        return (t.get("new", 0) + t.get("modified", 0) + t.get("missing", 0)
                + len(t.get("duplicates", [])) + f.get("new", 0)
                + f.get("duplicates", 0) + len(f.get("deleted", []))
                + len(tr.get("new", []))
                + len(tr.get("modified", [])))

    def _data_check_now(self):
        """Кнопка «Проверить изменения сейчас»: сканирование без изменений."""
        self._data_set_status("Проверка источников...")
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        rep = self._data_build_report("all")
        self._sync_report = rep
        n = self._sync_changes_count(rep)
        self._data_refresh()
        if n:
            self._data_set_status("Найдено изменений: %d · Готово к синхронизации." % n)
        else:
            self._data_set_status("Изменений не найдено.")
        return rep

    def _data_sync_all(self):
        return self._data_sync("all")

    def _data_sync_texts(self):
        return self._data_sync("texts")

    def _data_sync_base(self):
        return self._data_sync("fragments")

    def _data_sync(self, scope="all"):
        """Синхронизация: сначала предпросмотр, применение — по кнопке."""
        if getattr(self, "_sync_busy", False):
            self._flash_status("Синхронизация уже выполняется.")
            return None
        self._sync_busy = True
        try:
            rep = self._data_build_report(scope)
            self._sync_report = rep
            n = self._sync_changes_count(rep)
            self._data_refresh()
            self._data_set_status("Найдено изменений: %d" % n)
            if not rep.get("has_changes"):
                self._data_set_status("Изменений не найдено.")
                return rep
            self._show_sync_preview(rep, scope)
            return rep
        finally:
            self._sync_busy = False

    def _show_sync_preview(self, report, scope="all"):
        """Окно предварительного просмотра синхронизации (ТЗ раздел 5)."""
        win = tk.Toplevel(self.root)
        win.title("Синхронизация — предварительный просмотр")
        win.geometry("640x520")
        self.sync_preview_win = win
        activate_window(win, self.root)
        txt = tk.Text(win, wrap="word", height=18)
        txt.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        txt.insert("1.0", mb.format_sync_report(report))
        txt.configure(state="disabled")

        details = []
        for s in (report.get("texts", {}) or {}).get("sources", []):
            if s.get("new") or s.get("modified") or s.get("missing"):
                details.append("%s: новых %d, изменённых %d, удалённых %d" % (
                    s.get("source_name") or s.get("source_id"),
                    len(s.get("new", [])), len(s.get("modified", [])),
                    len(s.get("missing", []))))
        for d in (report.get("texts", {}) or {}).get("duplicates", []):
            details.append("Дубликат (%s): %s ↔ %s" % (d.get("kind"), d.get("a"), d.get("b")))
        for f in (report.get("fragments", {}) or {}).get("files", []):
            if f.get("new") or f.get("duplicates"):
                details.append("Фрагменты [%s]: новых %d, уже есть %d, дубликатов %d" % (
                    f.get("category_name"), f.get("new", 0), f.get("existing", 0),
                    f.get("duplicates", 0)))
        if details:
            txt.configure(state="normal")
            txt.insert("end", "\n\nПодробности:\n" + "\n".join(details))
            txt.configure(state="disabled")

        # удаления требуют отдельного подтверждения (ТЗ 12 разделы 5, 9)
        n_deleted = self._sync_deleted_count(report)
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))
        for label, cb in (
            ("Применить все изменения",
             lambda: self._sync_apply_from_preview(win, report, scope, False)),
            ("Применить только новые",
             lambda: self._sync_apply_from_preview(win, report, scope, True)),
            ("Применить удаления",
             lambda: self._sync_apply_from_preview(
                 win, report, scope, False, apply_deletions=True,
                 only_deletions=True)),
            ("Оставить удалённые в архиве",
             lambda: self._sync_apply_from_preview(
                 win, report, scope, False, apply_deletions=True,
                 only_deletions=True)),
            ("Открыть список", lambda: self._data_show_list_window(report)),
            ("Пропустить", win.destroy),
            ("Отмена", win.destroy),
        ):
            b = tk.Button(row, text=label, command=cb)
            b.pack(side="left", padx=2)
        if n_deleted:
            warn = tk.Label(
                win, fg="#B71C1C", justify="left", wraplength=600,
                text=("Внимание: найдены удалённые объекты (%d). Удаления "
                      "применяются только отдельной кнопкой — по умолчанию "
                      "они остаются неприменёнными. Физические файлы "
                      "приложения удаляться не будут." % n_deleted))
            warn.pack(fill="x", padx=8, pady=(0, 4))
        return win

    def _sync_deleted_count(self, report):
        t = report.get("texts", {}) or {}
        f = report.get("fragments", {}) or {}
        return int(t.get("missing", 0)) + len(f.get("deleted", []) or [])

    def _sync_apply_from_preview(self, win, report, scope, only_new,
                                 apply_deletions=False, only_deletions=False):
        try:
            win.destroy()
        except Exception:
            pass
        return self._apply_sync_report(report, only_new=only_new, scope=scope,
                                       apply_deletions=apply_deletions,
                                       only_deletions=only_deletions)

    def _data_show_list_window(self, report):
        """Список изменений текстом (для кнопки «Открыть список»)."""
        win = tk.Toplevel(self.root)
        win.title("Список изменений")
        win.geometry("600x420")
        self.sync_list_win = win
        t = tk.Text(win, wrap="word")
        t.pack(fill="both", expand=True, padx=8, pady=8)
        lines = []
        for s in (report.get("texts", {}) or {}).get("sources", []):
            for rec in s.get("new", []):
                lines.append("+ %s (%s)" % (rec.get("relative_path"), s.get("source_name")))
            for rec in s.get("modified", []):
                lines.append("~ %s (%s)" % (rec.get("relative_path"), s.get("source_name")))
            for rec in s.get("missing", []):
                lines.append("- %s (недоступен, не удаляется)" % rec.get("relative_path"))
        for d in (report.get("texts", {}) or {}).get("duplicates", []):
            lines.append("дубликат (%s): %s ↔ %s" % (d.get("kind"), d.get("a"), d.get("b")))
        for f in (report.get("fragments", {}) or {}).get("files", []):
            for v in f.get("plan", {}).get("new", []):
                lines.append("+ [%s] %s" % (f.get("category_name"), v))
            for v in f.get("plan", {}).get("duplicates_inside", []):
                lines.append("дубликат в файле [%s]: %s" % (f.get("category_name"), v))
        for d in (report.get("fragments", {}) or {}).get("deleted", []) or []:
            lines.append("- [%s] %s (удалён из файла %s, категория %s)" % (
                d.get("category_name") or d.get("category_id"),
                d.get("text") or d.get("normalized"),
                d.get("source_file") or "?", d.get("category_name") or ""))
        for d in (report.get("fragments", {}) or {}).get("manual_kept", []) or []:
            lines.append("! [%s] %s — ручной фрагмент, не будет удалён" % (
                d.get("category_name") or d.get("category_id"),
                d.get("text") or d.get("normalized")))
        if not lines:
            lines = ["Изменений нет."]
        t.insert("1.0", "\n".join(lines))
        t.configure(state="disabled")
        return win

    def _apply_sync_report(self, report, only_new=False, scope="all",
                           apply_deletions=None, only_deletions=False):
        """Применить изменения по подтверждённому отчёту. Файлы пользователя
        не удаляются и не переписываются; меняется только служебный индекс,
        в базу добавляются только новые фрагменты.

        Удаления по умолчанию НЕ применяются (ТЗ 12 раздел 9): для них нужна
        отдельная кнопка «Применить удаления» / «Оставить в архиве»
        (apply_deletions=True). После успешного применения baseline
        перестраивается — повторное уведомление не появится."""
        if apply_deletions is None:
            apply_deletions = False
        if only_new:
            apply_deletions = False
        result = {"texts_indexed": 0, "fragments_added": 0, "training": False,
                  "duplicates_cleaned": 0, "messages": [],
                  "deleted_texts": 0, "deleted_fragments": 0,
                  "manual_kept": 0, "change_set_id": report.get("change_set_id", "")}
        if scope in ("all", "texts") and self.mb_dataset is not None:
            try:
                trep = report.get("texts", {}) or {}
                n = 0
                for s in trep.get("sources", []):
                    n += mb.apply_text_scan(
                        self.mb_dataset, s,
                        apply_deletions=bool(apply_deletions))
                    if apply_deletions:
                        result["deleted_texts"] += len(s.get("missing", []))
                result["texts_indexed"] = n
            except Exception as exc:
                result["messages"].append("индекс текстов: %s" % exc)
        if scope in ("all", "fragments") and self.mb_base is not None:
            frep = report.get("fragments", {}) or {}
            if not only_deletions:
                for f in frep.get("files", []):
                    plan = f.get("plan") or {}
                    if not plan.get("ok") or not plan.get("new"):
                        continue
                    try:
                        r = mb.apply_fragment_plan(
                            self.mb_base, f["category_id"], plan,
                            source="sync",
                            apply_deletions=bool(apply_deletions))
                        result["fragments_added"] += r.get("added", 0)
                    except Exception as exc:
                        result["messages"].append("фрагменты: %s" % exc)
                if result["fragments_added"]:
                    self._mb_after_fragment_saved()
            if apply_deletions:
                dels = frep.get("deleted", []) or []
                try:
                    r = mb.apply_fragment_deletions(self.mb_base, dels)
                    result["deleted_fragments"] = r.get("count", 0)
                    result["manual_kept"] = len(r.get("skipped", []))
                except Exception as exc:
                    result["messages"].append("удалённые фрагменты: %s" % exc)
            # вернувшиеся в файл фрагменты снова активны (ТЗ 12 разделы 12, 13)
            try:
                rest = mb.apply_fragment_restores(
                    self.mb_base, frep.get("restored", []) or [])
                result["restored_fragments"] = rest.get("count", 0)
            except Exception as exc:
                result["messages"].append("восстановление фрагментов: %s" % exc)
            if apply_deletions or result["fragments_added"] \
                    or result.get("restored_fragments"):
                try:
                    mb.rebuild_fragment_baseline(
                        self.mb_base, apply_deletions=bool(apply_deletions))
                except Exception:
                    pass
            if result["deleted_fragments"]:
                self._mb_after_fragment_saved()
        if scope == "all":
            try:
                mb.apply_training_scan(report.get("training", {}))
                result["training"] = True
            except Exception:
                pass
        # отметить набор изменений применённым (ТЗ 12 раздел 14)
        try:
            mb.mark_report_applied(
                self.mb_dataset if scope in ("all", "texts") else None,
                self.mb_base if scope in ("all", "fragments") else None,
                report, apply_deletions=bool(apply_deletions))
        except Exception:
            pass
        # индекс вхождений: автоматическая переиндексация — только по настройке
        try:
            if self.var_auto_reindex.get() and self.mb_base is not None:
                self._mb_rebuild_index()
            elif result["fragments_added"] or result["deleted_fragments"]:
                self._mb_mark_index_dirty()
        except Exception:
            pass
        try:
            self._mb_fill_datasets()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._mb_src_fill()
        except Exception:
            pass
        self._data_refresh()
        self._update_counters()
        msg = ("Синхронизация завершена: фрагментов добавлено %d"
               % result["fragments_added"])
        if result["deleted_fragments"]:
            msg += ", в архиве %d" % result["deleted_fragments"]
        if result["deleted_texts"]:
            msg += ", удалённых текстов %d" % result["deleted_texts"]
        if result["manual_kept"]:
            msg += ", ручных не тронуто %d" % result["manual_kept"]
        self._data_set_status(msg + ".")
        self._flash_status(msg + ".")
        return result

    # --- удалённые файлы и фрагменты (ТЗ 12 разделы 5–7, 12, 13)

    def _data_apply_deletions(self, report, scope="all"):
        """«Применить удаления»: удалённые фрагменты уходят в архив
        (active=False), удалённые тексты — в архив sync_state; физические
        файлы не удаляются."""
        return self._apply_sync_report(report, only_new=False, scope=scope,
                                       apply_deletions=True,
                                       only_deletions=True)

    def _data_keep_deleted_in_archive(self, report, scope="all"):
        """«Оставить удалённые записи в архиве»: то же, что применение
        удалений — записи остаются в архиве и не считаются активными."""
        return self._data_apply_deletions(report, scope=scope)

    def _data_restore_deleted_fragment(self, cat_id, frag_id):
        """Вернуть архивный фрагмент в активные (вручную из архива)."""
        ok = False
        try:
            ok = mb.restore_fragment(self.mb_base, cat_id, frag_id)
        except Exception:
            ok = False
        if ok:
            try:
                mb.rebuild_fragment_baseline(self.mb_base)
            except Exception:
                pass
            self._mb_after_fragment_saved()
            self._data_refresh()
            self._flash_status("Фрагмент восстановлен из архива.")
        return ok

    # --- уведомления об изменениях (старт программы и вкладка «База»)

    def _sync_notice_text(self, report):
        lines = ["В подключённых источниках найдены изменения:", ""]
        for s in (report.get("texts", {}) or {}).get("sources", []):
            n_new = len(s.get("new", []))
            n_mod = len(s.get("modified", []))
            n_del = len(s.get("missing", []))
            if not n_new and not n_mod and not n_del:
                continue
            lines.append("%s:" % (s.get("source_name") or s.get("source_id")))
            if n_new:
                lines.append("+%d новых файлов" % n_new)
            if n_mod:
                lines.append("~%d изменённых файлов" % n_mod)
            if n_del:
                lines.append("-%d удалённых файлов" % n_del)
                for rec in s.get("missing", [])[:5]:
                    lines.append("   - %s" % (rec.get("relative_path")
                                              or rec.get("file")))
            lines.append("")
        frep = report.get("fragments", {}) or {}
        n_fdel = len(frep.get("deleted", []) or [])
        if frep.get("new") or frep.get("duplicates") or n_fdel:
            name = (self.mb_base.meta.get("name") if self.mb_base else "База")
            lines.append("База «%s»:" % name)
            if frep.get("new"):
                lines.append("+%d новых фрагментов" % frep.get("new", 0))
            if n_fdel:
                lines.append("-%d удалённых фрагментов" % n_fdel)
                for d in frep.get("deleted", [])[:5]:
                    lines.append("   - %s (%s)" % (
                        d.get("text") or d.get("normalized"),
                        d.get("category_name") or d.get("category_id")))
            if frep.get("duplicates"):
                lines.append("%d возможных дубликатов" % frep.get("duplicates"))
            lines.append("")
        if (report.get("texts", {}) or {}).get("duplicates"):
            lines.append("Возможных дубликатов текстов: %d" % len(
                report["texts"]["duplicates"]))
            lines.append("")
        lines.append("Синхронизировать сейчас?")
        return "\n".join(lines)

    def _sync_notice_signature(self, report):
        """Идентификатор состояния изменений (change_set_id, ТЗ 12 раздел 14):
        одно и то же уведомление не показывается повторно, пока не появятся
        новые изменения. Fallback — счётчики отчёта."""
        cid = report.get("change_set_id")
        if cid:
            return str(cid)
        t = report.get("texts", {}) or {}
        f = report.get("fragments", {}) or {}
        tr = report.get("training", {}) or {}
        parts = [str(t.get("new", 0)), str(t.get("modified", 0)),
                 str(t.get("missing", 0)), str(len(t.get("duplicates", []))),
                 str(f.get("new", 0)), str(f.get("duplicates", 0)),
                 str(len(f.get("deleted", []))),
                 str(len(tr.get("new", [])))]
        return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]

    def _sync_changes_applied(self, report):
        """True, если набор изменений уже применён (baseline актуален) —
        повторное уведомление запрещено (ТЗ 12 разделы 1, 4, 14)."""
        try:
            return bool(mb.change_set_applied(self.mb_dataset, self.mb_base,
                                              report))
        except Exception:
            return False

    def _sync_check(self, trigger="start"):
        """Проверка изменений при старте/открытии вкладки «База». Возвращает
        (report, окно уведомления или None). Уведомление показывается только
        если текущее состояние отличается от последнего применённого
        baseline и набор изменений ещё не подтверждён."""
        rep = self._data_build_report("all")
        self._sync_report = rep
        if not rep.get("has_changes"):
            return rep, None
        if self._sync_changes_applied(rep):
            return rep, None
        sig = self._sync_notice_signature(rep)
        if sig and sig == getattr(self, "_sync_notice_seen", ""):
            return rep, None
        win = self._sync_notice_window(rep, trigger)
        return rep, win

    def _sync_notice_window(self, report, trigger="start"):
        win = tk.Toplevel(self.root)
        win.title("Изменения в подключённых источниках")
        win.geometry("560x360")
        self.sync_notice_win = win
        activate_window(win, self.root)
        txt = tk.Text(win, wrap="word", height=12)
        txt.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        txt.insert("1.0", self._sync_notice_text(report))
        txt.configure(state="disabled")

        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))

        def _sync_now():
            try:
                win.destroy()
            except Exception:
                pass
            self._data_sync("all")

        def _later():
            self._sync_notice_seen = self._sync_notice_signature(report)
            self._save_settings()
            win.destroy()

        def _show_changes():
            self._data_show_list_window(report)

        def _mute():
            self._sync_notice_seen = self._sync_notice_signature(report)
            self._save_settings()
            win.destroy()

        for label, cb in (
            ("Синхронизировать", _sync_now),
            ("Позже", _later),
            ("Показать изменения", _show_changes),
            ("Не показывать до следующего запуска", _mute),
        ):
            b = tk.Button(row, text=label, command=cb)
            b.pack(side="left", padx=2)
        return win

    def _sync_check_on_start(self):
        """Проверка изменений при запуске программы (настройка
        «Проверять изменения при запуске», по умолчанию включена)."""
        try:
            if not self.var_check_changes_on_start.get():
                return None
            # окно скрыто/свёрнуто — не показываем уведомление поверх
            if not self.root.winfo_viewable():
                return None
        except Exception:
            return None
        try:
            rep, win = self._sync_check("start")
            if win is not None:
                self._flash_status("Найдены изменения в подключённых источниках.")
            return rep
        except Exception:
            return None

    def _sync_check_on_base_open(self):
        """Проверка изменений при открытии вкладки «База»: не блокирует
        интерфейс, статус «Проверка источников...»."""
        self._data_set_status("Проверка источников...")

        def _run():
            try:
                rep, win = self._sync_check("base")
                n = self._sync_changes_count(rep) if rep else 0
                self._data_refresh()
                self._data_set_status(
                    ("Найдено изменений: %d · Готово к синхронизации." % n)
                    if n else "Изменений не найдено.")
            except Exception:
                pass

        try:
            self.root.after(120, _run)
        except Exception:
            _run()

    # --- кнопки блока «Датасеты текстов»

    def _data_create_dataset(self):
        self._mb_create_dataset()
        self._data_refresh()

    def _data_connect_dataset(self):
        self._import_dataset()
        self._data_refresh()

    def _data_add_text_folder(self):
        self._mb_src_add_folder()
        self._data_refresh()

    def _data_add_files(self):
        self._mb_src_add_files()
        self._data_refresh()

    def _data_toggle_source(self, enabled):
        if self.mb_dataset is None:
            messagebox.showinfo("Источники", "Сначала выберите датасет.",
                                parent=self.root)
            return None
        src = self._mb_src_by_sel()
        if src is None:
            srcs = self.mb_dataset.sources()
            src = srcs[0] if srcs else None
        if src is None:
            return None
        try:
            self.mb_dataset.set_source_enabled(src.get("id"), bool(enabled))
            self._mb_mark_index_dirty()
            self._mb_src_fill()
            self._data_refresh()
            self._flash_status("Источник %s: %s" % (
                src.get("name"),
                "включён" if enabled else "отключён (файлы на диске сохранены)"))
            return True
        except Exception as exc:
            messagebox.showerror("Источник", str(exc), parent=self.root)
            return False

    def _data_open_source_folder(self):
        self._mb_src_open_folder()

    def _data_remove_source(self):
        self._mb_src_remove()
        self._data_refresh()

    def _data_hard_delete_selected(self):
        """Физическое удаление папки выбранного источника: двойное
        подтверждение + слово УДАЛИТЬ НАВСЕГДА + резервная копия."""
        src = self._mb_src_by_sel()
        if src is None:
            messagebox.showinfo("Удаление", "Выберите источник в списке.",
                                parent=self.root)
            return {"deleted": False, "reason": "no_selection"}
        path = str(src.get("path") or "")
        res = self._confirm_hard_delete(path)
        if res.get("deleted") and self.mb_dataset is not None:
            self.mb_dataset.remove_source(src.get("id"))
            self._data_refresh()
        return res

    def _confirm_hard_delete(self, path):
        """Двойное подтверждение физического удаления пользовательских
        данных (ТЗ раздел 11). Без ввода слова «УДАЛИТЬ НАВСЕГДА» ничего не
        удаляется."""
        info = mb.delete_target_info(path)
        if not info.get("exists"):
            messagebox.showinfo("Удаление", "Путь не найден:\n%s" % path,
                                parent=self.root)
            return {"deleted": False, "reason": "not_found", "path": path}
        text = ("Удалить с диска окончательно?\n\n"
                "Категория операции: физическое удаление (%s)\n"
                "Путь: %s\nФайлов: %d\nРазмер: %d байт\n\n"
                "Данные будут удалены безвозвратно." % (
                    info.get("kind"), info.get("path"), info.get("files", 0),
                    info.get("size", 0)))
        if not messagebox.askyesno("Удалить с диска окончательно", text,
                                   parent=self.root):
            return {"deleted": False, "reason": "cancelled", "path": path}
        # резервная копия перед удалением
        backup_dir = ""
        if messagebox.askyesno(
                "Резервная копия",
                "Создать резервную копию перед удалением?", parent=self.root):
            try:
                bk = mb.make_backup(BACKUPS_DIR, "physical_delete", [path],
                                    note="перед физическим удалением")
                backup_dir = bk.get("dir", "")
            except Exception:
                backup_dir = ""
        word = simpledialog.askstring(
            "Подтверждение удаления",
            "Введите УДАЛИТЬ НАВСЕГДА для окончательного удаления:",
            parent=self.root)
        res = mb.physical_delete(path, word or "", True, True)
        res["backup"] = backup_dir
        if res.get("deleted"):
            self._flash_status("Удалено с диска: %s" % path)
        return res

    # --- кнопки блока «Базы фрагментов»

    def _data_create_base(self):
        name = simpledialog.askstring("Новая база фрагментов", "Название:",
                                      parent=self.root)
        if not name or not name.strip():
            return None
        try:
            slug = mb.slugify(name.strip(), prefix="base")
            d = MARKER_BASES_DIR / slug
            n = 2
            while d.exists():
                d = MARKER_BASES_DIR / ("%s-%d" % (slug, n))
                n += 1
            base = mb.MarkerBase.create(d, name=name.strip())
            self.mb_base = base
            self._save_settings()
            self._mb_fill_base_box()
            self._mb_fill_categories()
            self._mb_fill_fragments()
            self._data_refresh()
            self._flash_status("База фрагментов создана: %s" % name.strip())
            return base
        except Exception as exc:
            messagebox.showerror("База фрагментов", str(exc), parent=self.root)
            return None

    def _data_connect_base(self):
        self._mb_connect_base()
        self._data_refresh()

    def _data_add_category(self):
        self._mb_new_category_base()
        self._data_refresh()

    def _data_toggle_base(self, enabled):
        self.var_base_enabled.set(bool(enabled))
        self._save_settings()
        self._data_refresh()
        self._flash_status("База фрагментов %s." % (
            "включена" if enabled else "отключена (файлы сохранены)"))
        return bool(enabled)

    def _data_open_base_folder(self):
        if self.mb_base is None:
            messagebox.showinfo("База фрагментов", "База не подключена.",
                                parent=self.root)
            return None
        try:
            os.startfile(str(self.mb_base.root_dir))
        except Exception as exc:
            messagebox.showerror("База фрагментов", str(exc), parent=self.root)
        return str(self.mb_base.root_dir)

    def _data_export_base(self):
        if self.mb_base is None:
            return None
        path = filedialog.asksaveasfilename(
            title="Экспорт базы фрагментов", defaultextension=".jsonl",
            initialdir=str(TRAINING_DIR / "exports"),
            filetypes=[("JSONL", "*.jsonl"), ("Все файлы", "*.*")],
            parent=self.root)
        if not path:
            return None
        try:
            n = self.mb_base.export_jsonl(path)
            self._flash_status("База экспортирована: %d фрагментов." % n)
            return n
        except Exception as exc:
            messagebox.showerror("База фрагментов", str(exc), parent=self.root)
            return None

    def _data_import_fragment_file(self):
        """Импорт файла фрагментов: предпросмотр дубликатов, подтверждение,
        очистка исходного файла только по отдельному согласию + бэкап."""
        if self.mb_base is None:
            messagebox.showinfo("Фрагменты", "Сначала подключите базу фрагментов.",
                                parent=self.root)
            return None
        cats = [c for c in self.mb_base.categories() if not c.get("archived")]
        if not cats:
            messagebox.showinfo("Фрагменты", "В базе нет категорий.",
                                parent=self.root)
            return None
        path = filedialog.askopenfilename(
            title="Файл фрагментов",
            filetypes=[("Фрагменты", "*.txt *.csv *.jsonl"),
                       ("Все файлы", "*.*")], parent=self.root)
        if not path:
            return None
        cat = cats[0]
        return self._import_fragment_file_into(path, cat["id"])

    def _import_fragment_file_into(self, path, cat_id):
        plan = mb.fragment_plan(self.mb_base, cat_id, path)
        if not plan.get("ok"):
            messagebox.showerror("Фрагменты", plan.get("error", "Ошибка"),
                                 parent=self.root)
            return plan
        cat = self.mb_base.get_category(cat_id) or {}
        cat_name = cat.get("name", "?")
        # Дубликат — только одинаковый фрагмент ВНУТРИ одной категории.
        # Тот же фрагмент в другой категории — НЕ дубликат (мультикатегорийность).
        summary = import_fragment_summary(plan, cat_name)
        if not messagebox.askyesno(
                "Импорт фрагментов",
                "%s\n\nДобавить новые фрагменты в категорию «%s»?" % (
                    summary, cat.get("name", "?")), parent=self.root):
            return {"added": 0, "skipped": 0, "cancelled": True,
                    "duplicates": plan["duplicates_inside"]}
        res = mb.apply_fragment_plan(self.mb_base, cat_id, plan, source="file")
        # файл фрагментов запоминается в baseline — удаление строки из него
        # будет обнаружено при следующей проверке (ТЗ 12 раздел 7)
        try:
            mb.register_fragment_file(self.mb_base, cat_id, path)
        except Exception:
            pass
        self._mb_after_fragment_saved()
        self._mb_fill_categories()
        self._mb_fill_fragments()
        self._data_refresh()
        self._flash_status("Фрагменты импортированы: +%d (категория «%s»)." % (
            res.get("added", 0), cat.get("name", "?")))
        # дубликаты внутри файла — предложить очистку (только по согласию)
        if plan.get("duplicates_inside"):
            self._offer_fragment_file_cleanup(path, plan)
        return res

    def _offer_fragment_file_cleanup(self, path, plan):
        """«Найдены дубликаты. Очистить исходный файл?» — только по
        подтверждению, перед изменением создаётся резервная копия."""
        choice = messagebox.askyesno(
            "Дубликаты в файле",
            "Найдены дубликаты. Очистить исходный файл?\n"
            "Перед изменением будет создана резервная копия.\n\n"
            "Файл: %s\nДубликатов: %d" % (path, len(plan["duplicates_inside"])),
            parent=self.root)
        if not choice:
            return {"cleaned": False}
        res = mb.cleanup_fragment_file(path, BACKUPS_DIR,
                                       keep_values=plan["values"],
                                       operation="cleanup_duplicates")
        self._flash_status("Файл очищен от дубликатов, резервная копия: %s"
                           % res.get("backup", ""))
        self._data_refresh()
        return res

    # --- кнопки блока «Обучающие данные»

    def _data_open_training_folder(self):
        mb.ensure_training_dirs(TRAINING_DIR)
        try:
            os.startfile(str(TRAINING_DIR / "exports"))
        except Exception as exc:
            messagebox.showerror("Обучающие данные", str(exc), parent=self.root)
        return str(TRAINING_DIR / "exports")

    def _data_create_training_export(self):
        """Обучающий экспорт в data/training/exports (отдельно от датасетов
        и базы фрагментов)."""
        if self.mb_dataset is None or self.mb_base is None:
            messagebox.showinfo("Обучающий экспорт",
                                "Нужны активный датасет и база фрагментов.",
                                parent=self.root)
            return None
        mb.ensure_training_dirs(TRAINING_DIR)
        records, report = mb.build_training_export(self.mb_dataset, self.mb_base)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d")
        out_dir = TRAINING_DIR / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        jl = out_dir / ("export_%s.jsonl" % stamp)
        cv = out_dir / ("export_%s.csv" % stamp)
        try:
            mb.export_training_jsonl(records, jl)
            mb.export_training_csv(records, cv)
        except Exception as exc:
            messagebox.showerror("Обучающий экспорт", str(exc), parent=self.root)
            return None
        self._data_refresh()
        self._flash_status("Обучающий экспорт создан: %s" % jl.name)
        return {"jsonl": str(jl), "csv": str(cv), "report": report}

    def _data_import_prepared(self):
        paths = filedialog.askopenfilenames(
            title="Подготовленные данные (JSONL/CSV)",
            filetypes=[("JSONL/CSV", "*.jsonl *.csv"), ("Все файлы", "*.*")],
            parent=self.root)
        if not paths:
            return None
        if self.mb_dataset is None:
            messagebox.showinfo("Обучающие данные", "Сначала выберите датасет.",
                                parent=self.root)
            return None
        out = []
        for p in paths:
            kind = "jsonl" if p.lower().endswith(".jsonl") else "csv"
            try:
                src = self.mb_dataset.add_source(Path(p).name, p, kind=kind)
                out.append(src)
            except Exception as exc:
                messagebox.showerror("Обучающие данные", str(exc),
                                     parent=self.root)
        self._data_refresh()
        return out

    def _data_show_last_export(self):
        exps = mb.training_exports(TRAINING_DIR)
        if not exps:
            messagebox.showinfo("Обучающий экспорт", "Экспортов пока нет.",
                                parent=self.root)
            return None
        last = exps[-1]
        messagebox.showinfo(
            "Последний обучающий экспорт",
            "Файл: %s\nПуть: %s\nРазмер: %d байт" % (
                last["name"], last["path"], last["size"]), parent=self.root)
        return last

    def _data_open_training_report(self):
        mb.ensure_training_dirs(TRAINING_DIR)
        try:
            os.startfile(str(TRAINING_DIR / "reports"))
        except Exception as exc:
            messagebox.showerror("Обучающие данные", str(exc), parent=self.root)
        return str(TRAINING_DIR / "reports")

    # --- мини-инструкция и папки

    def _data_show_instruction(self):
        messagebox.showinfo("Как подключить данные", self.DATA_HELP_TEXT,
                            parent=self.root)
        return self.DATA_HELP_TEXT

    def _data_open_datasets_folder(self):
        DATASETS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(DATASETS_DIR))
        except Exception as exc:
            messagebox.showerror("Датасеты", str(exc), parent=self.root)
        return str(DATASETS_DIR)

    def _data_open_bases_folder(self):
        MARKER_BASES_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(MARKER_BASES_DIR))
        except Exception as exc:
            messagebox.showerror("Базы фрагментов", str(exc), parent=self.root)
        return str(MARKER_BASES_DIR)

    # --- резервные копии

    def _data_backup_now(self):
        try:
            bk = mb.make_backup(BACKUPS_DIR, "manual",
                                [str(DATASETS_DIR), str(MARKER_BASES_DIR),
                                 str(TRAINING_DIR)], note="ручная копия")
            self._data_refresh()
            self._flash_status("Резервная копия создана: %s" % bk.get("dir", ""))
            return bk
        except Exception as exc:
            messagebox.showerror("Резервные копии", str(exc), parent=self.root)
            return None

    def _data_open_backups(self):
        BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(BACKUPS_DIR))
        except Exception as exc:
            messagebox.showerror("Резервные копии", str(exc), parent=self.root)
        return str(BACKUPS_DIR)

    def _data_restore_backup(self):
        backups = mb.list_backups(BACKUPS_DIR)
        if not backups:
            messagebox.showinfo("Резервные копии", "Резервных копий нет.",
                                parent=self.root)
            return None
        win = tk.Toplevel(self.root)
        win.title("Восстановить из резервной копии")
        win.geometry("520x360")
        self.backup_win = win
        activate_window(win, self.root)
        lb = tk.Listbox(win, exportselection=False)
        lb.pack(fill="both", expand=True, padx=8, pady=8)
        for b in backups:
            lb.insert("end", "%s — %s (%d файлов)" % (
                b["name"], b.get("operation", ""), b.get("files", 0)))
        row = tk.Frame(win)
        row.pack(fill="x", padx=8, pady=(0, 8))

        def _restore():
            sel = lb.curselection()
            if not sel:
                return
            b = backups[sel[0]]
            if not messagebox.askyesno(
                    "Восстановление",
                    "Восстановить файлы из %s?\nСуществующие файлы будут "
                    "перезаписаны." % b["name"], parent=self.root):
                return
            res = mb.restore_backup(b["dir"])
            self._flash_status("Восстановлено файлов: %d" % res.get("restored", 0))
            try:
                win.destroy()
            except Exception:
                pass

        tk.Button(row, text="Восстановить", command=_restore).pack(side="left")
        tk.Button(row, text="Отмена", command=win.destroy).pack(side="left", padx=4)
        return win


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
