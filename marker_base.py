# -*- coding: utf-8 -*-
"""База маркеров, датасеты, индекс вхождений, поиск и экспорт обучения.

Чистая логика без tkinter — всё тестируемо отдельно от GUI.

Сущности (разделение из ТЗ):
1. ТЕКСТЫ пользователя — произведения в датасете (data/datasets/<id>/texts/...)
   или связанные папки вердиктов (data/labeled/<вердикт>/).
2. КАТЕГОРИИ/МАРКЕРЫ — пользовательские группы со стабильным category_id
   (data/marker_bases/<id>/categories/<slug>/category.json).
3. ФРАГМЕНТЫ внутри категорий — слова/фразы с нормализацией, алиасами,
   источником, заметкой и статистикой использования (phrases.jsonl).

Индекс вхождений: index/occurrences.jsonl (авторитетный) +
index/occurrences.sqlite (производный кэш с индексами по dataset_id,
fragment_id, verdict, file, start).
"""
import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

try:
    import perf_profile as perf
except Exception:  # профилирование необязательно и не должно ломать работу
    class _PerfStub(object):
        def note(self, *a, **k):
            return None

        def note_bytes(self, *a, **k):
            return None

        def span(self, *a, **k):
            import contextlib

            @contextlib.contextmanager
            def _cm():
                yield {}
            return _cm()

    perf = _PerfStub()

VERDICTS = ["ИИ", "человек", "на разбор", "пропуск"]

# Папки вердиктов (текущие + легаси) -> канонический вердикт
VERDICT_FOLDERS = {
    "ИИ": ["ИИ", "ai"],
    "человек": ["человек", "human"],
    "на разбор": ["на разбор", "на_разбор", "review"],
    "пропуск": ["пропуск", "skip", "skipped", "quarantine"],
}
FOLDER_VERDICT = {}
for _v, _names in VERDICT_FOLDERS.items():
    for _n in _names:
        FOLDER_VERDICT[_n] = _v

# Папки texts/ нового датасета -> канонический вердикт
DATASET_TEXT_DIRS = {"human": "человек", "ai": "ИИ",
                     "review": "на разбор", "skipped": "пропуск"}
VERDICT_TO_TEXT_DIR = {v: k for k, v in DATASET_TEXT_DIRS.items()}

# Источники текстов датасета (DatasetSource): допустимые типы.
# folder — папка с .txt (рекурсивно); own — texts/<вердикт> самого датасета;
# file/txt — один файл; jsonl/csv/sqlite — файл с записями текстов
# (извлекаются в texts/imported/<source_id>/ при подключении/сканировании).
SOURCE_KINDS = ("folder", "own", "file", "txt", "jsonl", "csv", "sqlite")
FILE_SOURCE_KINDS = ("file", "txt", "jsonl", "csv", "sqlite")

# вердикт -> поле usage (ТЗ раздел 5)
USAGE_KEYS = {"ИИ": "ai_occurrences", "человек": "human_occurrences",
              "на разбор": "review_occurrences", "пропуск": "skip_occurrences"}


def zero_usage():
    """Нулевая статистика использования фрагмента (left join: фрагмент есть
    в базе, но в текстах ещё не найден)."""
    return {"total_occurrences": 0, "works_count": 0,
            "ai_occurrences": 0, "human_occurrences": 0,
            "review_occurrences": 0, "skip_occurrences": 0,
            "other_occurrences": 0}

WORD_CHAR_RE = re.compile(r"[0-9A-Za-z\u0400-\u04FF]")
DASHES = "—–−‒‐"

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def normalize_fragment(text):
    """Нормализация для поиска совпадений: NFC, lowercase, схлопывание
    пробелов, тире/дефисы -> '-', strip. Исходный текст НЕ изменяется —
    нормализованная копия хранится рядом с original в записи фрагмента."""
    if text is None:
        return ""
    t = unicodedata.normalize("NFC", str(text))
    out = []
    prev_ws = False
    for ch in t:
        if ch.isspace():
            if not prev_ws:
                out.append(" ")
            prev_ws = True
            continue
        prev_ws = False
        out.append("-" if ch in DASHES else ch.lower())
    return "".join(out).strip()


def build_norm_map(text, compact=False):
    """(norm_text, pos_map): pos_map[i] — позиция символа norm_text[i]
    в ИСХОДНОМ тексте. Позволяет находить совпадения в нормализованном
    виде и подсвечивать точные символы оригинала.

    compact=True — режим для фраз: пунктуация отбрасывается (буквы/цифры/
    пробелы остаются), поэтому фраза «меж серых зданий» совпадает с текстом
    «меж, серых — зданий», а диапазон попадания накрывает исходные символы
    вместе с пунктуацией внутри."""
    text = unicodedata.normalize("NFC", text or "")
    out = []
    pos = []
    prev_ws = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_ws:
                continue  # схлопнутый пробел: в norm не попадает,
            out.append(" ")  # но диапазон попадания его накрывает
            pos.append(i)
            prev_ws = True
            continue
        if compact and not ch.isalnum():
            # пунктуация не мешает совпадению фразы и НЕ разделяет слова:
            # «серых — зданий» -> «серых зданий» (один пробел), prev_ws не сбрасываем
            continue
        prev_ws = False
        if ch in DASHES:
            out.append("-")
            pos.append(i)
            continue
        low = ch.lower()
        for lc in low:
            out.append(lc)
            pos.append(i)
    return "".join(out), pos


def compact_form(text):
    """Форма фрагмента для сопоставления фраз: только буквы/цифры/пробелы
    (пунктуация и подчёркивания отбрасываются БЕЗ замены на пробел — так же,
    как build_norm_map(compact=True)), нижний регистр, схлопнутые пробелы."""
    t = unicodedata.normalize("NFC", str(text or "")).lower()
    t = re.sub(r"[^\w\s]", "", t, flags=re.UNICODE)
    t = t.replace("_", "")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def find_matches(text, needle_norm, word_boundary=True, norm_cache=None):
    """Совпадения нормализованного фрагмента в тексте.

    needle_norm — уже нормализованная фраза/слово. Возвращает список
    (start, end) в координатах ИСХОДНОГО текста (непересекающиеся).

    Однословный фрагмент ищется в обычном нормализованном виде (пунктуация
    сохраняется); при word_boundary=True слово совпадает только целиком
    (не внутри другого слова: «бетон» не найдётся в «бетончик»).
    Фраза из нескольких слов ищется в компактном виде (пунктуация между
    словами не мешает), но подсветка накрывает точные символы оригинала.

    norm_cache (задача 15) — словарь для переиспользования норм-карты
    текста между вызовами (автоанализ 600 фрагментов строил карту 600 раз)."""
    if not needle_norm:
        return []
    perf.note("searches", 1)
    phrase = " " in needle_norm.strip()
    if norm_cache is None:
        norm_cache = {}
    ck = bool(phrase)
    cached = norm_cache.get(ck)
    if cached is None:
        cached = build_norm_map(text, compact=ck)
        norm_cache[ck] = cached
    norm, pos = cached
    if phrase:
        needle = compact_form(needle_norm)
        boundary = True  # границы фразы — тоже по буквам/цифрам
    else:
        needle = needle_norm
        boundary = word_boundary
    if not norm or not needle:
        return []
    hits = []
    start = 0
    first_ch = needle[0]
    last_ch = needle[-1]
    check_first = boundary and WORD_CHAR_RE.match(first_ch) is not None
    check_last = boundary and WORD_CHAR_RE.match(last_ch) is not None
    while start < len(norm):
        i = norm.find(needle, start)
        if i < 0:
            break
        end = i + len(needle)
        ok = True
        if check_first and i > 0 and WORD_CHAR_RE.match(norm[i - 1]):
            ok = False
        if ok and check_last and end < len(norm) and WORD_CHAR_RE.match(norm[end]):
            ok = False
        if ok:
            s = pos[i]
            e = pos[end - 1] + 1
            hits.append((s, e))
            start = end  # непересекающиеся совпадения
        else:
            start = i + 1
    return hits


def slugify(name, prefix="cat"):
    """Читаемый slug для имени папки категории; кириллица транслитерируется,
    при пустом результате — хэш. Стабильный ID живёт в category.json,
    поэтому переименование папки безопасно."""
    s = unicodedata.normalize("NFC", str(name or "")).lower().strip()
    out = []
    for ch in s:
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isalnum() or ch in "-_":
            out.append(ch)
        elif ch in " —–−":
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")
    if not slug:
        slug = hashlib.sha1(str(name).encode("utf-8")).hexdigest()[:8]
    return "%s-%s" % (prefix, slug[:40])


def new_id(prefix):
    return "%s-%s" % (prefix, uuid.uuid4().hex[:12])


# ============================================== Задача 17: категория ↔ папка

CATEGORY_META_FILE = "category.json"
CATEGORY_ID_FILE = ".category_id"

# Палитра для автоматического цвета новой категории (не по имени!)
CATEGORY_PALETTE = [
    "#FFD54F", "#EF5350", "#FFB74D", "#4FC3F7", "#81D4FA", "#B39DDB",
    "#F48FB1", "#A5D6A7", "#FFF176", "#FF8A65", "#90CAF9", "#CE93D8",
]

_WIN_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {"COM%d" % i for i in range(1, 10)}
    | {"LPT%d" % i for i in range(1, 10)}
)
_BAD_FOLDER_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _hsv_hex(h, s, v):
    """HSV (h в градусах) → '#RRGGBB' — цвет для категорий сверх палитры."""
    import colorsys
    r, g, b = colorsys.hsv_to_rgb((float(h) % 360) / 360.0, s, v)
    return "#%02X%02X%02X" % (int(r * 255), int(g * 255), int(b * 255))


def safe_category_folder_name(name, existing=None):
    """Безопасное имя папки категории для Windows: запрещённые символы
    заменяются пробелами, конечные точки/пробелы убираются, зарезервированные
    имена (CON, NUL, …) получают суффикс, пустое имя не создаётся.
    existing — занятые имена папок: при совпадении добавляется « (2)»."""
    raw = unicodedata.normalize("NFC", str(name or ""))
    s = _BAD_FOLDER_CHARS.sub(" ", raw)
    s = re.sub(r"\s+", " ", s)
    s = s.strip(" .")
    if not s:
        s = "category-%s" % hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    if s.upper() in _WIN_RESERVED_NAMES:
        s = s + "_cat"
    s = s[:80].rstrip(" .")
    if not s:
        s = "category"
    used = {str(e).casefold() for e in (existing or [])}
    if s.casefold() in used:
        base = s
        n = 2
        while ("%s (%d)" % (base, n)).casefold() in used:
            n += 1
        s = "%s (%d)" % (base, n)
    return s


# ==================== Задача 17.1: файлы фрагментов в папке категории

FRAGMENT_FILE_EXTS = (".txt", ".csv", ".tsv", ".json", ".jsonl")
FRAGMENT_SERVICE_NAMES = {
    "category.json", ".category_id", "fragment_sources.json",
    "sync_state.json", "index.json", "profile.json", "stats.json",
    "settings.json", "manifest.json",
}


def is_fragment_file_name(name):
    """True, если файл можно считать источником фрагментов. Служебные файлы
    (category.json, .category_id, скрытые, *.bak, *.tmp, профили) — False."""
    n = str(name or "").strip()
    if not n or n.startswith("."):
        return False
    low = n.lower()
    if low in FRAGMENT_SERVICE_NAMES:
        return False
    if low.endswith(".bak") or low.endswith(".tmp"):
        return False
    if ".bak." in low or ".tmp." in low:
        return False
    return low.endswith(FRAGMENT_FILE_EXTS)


def suggest_category_name(folder_name):
    """Безопасное отображаемое имя по имени папки (fallback, если
    пользователь не задал имя): cat-tupaya-rifma → «Tupaya rifma»."""
    s = str(folder_name or "").strip()
    if s.lower().startswith("cat-"):
        s = s[4:]
    s = re.sub(r"[-_]+", " ", s).strip()
    if not s:
        s = str(folder_name or "Категория").strip() or "Категория"
    return s[:1].upper() + s[1:]


def _file_sha256(path):
    """SHA-256 файла (для сравнения источника по содержимому)."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _values_from_fragment_file(path):
    """Значения фрагментов из одного файла (*.txt, *.csv, *.tsv, *.json,
    *.jsonl). Возвращает список непустых строк."""
    f = Path(path)
    ext = f.suffix.lower()
    out = []
    try:
        if ext == ".jsonl":
            for line in f.read_text(encoding="utf-8-sig",
                                    errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    val = (rec.get("text") or rec.get("fragment")
                           or rec.get("phrase") or rec.get("value"))
                else:
                    val = rec if isinstance(rec, str) else None
                if val and str(val).strip():
                    out.append(str(val).strip())
        elif ext == ".json":
            data = _read_json(f, [])
            if isinstance(data, dict):
                data = (data.get("fragments") or data.get("phrases")
                        or data.get("items") or [])
            for item in (data or []):
                if isinstance(item, str) and item.strip():
                    out.append(item.strip())
                elif isinstance(item, dict):
                    val = (item.get("text") or item.get("fragment")
                           or item.get("phrase") or item.get("value"))
                    if val and str(val).strip():
                        out.append(str(val).strip())
        elif ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            with f.open(encoding="utf-8-sig", newline="") as fh:
                for row in csv.reader(fh, delimiter=delim):
                    if row and row[0].strip():
                        out.append(row[0].strip())
        else:
            for line in f.read_text(encoding="utf-8-sig",
                                    errors="replace").splitlines():
                if line.strip():
                    out.append(line.strip())
    except Exception:
        return out
    return out


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


# ============================================================ БАЗА МАРКЕРОВ

class MarkerBase:
    """База маркеров: data/marker_bases/<base_id>/
        base.json
        categories/<slug>/category.json
        categories/<slug>/phrases.jsonl   (авторитетный список фрагментов)
        categories/<slug>/phrases.txt     (человекочитаемая копия)
    """

    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)
        self.meta_file = self.root_dir / "base.json"
        self.cats_dir = self.root_dir / "categories"
        self.meta = _read_json(self.meta_file, {})
        if not self.meta:
            self.meta = {"id": self.root_dir.name,
                         "name": self.root_dir.name,
                         "created_at": now_iso()}
        # Кэш чтения с диска (задача 15): категории, фрагменты, индекс
        # normalized -> (категория, фрагмент). Ключи — mtime/size файлов,
        # поэтому устаревшие данные не возвращаются; мутаторы сбрасывают кэш.
        self._cache_lock = threading.RLock()
        self._cats_cache = None       # (signature, [cat, ...])
        self._frags_cache = {}        # cat_id -> (mtime_ns, size, [frag, ...])
        self._norm_cache = None       # (signature, {norm: [(cat, frag), ...]})
        self._id_cache = None         # frag_id -> frag
        self.cache_hits = 0
        self.cache_misses = 0

    # --- Задача 16: рифмовочные группы (отдельная сущность, НЕ фрагменты) ---

    @property
    def groups_file(self):
        """Файл рифмовочных групп базы (рядом с base.json)."""
        return self.root_dir / "rhyme_groups.json"

    def rhyme_groups(self, include_archived=True):
        """Список рифмовочных групп базы. Группа — не набор обычных маркеров:
        её участники НЕ становятся автоматически связанными словами."""
        d = _read_json(self.groups_file, {})
        groups = d.get("groups") if isinstance(d, dict) else d
        if not isinstance(groups, list):
            groups = []
        out = []
        for g in groups:
            if not isinstance(g, dict):
                continue
            ng = _rhyme_group_normalize(g)
            if not include_archived and ng.get("archived"):
                continue
            out.append(ng)
        return out

    def _write_rhyme_groups(self, groups):
        self.root_dir.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "groups": [dict(g) for g in groups]}
        _write_json(self.groups_file, data)

    def get_rhyme_group(self, group_id):
        for g in self.rhyme_groups(include_archived=True):
            if g.get("group_id") == group_id:
                return g
        return None

    def _new_group_id(self, name):
        used = {g.get("group_id") for g in self.rhyme_groups(include_archived=True)}
        base = "rg-%s" % (slugify(name or "group") or "group")
        if base not in used:
            return base
        n = 2
        while "%s-%d" % (base, n) in used:
            n += 1
        return "%s-%d" % (base, n)

    def create_rhyme_group(self, name, members=None, category_id=None,
                           group_type="rhyme_family", params=None,
                           source="manual", group_id=None, active=True):
        """Создать рифмовочную группу. members — строки или словари
        {"text", "fragment_id"}. Возвращает запись группы."""
        groups = self.rhyme_groups(include_archived=True)
        gid = group_id or self._new_group_id(name)
        if any(g.get("group_id") == gid for g in groups):
            gid = self._new_group_id(name)
        now = now_iso()
        rec = _rhyme_group_normalize({
            "group_id": gid,
            "name": str(name or "Рифмовочная группа").strip(),
            "group_type": group_type or "rhyme_family",
            "category_id": category_id,
            "members": [dict(m) if isinstance(m, dict) else {"text": m}
                        for m in (members or [])],
            "params": dict(params or {}),
            "active": bool(active),
            "archived": False,
            "source": source or "manual",
            "created_at": now,
            "updated_at": now,
        })
        groups.append(rec)
        self._write_rhyme_groups(groups)
        return rec

    def update_rhyme_group(self, group_id, **fields):
        """Обновить поля группы (name, category_id, group_type, params,
        active, archived, members). Возвращает запись или None."""
        groups = self.rhyme_groups(include_archived=True)
        out = None
        for i, g in enumerate(groups):
            if g.get("group_id") != group_id:
                continue
            g = dict(g)
            if "params" in fields and fields["params"] is not None:
                prm = dict(g.get("params") or {})
                prm.update(fields.pop("params"))
                g["params"] = prm
            for k in ("name", "category_id", "group_type", "active",
                      "archived", "members", "source", "note"):
                if k in fields:
                    g[k] = fields[k]
            g["updated_at"] = now_iso()
            g = _rhyme_group_normalize(g)
            groups[i] = g
            out = g
            break
        if out is not None:
            self._write_rhyme_groups(groups)
        return out

    def archive_rhyme_group(self, group_id, archived=True):
        return self.update_rhyme_group(group_id, archived=bool(archived))

    def delete_rhyme_group(self, group_id):
        """Удалить группу (связи группы, не обычные категории)."""
        groups = self.rhyme_groups(include_archived=True)
        keep = [g for g in groups if g.get("group_id") != group_id]
        if len(keep) == len(groups):
            return False
        self._write_rhyme_groups(keep)
        return True

    def add_rhyme_member(self, group_id, text, fragment_id=None):
        """Добавить участника в группу. Возвращает {"status", "member"}."""
        text = str(text or "").strip()
        if not text:
            return {"status": "empty", "member": None}
        g = self.get_rhyme_group(group_id)
        if g is None:
            return {"status": "missing_group", "member": None}
        norm = normalize_fragment(text)
        members = list(g.get("members") or [])
        for m in members:
            if normalize_fragment(m.get("text")) == norm:
                return {"status": "exists", "member": m}
        if fragment_id is None:
            found = self.find_fragment_anywhere(text)
            if found:
                fragment_id = found[0][1].get("id")
        rec = {"fragment_id": fragment_id, "text": text,
               "normalized": norm}
        members.append(rec)
        self.update_rhyme_group(group_id, members=members)
        return {"status": "added", "member": rec}

    def remove_rhyme_member(self, group_id, text=None, fragment_id=None):
        """Убрать участника ТОЛЬКО из группы. Обычные категории и фрагменты
        не трогаются."""
        g = self.get_rhyme_group(group_id)
        if g is None:
            return {"status": "missing_group", "member": None}
        members = list(g.get("members") or [])
        norm = normalize_fragment(text) if text is not None else None
        removed = None
        keep = []
        for m in members:
            hit = False
            if fragment_id is not None and m.get("fragment_id") == fragment_id:
                hit = True
            elif norm is not None and normalize_fragment(m.get("text")) == norm:
                hit = True
            if hit and removed is None:
                removed = m
            else:
                keep.append(m)
        if removed is None:
            return {"status": "missing", "member": None}
        self.update_rhyme_group(group_id, members=keep)
        return {"status": "removed", "member": removed}

    def rhyme_group_usage(self, group_id):
        """Где встречаются участники группы: [{text, categories: [имя, ...]}]."""
        g = self.get_rhyme_group(group_id)
        if g is None:
            return []
        out = []
        for m in g.get("members") or []:
            found = self.find_fragment_anywhere(m.get("text") or "")
            out.append({"text": m.get("text") or "",
                        "categories": [c.get("name") for c, f in found]})
        return out

    def invalidate(self, cat_id=None):
        """Сбросить кэш базы (всю или одну категорию)."""
        with self._cache_lock:
            if cat_id is None:
                self._cats_cache = None
                self._frags_cache.clear()
                self._norm_cache = None
                self._id_cache = None
            else:
                self._frags_cache.pop(cat_id, None)
                self._norm_cache = None
                self._id_cache = None

    def _cats_signature(self):
        """Сигнатура каталога категорий: имена + mtime/size category.json."""
        if not self.cats_dir.exists():
            return ()
        items = []
        try:
            entries = list(self.cats_dir.iterdir())
        except Exception:
            return ()
        for p in entries:
            if not p.is_dir():
                continue
            cj = p / "category.json"
            try:
                st = cj.stat()
                items.append((p.name, st.st_mtime_ns, st.st_size))
            except Exception:
                items.append((p.name, 0, 0))
        try:
            st = self.cats_index_file.stat()
            items.append(("__index__", st.st_mtime_ns, st.st_size))
        except Exception:
            pass
        items.sort()
        return tuple(items)

    # --- создание/открытие
    @classmethod
    def create(cls, root_dir, name=None, description=""):
        base = cls(root_dir)
        base.root_dir.mkdir(parents=True, exist_ok=True)
        base.cats_dir.mkdir(parents=True, exist_ok=True)
        base.meta = {"id": base.root_dir.name,
                     "name": name or base.root_dir.name,
                     "description": description,
                     "created_at": now_iso()}
        base._write_meta()
        return base

    def _write_meta(self):
        self.meta_file.parent.mkdir(parents=True, exist_ok=True)
        self.meta_file.write_text(json.dumps(self.meta, ensure_ascii=False,
                                             indent=1), encoding="utf-8")

    def save(self):
        self._write_meta()

    # --- категории
    def _cat_dir(self, cat):
        """Папка категории: сначала реально существующая (_dir), затем
        folder_name, затем slug. Имя папки не является идентификатором —
        идентификатор это category_id в category.json / .category_id."""
        d = cat.get("_dir")
        if d:
            p = Path(d)
            if p.exists():
                return p
        folder = (cat.get("folder_name") or cat.get("slug")
                  or safe_category_folder_name(cat.get("name", "")))
        return self.cats_dir / folder

    def _read_categories_from_disk(self):
        out = []
        if not self.cats_dir.exists():
            return out
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir():
                continue
            cj = p / CATEGORY_META_FILE
            cid_file = self._read_category_id_file(p)
            if cj.exists():
                cat = _read_json(cj, {})
                if not cat:
                    continue
                # .category_id главнее (служебный файл, задача 17)
                cat["id"] = cid_file or cat.get("id") or p.name
                cat["category_id"] = cat["id"]
                cat["folder_name"] = cat.get("folder_name") or cat.get("slug") or p.name
                cat["slug"] = cat.get("slug") or p.name
                cat["_dir"] = str(p)
                cat["_folder"] = p.name
                cat["_folder_mismatch"] = (p.name != cat["folder_name"])
            else:
                # папка без category.json — не удаляем, помечаем как нераспознанную
                cat = {"id": cid_file or p.name, "category_id": cid_file or p.name,
                       "name": p.name, "folder_name": p.name, "slug": p.name,
                       "color": "#CCCCCC", "active": True, "archived": False,
                       "unrecognized": True, "_dir": str(p), "_folder": p.name,
                       "_folder_mismatch": False}
            out.append(cat)
        # задача 17: категории из реестра, чья папка исчезла, не теряются —
        # помечаются missing (статус «Папка отсутствует»)
        try:
            present = {c.get("id") for c in out}
            for cid, info in self._cats_index().items():
                if cid in present:
                    continue
                folder = info.get("folder_name") or ""
                out.append({"id": cid, "category_id": cid,
                            "name": info.get("name") or folder or cid,
                            "folder_name": folder, "slug": folder,
                            "color": info.get("color") or "#CCCCCC",
                            "polarity": info.get("polarity") or "neutral",
                            "active": True, "archived": False,
                            "missing": True, "_dir": str(self.cats_dir / folder),
                            "_folder": folder, "_folder_mismatch": False})
        except Exception:
            pass
        return out

    def categories(self, include_archived=True):
        """Все категории базы. Источник истины — category.json внутри папки
        (имя папки может быть изменено вручную — ID из JSON важнее).
        Чтение кэшируется по сигнатуре каталога (mtime/size category.json)."""
        sig = self._cats_signature()
        with self._cache_lock:
            cached = self._cats_cache
        if cached is None or cached[0] != sig:
            with perf.span("mb.categories"):
                data = self._read_categories_from_disk()
                perf.note("files_read", len(data))
                perf.note("disk_reads", 1)
            with self._cache_lock:
                self._cats_cache = (sig, data)
                self.cache_misses += 1
        else:
            self.cache_hits += 1
        cats = [dict(c) for c in (self._cats_cache[1] if self._cats_cache else [])]
        if not include_archived:
            cats = [c for c in cats if not c.get("archived")]
        return cats

    def get_category(self, cat_id):
        for c in self.categories():
            if c.get("id") == cat_id:
                return c
        return None

    def find_category_by_name(self, name):
        n = normalize_fragment(name)
        for c in self.categories():
            if normalize_fragment(c.get("name")) == n:
                return c
        return None

    def _write_category(self, cat):
        cat.setdefault("category_id", cat.get("id"))
        if not cat.get("folder_name"):
            cat["folder_name"] = (cat.get("slug")
                                  or safe_category_folder_name(cat.get("name", "")))
        d = self._cat_dir(cat)
        d.mkdir(parents=True, exist_ok=True)
        cat["folder_name"] = d.name
        data = {k: v for k, v in cat.items() if not k.startswith("_")}
        data["category_id"] = cat.get("id")
        data["folder_name"] = d.name
        data["updated_at"] = now_iso()
        _write_json(d / CATEGORY_META_FILE, data)
        # служебный ID папки (не фрагмент): надёжно узнаём переименование
        try:
            (d / CATEGORY_ID_FILE).write_text(str(cat.get("id") or ""),
                                              encoding="utf-8")
        except Exception:
            pass
        try:
            self._remember_category(cat)
        except Exception:
            pass
        # сбрасываем только метаданные категорий и данные ЭТОЙ категории —
        # кэши фрагментов остальных категорий остаются валидными (задача 15)
        with self._cache_lock:
            self._cats_cache = None
            self._id_cache = None
        self.invalidate(cat.get("id"))
        perf.note("disk_reads", 1)
        return d

    def add_category(self, name, color="#CCCCCC", cat_id=None,
                     description="", slug=None):
        """Создать категорию со стабильным ID. Дедуп по нормализованному
        имени (включая архивные): повтор — возвращает существующую.
        Папка получает безопасное читаемое имя (folder_name), category_id
        пишется в category.json и .category_id."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("пустое имя категории")
        exist = self.find_category_by_name(name)
        if exist:
            return exist
        cid = cat_id or new_id("cat")
        folder = safe_category_folder_name(
            name, existing=self._existing_folder_names())
        cat = {"id": cid, "category_id": cid,
               "name": name,
               "folder_name": folder,
               "slug": slug or slugify(name),
               "color": color,
               "polarity": "neutral",
               "weight": 1.0,
               "description": description,
               "active": True,
               "archived": False,
               "name_revision": 1,
               "created_at": now_iso(),
               "updated_at": now_iso()}
        self._write_category(cat)
        d = self._cat_dir(cat)
        (d / "phrases.jsonl").touch(exist_ok=True)
        (d / "phrases.txt").write_text("", encoding="utf-8")
        self._append_cat_journal({"category_id": cid, "old_name": "",
                                  "new_name": name, "old_folder": "",
                                  "new_folder": folder, "source": "create"})
        return cat

    def rename_category(self, cat_id, new_name, source="ui"):
        """Переименование через программу: category_id НЕ меняется, имя
        пишется в category.json, папка переименовывается в безопасное имя
        (конфликт — суффикс, перезапись запрещена). Фрагменты, отчёты,
        polarity, цвет, вес и связи с рифмовочными группами сохраняются.
        Если папку переименовать не удалось — имя в базе не меняется."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError("категория %s не найдена" % cat_id)
        new_name = str(new_name or "").strip()
        if not new_name:
            raise ValueError("пустое имя категории")
        clash = self.find_category_by_name(new_name)
        if clash and clash.get("id") != cat_id:
            raise ValueError("категория с именем «%s» уже существует" % new_name)
        old_dir = self._cat_dir(cat)
        old_name = cat.get("name", "")
        old_folder = old_dir.name
        new_folder = safe_category_folder_name(
            new_name, existing=self._existing_folder_names(exclude=old_dir))
        self._backup_category_meta(cat_id, old_dir, reason="rename")
        new_dir = self.cats_dir / new_folder
        if old_dir.exists() and old_dir != new_dir:
            try:
                self._rename_folder_safe(old_dir, new_dir)
            except Exception as exc:
                raise OSError("Не удалось переименовать папку категории. "
                              "Проверьте, не открыта ли она в другом "
                              "приложении. (%s)" % exc)
        cat["name"] = new_name
        cat["folder_name"] = new_folder
        cat["slug"] = slugify(new_name,
                              prefix=str(cat_id).split("-")[0] or "cat")
        cat["name_revision"] = int(cat.get("name_revision") or 0) + 1
        cat["_dir"] = str(new_dir)
        self._write_category(cat)
        self._append_cat_journal({"category_id": cat_id, "old_name": old_name,
                                  "new_name": new_name, "old_folder": old_folder,
                                  "new_folder": new_folder, "source": source})
        self.invalidate()
        return cat

    # --- Задача 17: двусторонняя синхронизация имён категорий и папок -------
    # Правило: category_id — постоянный идентификатор, name — отображаемое
    # имя, folder_name — имя папки на диске. Переименование НЕ создаёт новую
    # категорию и не меняет ID; фрагменты, отчёты, polarity, цвет, вес и
    # связи с рифмовочными группами сохраняются.

    @property
    def cats_index_file(self):
        """Реестр известных категорий (id → name/folder_name) — нужен, чтобы
        отличать переименование папки от новой категории и находить
        исчезнувшие папки."""
        return self.root_dir / "categories_index.json"

    @property
    def cat_journal_file(self):
        """Журнал переименований категорий (история old → new)."""
        return self.root_dir / "category_sync_journal.json"

    @property
    def cat_conflicts_file(self):
        """Нерешённые конфликты «имя папки ↔ category.json»."""
        return self.root_dir / "category_sync_conflicts.json"

    def _backups_root(self):
        for anc in [self.root_dir] + list(self.root_dir.parents):
            if anc.name == "backups":
                return anc
            if anc.name == "data":
                return anc / "backups"
        return self.root_dir / "backups"

    def _backup_category_meta(self, cat_id, folder=None, reason="sync"):
        """Резервная копия метаданных категории (category.json, .category_id)
        в backups/category_meta/<метка времени>/. Возвращает путь или None."""
        src_dir = Path(folder) if folder else None
        if src_dir is None:
            cat = self.get_category(cat_id)
            src_dir = self._cat_dir(cat) if cat else None
        if not src_dir or not src_dir.exists():
            return None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dest = self._backups_root() / "category_meta" / stamp / src_dir.name
        try:
            dest.mkdir(parents=True, exist_ok=True)
            for fname in (CATEGORY_META_FILE, CATEGORY_ID_FILE):
                f = src_dir / fname
                if f.exists():
                    shutil.copy2(str(f), str(dest / fname))
            _write_json(dest / "backup_info.json",
                        {"category_id": cat_id, "source": str(src_dir),
                         "reason": reason, "created_at": now_iso()})
            return str(dest)
        except Exception:
            return None

    def _cats_index(self):
        d = _read_json(self.cats_index_file, {})
        cats = d.get("categories") if isinstance(d, dict) else {}
        return cats if isinstance(cats, dict) else {}

    def _save_cats_index(self, index):
        _write_json(self.cats_index_file,
                    {"version": 1, "categories": dict(index or {})})

    def _remember_category(self, cat):
        if not cat or not cat.get("id"):
            return
        idx = self._cats_index()
        idx[cat["id"]] = {
            "category_id": cat["id"],
            "name": cat.get("name", ""),
            "folder_name": cat.get("folder_name") or cat.get("slug") or "",
            "color": cat.get("color"),
            "polarity": cat.get("polarity"),
            "updated_at": now_iso(),
        }
        self._save_cats_index(idx)

    def _ensure_cats_index(self):
        """Индекс знает все категории, которые сейчас есть на диске."""
        idx = self._cats_index()
        changed = False
        for cat in self.categories():
            if cat.get("unrecognized"):
                continue
            cid = cat.get("id")
            if cid and cid not in idx:
                idx[cid] = {"category_id": cid,
                            "name": cat.get("name", ""),
                            "folder_name": cat.get("folder_name") or "",
                            "color": cat.get("color"),
                            "polarity": cat.get("polarity"),
                            "updated_at": now_iso()}
                changed = True
        if changed:
            self._save_cats_index(idx)
        return idx

    def category_journal(self, limit=100):
        d = _read_json(self.cat_journal_file, {})
        hist = d.get("history") if isinstance(d, dict) else []
        if not isinstance(hist, list):
            hist = []
        return list(hist[-int(limit):]) if limit else list(hist)

    def _append_cat_journal(self, entry):
        d = _read_json(self.cat_journal_file, {})
        hist = d.get("history") if isinstance(d, dict) else []
        if not isinstance(hist, list):
            hist = []
        rec = dict(entry)
        rec.setdefault("changed_at", now_iso())
        hist.append(rec)
        _write_json(self.cat_journal_file,
                    {"version": 1, "history": hist[-500:]})
        return rec

    def category_sync_conflicts(self):
        d = _read_json(self.cat_conflicts_file, {})
        items = d.get("conflicts") if isinstance(d, dict) else []
        return list(items or [])

    def _save_cat_conflicts(self, items):
        _write_json(self.cat_conflicts_file,
                    {"version": 1, "conflicts": list(items)})

    def _record_cat_conflict(self, conflict):
        items = self.category_sync_conflicts()
        c = dict(conflict)
        c.setdefault("detected_at", now_iso())
        key = (c.get("category_id"), c.get("folder"), c.get("json_name"))
        items = [i for i in items
                 if (i.get("category_id"), i.get("folder"),
                     i.get("json_name")) != key]
        items.append(c)
        self._save_cat_conflicts(items)
        return c

    def _clear_cat_conflict(self, category_id):
        items = self.category_sync_conflicts()
        keep = [i for i in items if i.get("category_id") != category_id]
        if len(keep) != len(items):
            self._save_cat_conflicts(keep)

    def _read_category_id_file(self, folder):
        """ID из служебного файла .category_id (не фрагмент!)."""
        try:
            f = Path(folder) / CATEGORY_ID_FILE
            if f.exists():
                return f.read_text(encoding="utf-8-sig").strip() or None
        except Exception:
            pass
        return None

    def get_category_by_id(self, category_id):
        return self.get_category(category_id)

    def get_category_folder(self, category_id):
        cat = self.get_category(category_id)
        if not cat:
            return None
        return self._cat_dir(cat)

    def get_category_by_folder_name(self, name):
        want = str(name or "").casefold()
        if not want:
            return None
        for cat in self.categories():
            if str(cat.get("folder_name") or "").casefold() == want:
                return cat
            d = self._cat_dir(cat)
            if d.name.casefold() == want:
                return cat
        return None

    def _rename_folder_safe(self, old_dir, new_dir):
        """Безопасное переименование папки: целевой путь проверяется,
        существующая папка не перезаписывается; старая папка удаляется
        только самим переименованием."""
        old_dir = Path(old_dir)
        new_dir = Path(new_dir)
        if not old_dir.exists():
            return False
        if old_dir == new_dir:
            return True
        if new_dir.exists():
            raise FileExistsError("папка «%s» уже существует" % new_dir.name)
        try:
            os.replace(str(old_dir), str(new_dir))
        except OSError:
            try:
                old_dir.rename(new_dir)
            except OSError as exc:
                raise OSError(
                    "папку «%s» не удалось переименовать (закройте "
                    "проводник/редактор, использующий её)" % old_dir.name) from exc
        return True

    def _existing_folder_names(self, exclude=None):
        out = []
        if self.cats_dir.exists():
            ex = Path(exclude).resolve() if exclude else None
            for p in self.cats_dir.iterdir():
                if not p.is_dir():
                    continue
                if ex is not None:
                    try:
                        if p.resolve() == ex:
                            continue
                    except Exception:
                        pass
                out.append(p.name)
        return out

    # --- Задача 17.1: файлы фрагментов в реальной структуре категории ------

    @property
    def fragment_sources_file(self):
        """Состояние источников фрагментов: путь, mtime, размер, hash."""
        return self.root_dir / "fragment_sources.json"

    def fragment_sources(self):
        d = _read_json(self.fragment_sources_file, {})
        cats = d.get("categories") if isinstance(d, dict) else {}
        return cats if isinstance(cats, dict) else {}

    def _save_fragment_sources(self, cats):
        _write_json(self.fragment_sources_file,
                    {"version": 1, "categories": dict(cats or {})})

    def _set_fragment_source(self, cat_id, path, info):
        cats = self.fragment_sources()
        state = cats.setdefault(cat_id, {})
        state[str(path)] = dict(info)
        self._save_fragment_sources(cats)
        return state[str(path)]

    def scan_category_files(self, folder, skip_store=False):
        """Файлы фрагментов папки категории: корень папки, подпапка phrases/
        и одна вложенная папка. Служебные файлы (category.json, .category_id,
        *.bak, *.tmp, скрытые, профили) пропускаются.
        skip_store=True — не считать собственными файлами хранения категории
        (phrases.jsonl и phrases.txt рядом с ним) источниками."""
        folder = Path(folder)
        out = []
        if not folder.is_dir():
            return out
        has_store = (folder / "phrases.jsonl").exists()
        for root, dirs, files in os.walk(str(folder)):
            rp = Path(root)
            try:
                rel_dir = rp.relative_to(folder)
            except Exception:
                rel_dir = Path(".")
            depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
            if depth >= 2:
                dirs[:] = []
            dirs[:] = [d for d in sorted(dirs)
                       if not d.startswith(".") and d != "_imported"]
            if depth > 2:
                continue
            for fn in sorted(files):
                if not is_fragment_file_name(fn):
                    continue
                if skip_store and depth == 0:
                    if fn.lower() == "phrases.jsonl":
                        continue
                    if fn.lower() == "phrases.txt" and has_store:
                        continue
                f = rp / fn
                try:
                    st = f.stat()
                except Exception:
                    continue
                rel = f.relative_to(folder).as_posix()
                out.append({"path": str(f), "rel": rel, "name": fn,
                            "ext": f.suffix.lower(), "depth": depth,
                            "size": st.st_size, "mtime": st.st_mtime_ns})
        out.sort(key=lambda x: x["rel"])
        return out

    def light_scan_metadata(self):
        """Лёгкое сканирование только метаданных (без чтения файлов и
        хешей) — при открытии вкладки «База»."""
        res = {"status": "ok", "new_folders": [], "renames": [], "missing": [],
               "categories": 0, "warnings": [], "errors": []}
        try:
            res["new_folders"] = self.detect_new_category_directories(count=False)
            res["renames"] = self.detect_category_renames()
            res["missing"] = self.detect_missing_category_directories()
            res["categories"] = len(self.categories())
        except Exception as exc:
            res["status"] = "error"
            res["errors"].append(str(exc))
        return res

    def detect_fragment_file_events(self, compute_hash=True):
        """События файлов фрагментов (только чтение, ничего не меняется):
        новая категория, новый файл, изменённый файл, удалённый файл,
        переименованный файл. Сравнение источника: путь, mtime, размер, hash."""
        out = {"status": "preview", "new_categories": [], "new_files": [],
               "changed_files": [], "removed_files": [], "renamed_files": [],
               "categories": [], "warnings": [], "errors": []}
        if not self.cats_dir.exists():
            return out
        try:
            out["new_categories"] = self.detect_new_category_directories(count=True)
        except Exception as exc:
            out["errors"].append(str(exc))
        sources = self.fragment_sources()
        for cat in self.categories():
            if cat.get("unrecognized") or cat.get("missing"):
                continue
            cid = cat.get("id")
            folder = self._cat_dir(cat)
            if not cid or not folder.is_dir():
                continue
            state = sources.get(cid) or {}
            files = self.scan_category_files(folder, skip_store=True)
            current = {f["path"]: f for f in files}
            out["categories"].append({"category_id": cid,
                                      "name": cat.get("name"),
                                      "folder": folder.name,
                                      "files": len(files)})
            for f in files:
                old = state.get(f["path"])
                h = _file_sha256(f["path"]) if compute_hash else ""
                count = len(_values_from_fragment_file(f["path"]))
                base_info = {"category_id": cid,
                             "category_name": cat.get("name"),
                             "folder": folder.name,
                             "path": f["path"], "rel": f["rel"],
                             "name": f["name"], "size": f["size"],
                             "mtime": f["mtime"], "hash": h,
                             "count": count}
                if old is None:
                    renamed_from = None
                    if h:
                        for op, oi in state.items():
                            if op in current or oi.get("removed"):
                                continue
                            if oi.get("hash") == h:
                                renamed_from = (op, oi)
                                break
                    if renamed_from:
                        info = dict(base_info)
                        info["event"] = "renamed_file"
                        info["action"] = "rename_file"
                        info["old_path"] = renamed_from[0]
                        info["old_rel"] = renamed_from[1].get("rel")
                        info["label"] = "Файл фрагментов переименован"
                        out["renamed_files"].append(info)
                    elif count > 0:
                        info = dict(base_info)
                        info["event"] = "new_file"
                        info["action"] = "import_file"
                        info["label"] = "Новый файл фрагментов"
                        out["new_files"].append(info)
                else:
                    changed = (old.get("mtime") != f["mtime"]
                               or old.get("size") != f["size"]
                               or bool(h and old.get("hash")
                                       and old.get("hash") != h))
                    if changed:
                        info = dict(base_info)
                        info["event"] = "changed_file"
                        info["action"] = "reimport_file"
                        info["label"] = "Файл фрагментов изменён"
                        info["old_size"] = old.get("size")
                        info["old_hash"] = old.get("hash")
                        out["changed_files"].append(info)
            renamed_old = {r.get("old_path") for r in out["renamed_files"]}
            for op, oi in state.items():
                if op in current or oi.get("removed") or op in renamed_old:
                    continue
                out["removed_files"].append({
                    "category_id": cid, "category_name": cat.get("name"),
                    "folder": folder.name, "path": op,
                    "rel": oi.get("rel"), "name": oi.get("name"),
                    "event": "removed_file", "action": "mark_removed",
                    "label": "Файл фрагментов удалён"})
        return out

    def _import_from_fragment_file(self, cat_id, path, rel):
        """Импорт значений из файла в категорию (дубликаты пропускаются).
        Сохраняет source_file (относительный путь) и source_type."""
        values = _values_from_fragment_file(path)
        added = 0
        for val in values:
            rec = self.add_fragment(cat_id, val, source="file:%s" % rel,
                                    source_file=rel,
                                    source_type="external_file")
            if rec is not None:
                added += 1
        return {"added": added, "total": len(values)}

    def apply_fragment_file_events(self, events=None, selected=None,
                                   name_for=None, create_categories=True):
        """Применить события файлов фрагментов (только после подтверждения).
        selected — набор ключей (path файла или папка новой категории),
        None — применить все. name_for(folder) → имя новой категории.
        Кэш обновляется только для затронутых категорий (без полной
        переиндексации вхождений)."""
        res = {"status": "ok", "applied": [], "errors": [], "warnings": [],
               "imported": 0, "created": []}
        ev = events if events is not None else self.detect_fragment_file_events()
        sel = None if selected is None else set(str(s) for s in selected)

        def _want(key):
            return sel is None or str(key) in sel

        if create_categories:
            for item in ev.get("new_categories") or []:
                if not (_want(item.get("folder")) or _want(item.get("path"))):
                    continue
                try:
                    nm = None
                    if callable(name_for):
                        nm = name_for(item.get("folder"))
                    r = self.create_category_from_directory(
                        item["path"], preview=False, name=nm)
                    if r.get("status") == "ok":
                        res["created"].append({"category_id": r["category_id"],
                                               "name": r.get("new_name"),
                                               "folder": item.get("folder")})
                        res["applied"].append({
                            "action": "create_category",
                            "folder": item.get("folder"),
                            "category_id": r["category_id"],
                            "name": r.get("new_name"),
                            "added": r.get("added", 0)})
                    else:
                        res["errors"].extend(r.get("errors") or [])
                except Exception as exc:
                    res["errors"].append("%s: %s" % (item.get("folder"), exc))
        for kind in ("new_files", "changed_files", "renamed_files"):
            for info in ev.get(kind) or []:
                if not _want(info.get("path")):
                    continue
                cid = info.get("category_id")
                cat = self.get_category(cid)
                if cat is None:
                    res["warnings"].append("категория не найдена: %s" % cid)
                    continue
                try:
                    imp = self._import_from_fragment_file(
                        cid, info["path"], info.get("rel") or info.get("name"))
                    res["imported"] += imp["added"]
                    if kind == "renamed_files" and info.get("old_path"):
                        cats = self.fragment_sources()
                        st = cats.get(cid) or {}
                        st.pop(info["old_path"], None)
                        cats[cid] = st
                        self._save_fragment_sources(cats)
                    self._set_fragment_source(cid, info["path"], {
                        "path": info["path"], "rel": info.get("rel"),
                        "name": info.get("name"), "size": info.get("size"),
                        "mtime": info.get("mtime"), "hash": info.get("hash"),
                        "category_id": cid, "imported_at": now_iso(),
                        "imported": imp["added"], "total": imp["total"],
                        "removed": False})
                    res["applied"].append({"action": info.get("action"),
                                           "category_id": cid,
                                           "path": info["path"],
                                           "event": info.get("event"),
                                           "added": imp["added"]})
                    self.invalidate(cid)
                except Exception as exc:
                    res["errors"].append("%s: %s" % (info.get("path"), exc))
        for info in ev.get("removed_files") or []:
            if not _want(info.get("path")):
                continue
            cid = info.get("category_id")
            try:
                cats = self.fragment_sources()
                st = cats.get(cid) or {}
                rec = st.get(info["path"])
                if rec is not None:
                    rec = dict(rec)
                    rec["removed"] = True
                    rec["removed_at"] = now_iso()
                    st[info["path"]] = rec
                    cats[cid] = st
                    self._save_fragment_sources(cats)
                res["applied"].append({"action": "mark_removed",
                                       "category_id": cid,
                                       "path": info["path"],
                                       "event": "removed_file"})
            except Exception as exc:
                res["errors"].append("%s: %s" % (info.get("path"), exc))
        if res["errors"]:
            res["status"] = "error"
        return res

    def scan_category_directories(self):
        """Список папок категорий с метаданными и файлами фрагментов
        (только чтение). Папки cat-... — допустимые папки категорий;
        отсутствие category.json или .category_id не игнорируется."""
        out = []
        if not self.cats_dir.exists():
            return out
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            cj = p / CATEGORY_META_FILE
            meta = _read_json(cj, {}) if cj.exists() else {}
            if not isinstance(meta, dict):
                meta = {}
            cid = self._read_category_id_file(p) or meta.get("id")
            fd = self.scan_category_files(p)
            files = [x["rel"] for x in fd]
            unknown = []
            for f in sorted(p.iterdir()):
                if f.is_file() and not is_fragment_file_name(f.name) \
                        and f.name not in (CATEGORY_META_FILE,
                                           CATEGORY_ID_FILE) \
                        and not f.name.startswith("."):
                    unknown.append(f.name)
            frags = sum(len(_values_from_fragment_file(x["path"])) for x in fd)
            out.append({"folder": p.name, "path": str(p), "category_id": cid,
                        "has_meta": cj.exists(),
                        "has_id_file": (p / CATEGORY_ID_FILE).exists(),
                        "slug": p.name,
                        "suggested_name": suggest_category_name(p.name),
                        "name": meta.get("name"),
                        "folder_name": meta.get("folder_name"),
                        "files": files, "unknown": unknown,
                        "fragment_files": fd, "fragments": frags,
                        "recognized": bool(cj.exists() or cid)})
        return out

    @staticmethod
    def _count_lines(path):
        try:
            text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            return 0
        return sum(1 for ln in text.splitlines() if ln.strip())

    def detect_category_renames(self):
        """Папки, имя которых отличается от folder_name в category.json
        (папку переименовали вручную на диске)."""
        out = []
        if not self.cats_dir.exists():
            return out
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir():
                continue
            cj = p / CATEGORY_META_FILE
            if not cj.exists():
                continue
            meta = _read_json(cj, {})
            if not isinstance(meta, dict):
                continue
            cid = self._read_category_id_file(p) or meta.get("id") or p.name
            old_folder = meta.get("folder_name") or meta.get("slug") or p.name
            old_name = meta.get("name") or old_folder
            if p.name == old_folder:
                continue
            name_equals_folder = (old_name == old_folder)
            out.append({
                "category_id": cid,
                "old_folder": old_folder,
                "new_folder": p.name,
                "old_name": old_name,
                "new_name": p.name if name_equals_folder else old_name,
                "name_equals_folder": name_equals_folder,
                "path": str(p),
                "action": "rename",
                "status": "preview" if name_equals_folder else "conflict",
            })
        return out

    def detect_new_category_directories(self, count=True):
        """Папки в categories/, не являющиеся известными категориями
        (нет category.json / неизвестный ID). Папки cat-... — допустимые
        папки категорий; отсутствие .category_id не мешает. count=False —
        лёгкий скан без чтения файлов."""
        idx = self._cats_index()
        out = []
        if not self.cats_dir.exists():
            return out
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir() or p.name.startswith("."):
                continue
            cj = p / CATEGORY_META_FILE
            meta = _read_json(cj, {}) if cj.exists() else {}
            if not isinstance(meta, dict):
                meta = {}
            cid = self._read_category_id_file(p) or meta.get("id")
            if cj.exists():
                continue  # существующая категория (возможно, переименованная)
            known = self.get_category(cid) if cid else None
            if cid and (cid in idx or (known and not known.get("unrecognized"))):
                continue
            files, unknown, frags = [], [], 0
            if count:
                fd = self.scan_category_files(p)
                files = [x["rel"] for x in fd]
                frags = sum(len(_values_from_fragment_file(x["path"]))
                            for x in fd)
            else:
                for f in sorted(p.iterdir()):
                    if f.is_dir():
                        files.append(f.name + "/")
                    elif is_fragment_file_name(f.name):
                        files.append(f.name)
            for f in sorted(p.iterdir()):
                if f.is_file() and not is_fragment_file_name(f.name) \
                        and f.name not in (CATEGORY_META_FILE,
                                           CATEGORY_ID_FILE) \
                        and not f.name.startswith("."):
                    unknown.append(f.name)
            out.append({"folder": p.name, "path": str(p), "category_id": cid,
                        "has_meta": False, "slug": p.name,
                        "suggested_name": suggest_category_name(p.name),
                        "name": p.name,
                        "files": files, "unknown": unknown,
                        "fragments": frags if count else None,
                        "action": "create", "status": "preview"})
        return out

    def detect_missing_category_directories(self):
        """Категории из реестра, чьей папки нет на диске (не удаляются!)."""
        idx = self._ensure_cats_index()
        present = set()
        if self.cats_dir.exists():
            for p in self.cats_dir.iterdir():
                if not p.is_dir():
                    continue
                cj = p / CATEGORY_META_FILE
                meta = _read_json(cj, {}) if cj.exists() else {}
                if not isinstance(meta, dict):
                    meta = {}
                cid = self._read_category_id_file(p) or meta.get("id")
                if cid:
                    present.add(cid)
        out = []
        for cid, info in idx.items():
            if cid in present:
                continue
            out.append({"category_id": cid, "name": info.get("name"),
                        "folder_name": info.get("folder_name"),
                        "path": str(self.cats_dir / (info.get("folder_name") or "")),
                        "action": "missing", "status": "preview"})
        return out

    def _adopt_folder_rename(self, item, source="filesystem"):
        """Принять переименование папки: имя категории и folder_name
        обновляются, category_id не меняется."""
        cat = self.get_category(item["category_id"])
        if not cat:
            return None
        folder = Path(item["path"])
        self._backup_category_meta(cat["id"], folder, reason="sync_from_disk")
        old_name = cat.get("name", "")
        old_folder = cat.get("folder_name") or folder.name
        if item.get("name_equals_folder"):
            cat["name"] = item["new_folder"]
            cat["name_revision"] = int(cat.get("name_revision") or 0) + 1
        cat["folder_name"] = item["new_folder"]
        cat["_dir"] = str(folder)
        self._write_category(cat)
        self._append_cat_journal({"category_id": cat["id"],
                                  "old_name": old_name,
                                  "new_name": cat.get("name"),
                                  "old_folder": old_folder,
                                  "new_folder": item["new_folder"],
                                  "source": source})
        self._clear_cat_conflict(cat["id"])
        self.invalidate()
        return cat

    def _repair_folder_to_canonical(self, cat):
        """Программа → диск: вернуть папку к folder_name категории."""
        d = self._cat_dir(cat)
        canonical = cat.get("folder_name") or d.name
        target = self.cats_dir / canonical
        if not d.exists() or d.name == canonical or target.exists():
            return None
        self._backup_category_meta(cat["id"], d, reason="sync_to_disk")
        self._rename_folder_safe(d, target)
        cat["_dir"] = str(target)
        self._write_category(cat)
        self._append_cat_journal({"category_id": cat["id"],
                                  "old_name": cat.get("name"),
                                  "new_name": cat.get("name"),
                                  "old_folder": d.name,
                                  "new_folder": canonical,
                                  "source": "ui"})
        self.invalidate()
        return target

    def sync_category_names(self, preview=True, direction="both",
                            create_new=False):
        """Синхронизация имён категорий и папок.

        direction:
          "from_disk" — принять имена папок как имена категорий;
          "to_disk"   — вернуть папки к именам категорий (программа → диск);
          "both"      — как from_disk (по умолчанию), новые папки только
                        перечисляются, если create_new=False.
        preview=True — ничего не меняет на диске.
        """
        res = {"status": "preview" if preview else "ok",
               "direction": direction, "items": [], "renames": [],
               "new_folders": [], "missing": [], "conflicts": [],
               "applied": [], "warnings": [], "errors": []}
        if direction not in ("from_disk", "to_disk", "both"):
            direction = "both"
            res["direction"] = direction
        renames = self.detect_category_renames()
        new_folders = self.detect_new_category_directories()
        missing = self.detect_missing_category_directories()
        if direction in ("from_disk", "both"):
            for item in renames:
                if item["status"] == "conflict":
                    res["conflicts"].append(item)
                else:
                    res["renames"].append(item)
        elif direction == "to_disk":
            # конфликт «папка ↔ json» тоже решается возвратом папки к
            # каноническому имени программы
            for item in renames:
                res["renames"].append(item)
        res["new_folders"] = new_folders
        res["missing"] = missing
        for r in res["renames"]:
            res["items"].append("rename:%s:%s->%s" % (
                r["category_id"], r["old_folder"], r["new_folder"]))
        for n in res["new_folders"]:
            res["items"].append("new:%s" % n["folder"])
        for m in res["missing"]:
            res["items"].append("missing:%s" % m["category_id"])
        for c in res["conflicts"]:
            res["items"].append("conflict:%s" % c["category_id"])
        if preview:
            res["status"] = "conflict" if res["conflicts"] else "preview"
            return res

        for item in res["renames"]:
            try:
                if direction == "to_disk":
                    cat = self.get_category(item["category_id"])
                    if cat is None:
                        res["warnings"].append(
                            "категория не найдена: %s" % item["category_id"])
                        continue
                    new_dir = self._repair_folder_to_canonical(cat)
                    res["applied"].append({"category_id": item["category_id"],
                                           "action": "rename_folder",
                                           "new_path": str(new_dir)})
                else:
                    cat = self._adopt_folder_rename(item)
                    if cat is None:
                        res["warnings"].append(
                            "категория не найдена: %s" % item["category_id"])
                        continue
                    res["applied"].append({"category_id": cat["id"],
                                           "action": "rename",
                                           "new_name": cat.get("name"),
                                           "new_folder": cat.get("folder_name")})
            except Exception as exc:
                res["errors"].append("%s: %s" % (item.get("old_folder"), exc))
        for c in res["conflicts"]:
            self._record_cat_conflict({
                "category_id": c["category_id"], "folder": c["new_folder"],
                "json_name": c["old_name"], "json_folder": c["old_folder"],
                "action": "conflict",
            })
        if create_new:
            for n in res["new_folders"]:
                try:
                    r = self.create_category_from_directory(n["path"],
                                                            preview=False)
                    if r.get("status") == "ok":
                        res["applied"].append({"category_id": r["category_id"],
                                               "action": "create",
                                               "name": r.get("new_name")})
                    else:
                        res["errors"].extend(r.get("errors") or [])
                except Exception as exc:
                    res["errors"].append("%s: %s" % (n.get("folder"), exc))
        if res["errors"]:
            res["status"] = "error"
        elif res["conflicts"]:
            res["status"] = "conflict"
        else:
            res["status"] = "ok"
        self.invalidate()
        return res

    def resolve_category_sync_conflict(self, category_id, choice,
                                       folder=None, json_name=None):
        """Решение конфликта «имя папки ↔ имя в category.json».

        choice: "folder"  — принять имя папки (переименовать категорию);
                "json"    — принять имя из category.json (переименовать папку);
                "keep"    — оставить как есть (конфликт остаётся в журнале).
        """
        res = {"status": "ok", "category_id": category_id, "action": "conflict",
               "old_name": "", "new_name": "", "old_path": "", "new_path": "",
               "warnings": [], "errors": []}
        cat = self.get_category(category_id)
        if not cat:
            res["status"] = "error"
            res["errors"].append("категория не найдена: %s" % category_id)
            return res
        d = self._cat_dir(cat)
        res["old_name"] = cat.get("name")
        res["old_path"] = str(d)
        if choice == "keep":
            self._record_cat_conflict({"category_id": category_id,
                                       "folder": folder or d.name,
                                       "json_name": json_name or cat.get("name"),
                                       "action": "keep"})
            res["new_name"] = cat.get("name")
            res["new_path"] = str(d)
            res["status"] = "conflict"
            return res
        try:
            if choice == "folder":
                new_name = folder or d.name
                cat = self.rename_category(category_id, new_name,
                                           source="filesystem")
                self._clear_cat_conflict(category_id)
            elif choice == "json":
                new_folder = safe_category_folder_name(
                    cat.get("folder_name") or cat.get("name"),
                    existing=self._existing_folder_names(exclude=d))
                self._backup_category_meta(category_id, d, reason="resolve_json")
                self._rename_folder_safe(d, self.cats_dir / new_folder)
                cat["folder_name"] = new_folder
                cat["_dir"] = str(self.cats_dir / new_folder)
                self._write_category(cat)
                self._append_cat_journal({
                    "category_id": category_id, "old_name": cat.get("name"),
                    "new_name": cat.get("name"), "old_folder": d.name,
                    "new_folder": new_folder, "source": "filesystem"})
                self._clear_cat_conflict(category_id)
                self.invalidate()
            else:
                res["status"] = "error"
                res["errors"].append("неизвестное решение: %s" % choice)
                return res
        except Exception as exc:
            res["status"] = "error"
            res["errors"].append(str(exc))
            return res
        res["new_name"] = cat.get("name")
        res["new_path"] = str(self._cat_dir(cat))
        return res

    def rename_category_folder(self, category_id, new_folder_name,
                               source="filesystem"):
        """Переименовать только папку категории (имя категории не меняется).
        Возвращает структурированный результат."""
        res = {"status": "ok", "category_id": category_id, "action": "rename",
               "old_name": "", "new_name": "", "old_path": "", "new_path": "",
               "warnings": [], "errors": []}
        cat = self.get_category(category_id)
        if not cat:
            res["status"] = "error"
            res["errors"].append("категория не найдена: %s" % category_id)
            return res
        old_dir = self._cat_dir(cat)
        res["old_name"] = cat.get("name")
        res["new_name"] = cat.get("name")
        res["old_path"] = str(old_dir)
        folder = safe_category_folder_name(
            new_folder_name,
            existing=self._existing_folder_names(exclude=old_dir))
        new_dir = self.cats_dir / folder
        if new_dir == old_dir:
            res["status"] = "preview"
            res["new_path"] = str(new_dir)
            res["warnings"].append("имя папки не изменилось")
            return res
        self._backup_category_meta(category_id, old_dir, reason="rename_folder")
        try:
            self._rename_folder_safe(old_dir, new_dir)
        except Exception as exc:
            res["status"] = "error"
            res["errors"].append(str(exc))
            return res
        cat["folder_name"] = new_dir.name
        cat["_dir"] = str(new_dir)
        self._write_category(cat)
        self._append_cat_journal({"category_id": category_id,
                                  "old_name": cat.get("name"),
                                  "new_name": cat.get("name"),
                                  "old_folder": old_dir.name,
                                  "new_folder": new_dir.name,
                                  "source": source})
        self.invalidate()
        res["new_path"] = str(new_dir)
        return res

    def _category_dir_values(self, folder):
        """Значения фрагментов из файлов папки категории (корень, phrases/,
        одна вложенная папка; служебные файлы пропускаются).
        Возвращает [(value, rel_path)]."""
        out = []
        for x in self.scan_category_files(folder):
            for val in _values_from_fragment_file(x["path"]):
                out.append((val, x["rel"]))
        return out

    def create_category_from_directory(self, path, preview=True, color=None,
                                       polarity=None, name=None, cat_id=None):
        """Создать категорию из папки на диске. preview=True — только
        посчитать (ничего не создаётся без подтверждения). Имя папки
        (в т.ч. cat-...) — техническое имя/slug; отображаемое имя берётся из
        category.json, от пользователя или безопасный fallback."""
        p = Path(path)
        res = {"status": "preview" if preview else "ok", "action": "create",
               "category_id": cat_id, "old_name": "", "new_name": name or "",
               "slug": p.name, "folder": p.name,
               "suggested_name": suggest_category_name(p.name),
               "has_meta_name": False,
               "old_path": "", "new_path": str(p), "path": str(p),
               "fragments": 0, "unique": 0, "duplicates": 0, "files": [],
               "fragment_files": [], "unknown": [], "color": color,
               "polarity": polarity or "neutral",
               "warnings": [], "errors": []}
        if not p.is_dir():
            res["status"] = "error"
            res["errors"].append("папка не найдена: %s" % p)
            return res
        meta = _read_json(p / CATEGORY_META_FILE, {})
        if not isinstance(meta, dict):
            meta = {}
        cid = cat_id or self._read_category_id_file(p) or meta.get("id")
        exist_cat = self.get_category(cid) if cid else None
        if cid and exist_cat and not exist_cat.get("unrecognized"):
            res["status"] = "error"
            res["errors"].append("категория %s уже существует" % cid)
            return res
        disp = str(name or meta.get("name")
                   or suggest_category_name(p.name)).strip() or p.name
        res["has_meta_name"] = bool(meta.get("name"))
        res["new_name"] = disp
        res["category_id"] = cid or new_id("cat")
        res["color"] = color or meta.get("color") or self._next_category_color()
        res["polarity"] = polarity or meta.get("polarity") or "neutral"
        fd = self.scan_category_files(p)
        res["fragment_files"] = [x["rel"] for x in fd]
        res["files"] = [x["rel"] for x in fd]
        unknown = []
        for f in sorted(p.iterdir()):
            if f.is_file() and not is_fragment_file_name(f.name) \
                    and f.name not in (CATEGORY_META_FILE, CATEGORY_ID_FILE) \
                    and not f.name.startswith("."):
                unknown.append(f.name)
        res["unknown"] = unknown
        for u in unknown:
            res["warnings"].append("неизвестный файл (не импортирован): %s" % u)
        values = []
        for x in fd:
            for val in _values_from_fragment_file(x["path"]):
                values.append((val, x["rel"]))
        res["fragments"] = len(values)
        seen, uniq = set(), []
        for val, rel in values:
            norm = normalize_fragment(val)
            if not norm:
                continue
            if norm in seen:
                res["duplicates"] += 1
                continue
            seen.add(norm)
            uniq.append((val, rel))
        res["unique"] = len(uniq)
        if preview:
            res["status"] = "preview"
            return res
        if not uniq:
            res["warnings"].append("в папке нет распознанных фрагментов")
        self._backup_category_meta(res["category_id"], p, reason="create_from_dir")
        now = now_iso()
        cat = {"id": res["category_id"], "category_id": res["category_id"],
               "name": disp, "folder_name": p.name,
               "slug": p.name, "color": res["color"],
               "polarity": res["polarity"],
               "weight": float(meta.get("weight") or 1.0),
               "description": meta.get("description") or "",
               "active": True, "archived": bool(meta.get("archived", False)),
               "name_revision": int(meta.get("name_revision") or 1),
               "created_at": meta.get("created_at") or now,
               "updated_at": now, "_dir": str(p)}
        self._write_category(cat)
        added = 0
        for val, rel in uniq:
            rec = self.add_fragment(cat["id"], val,
                                    source="file:%s" % rel,
                                    source_file=rel,
                                    source_type="external_file")
            if rec is not None:
                added += 1
        # состояние источников: путь, mtime, размер, hash (собственные файлы
        # хранения категории не считаются источниками)
        cats_state = self.fragment_sources()
        st = {}
        for x in fd:
            if x["depth"] == 0 and x["name"].lower() in ("phrases.jsonl",
                                                         "phrases.txt"):
                continue
            st[x["path"]] = {"path": x["path"], "rel": x["rel"],
                             "name": x["name"], "size": x["size"],
                             "mtime": x["mtime"],
                             "hash": _file_sha256(x["path"]),
                             "category_id": cat["id"],
                             "imported_at": now, "removed": False}
        cats_state[cat["id"]] = st
        self._save_fragment_sources(cats_state)
        (p / "phrases.jsonl").touch(exist_ok=True)
        frags_now = self.fragments(cat["id"])
        (p / "phrases.txt").write_text(
            "\n".join(f.get("text", "") for f in frags_now)
            + ("\n" if frags_now else ""), encoding="utf-8")
        self._write_category(cat)
        # убираем из реестра случайную запись «нераспознанной папки»
        try:
            idx = self._cats_index()
            if p.name in idx and p.name != cat["id"]:
                idx.pop(p.name, None)
                self._save_cats_index(idx)
        except Exception:
            pass
        self._append_cat_journal({"category_id": cat["id"], "old_name": "",
                                  "new_name": disp, "old_folder": "",
                                  "new_folder": p.name, "source": "directory"})
        self.invalidate(cat["id"])
        res["added"] = added
        res["status"] = "ok"
        return res

    def _next_category_color(self):
        """Следующий цвет из палитры (или сгенерированный) — не по имени."""
        used = {str(c.get("color") or "").upper() for c in self.categories()}
        for col in CATEGORY_PALETTE:
            if col.upper() not in used:
                return col
        h = (len(used) * 47 + 13) % 360
        return _hsv_hex(h, 0.45, 0.95)


    def set_category_active(self, cat_id, active):
        """active=False — мягкое удаление/архив: данные на диске целы."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        cat["active"] = bool(active)
        cat["archived"] = not bool(active)
        self._write_category(cat)
        return cat

    def archive_category(self, cat_id):
        return self.set_category_active(cat_id, False)

    def restore_category(self, cat_id):
        return self.set_category_active(cat_id, True)

    def purge_category(self, cat_id):
        """ОКОНЧАТЕЛЬНОЕ удаление с диска — отдельная операция (в UI —
        с двойным подтверждением)."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        shutil.rmtree(self._cat_dir(cat), ignore_errors=True)
        try:
            idx = self._cats_index()
            if cat_id in idx:
                idx.pop(cat_id, None)
                self._save_cats_index(idx)
        except Exception:
            pass
        self.invalidate()

    def sync_from_disk(self, import_drops=True, adopt_renames=True):
        """Обновление после внешних изменений на диске.

        Задача 17: папка — источник имени. Если папку категории
        переименовали вручную, имя категории (и folder_name) обновляется,
        category_id сохраняется; папка НЕ переименовывается обратно.
        Конфликт «папка ↔ category.json» не решается молча — пишется в
        category_sync_conflicts.json. Новые папки без category.json не
        добавляются молча (только unrecognized в отчёте)."""
        report = {"renamed": 0, "imported": 0, "unrecognized": [],
                  "conflicts": [], "new_folders": []}
        if not self.cats_dir.exists():
            return report
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir():
                continue
            cj = p / CATEGORY_META_FILE
            if cj.exists():
                cat = _read_json(cj, {})
                if not isinstance(cat, dict):
                    report["unrecognized"].append(p.name)
                    continue
                old_folder = cat.get("folder_name") or cat.get("slug") or p.name
                if p.name != old_folder and adopt_renames:
                    # папку переименовали вручную
                    item = {"category_id": (self._read_category_id_file(p)
                                            or cat.get("id") or p.name),
                            "old_folder": old_folder, "new_folder": p.name,
                            "old_name": cat.get("name") or old_folder,
                            "name_equals_folder": (
                                (cat.get("name") or old_folder) == old_folder),
                            "path": str(p)}
                    if item["name_equals_folder"]:
                        self._adopt_folder_rename(item)
                        report["renamed"] += 1
                    else:
                        self._record_cat_conflict({
                            "category_id": item["category_id"],
                            "folder": p.name,
                            "json_name": cat.get("name"),
                            "json_folder": old_folder,
                            "action": "conflict"})
                        report["conflicts"].append(item)
                if import_drops:
                    report["imported"] += self._import_drops(cat, p)
            else:
                report["unrecognized"].append(p.name)
                report["new_folders"].append(p.name)
        self.invalidate()
        return report

    def _import_drops(self, cat, cat_dir):
        """Прямое копирование файлов в папку категории: прочитать, импортировать
        новые строки, не создать дубликаты, сохранить источник; обработанные
        файлы уходят в _imported/."""
        imported_dir = cat_dir / "_imported"
        count = 0
        for f in sorted(cat_dir.glob("*.txt")):
            if f.name == "phrases.txt":
                continue
            try:
                lines = f.read_text(encoding="utf-8-sig", errors="replace")
            except Exception:
                continue
            res = self.add_lines(cat["id"], lines, as_phrases=True,
                                 source="file:%s" % f.name)
            count += res["added"]
            imported_dir.mkdir(exist_ok=True)
            try:
                shutil.move(str(f), str(imported_dir / f.name))
            except Exception:
                pass
        return count

    # --- фрагменты
    def _frag_files(self, cat):
        d = self._cat_dir(cat)
        return d / "phrases.jsonl", d / "phrases.txt"

    def fragments(self, cat_id):
        cat = self.get_category(cat_id)
        if not cat:
            return []
        pj, _ = self._frag_files(cat)
        try:
            st = pj.stat()
            key = (st.st_mtime_ns, st.st_size)
        except Exception:
            return []
        with self._cache_lock:
            cached = self._frags_cache.get(cat_id)
            if cached is not None and cached[0] == key:
                self.cache_hits += 1
                return [dict(f) for f in cached[1]]
        out = []
        with perf.span("mb.fragments"):
            perf.note("files_read", 1)
            perf.note("disk_reads", 1)
            perf.note_bytes(pj)
            for line in pj.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("id"):
                    out.append(rec)
        with self._cache_lock:
            self._frags_cache[cat_id] = (key, out)
            self._norm_cache = None
            self._id_cache = None
            self.cache_misses += 1
        return [dict(f) for f in out]

    def _save_fragments(self, cat, frags):
        pj, pt = self._frag_files(cat)
        pj.parent.mkdir(parents=True, exist_ok=True)
        pj.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n"
                              for f in frags), encoding="utf-8")
        # человекочитаемая копия: один фрагмент в строку
        pt.write_text("\n".join(f.get("text", "") for f in frags) + ("\n" if frags else ""),
                      encoding="utf-8")
        self.invalidate(cat.get("id"))
        perf.note("disk_reads", 2)

    def add_fragment(self, cat_id, text, kind=None, source="manual",
                     note="", aliases=None, force=False, source_file=None,
                     source_type=None):
        """Добавить фрагмент. Дедупликация по (category_id, normalized) —
        при совпадении существующий НЕ меняется (если не force)."""
        text = str(text or "").strip()
        if not text:
            return None
        norm = normalize_fragment(text)
        if not norm:
            return None
        frags = self.fragments(cat_id)
        if not force:
            for f in frags:
                if f.get("normalized") == norm or norm in [
                        normalize_fragment(a) for a in (f.get("aliases") or [])]:
                    return None  # дубликат пропущен
        if kind is None:
            kind = "word" if " " not in norm else "phrase"
        src_file = source_file
        if not src_file and str(source or "").startswith("file:"):
            src_file = str(source)[5:]
        rec = {"id": new_id("frag"),
               "category_id": cat_id,
               "category_name": (self.get_category(cat_id) or {}).get("name", ""),
               "text": text,
               "normalized": norm,
               "kind": kind,
               "aliases": [str(a).strip() for a in (aliases or []) if str(a).strip()],
               "source": source,
               "source_file": src_file,
               "source_type": source_type or ("external_file" if src_file else "manual"),
               "note": note or "",
               "active": True,
               "created_at": now_iso(),
               "updated_at": now_iso()}
        frags.append(rec)
        cat = self.get_category(cat_id)
        self._save_fragments(cat, frags)
        return rec

    def add_lines(self, cat_id, blob, as_phrases=False, source="manual",
                  skip_dupes=True, normalize_case=True):
        """Импорт списка. as_phrases=False: «бетон, неон, моветон» или по
        строкам — каждая строка/запятая = отдельный фрагмент. as_phrases=True:
        каждая строка = фраза (пунктуация внутри сохраняется)."""
        blob = str(blob or "")
        if as_phrases:
            parts = [p.strip() for p in blob.splitlines()]
        else:
            parts = [p.strip() for p in re.split(r"[,\n;]+", blob)]
        added, skipped = 0, 0
        for p in parts:
            if not p:
                continue
            if not normalize_case:
                pass  # регистр сохраняется в text в любом случае
            r = self.add_fragment(cat_id, p, source=source)
            if r:
                added += 1
            else:
                skipped += 1
        return {"added": added, "skipped": skipped}

    def import_file(self, cat_id, path, as_phrases=False, source=None):
        """Импорт файла txt/csv/json/jsonl в категорию."""
        p = Path(path)
        ext = p.suffix.lower()
        source = source or "file:%s" % p.name
        if ext == ".jsonl":
            added = 0
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("text"):
                    if self.add_fragment(cat_id, rec["text"],
                                         kind=rec.get("kind"),
                                         source=source,
                                         note=rec.get("note", "")):
                        added += 1
            return {"added": added, "skipped": 0}
        if ext == ".json":
            data = _read_json(p, [])
            if isinstance(data, dict):
                data = data.get("fragments") or data.get("phrases") or []
            added = 0
            for item in data:
                if isinstance(item, str) and item.strip():
                    if self.add_fragment(cat_id, item, source=source):
                        added += 1
                elif isinstance(item, dict) and item.get("text"):
                    if self.add_fragment(cat_id, item["text"],
                                         kind=item.get("kind"),
                                         source=source):
                        added += 1
            return {"added": added, "skipped": 0}
        if ext == ".csv":
            added = 0
            with p.open(encoding="utf-8-sig", newline="") as fh:
                for row in csv.reader(fh):
                    if not row:
                        continue
                    val = row[0].strip()
                    if val and self.add_fragment(cat_id, val, source=source):
                        added += 1
            return {"added": added, "skipped": 0}
        # txt по умолчанию
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        return self.add_lines(cat_id, text, as_phrases=as_phrases, source=source)

    def update_fragment(self, cat_id, frag_id, **fields):
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        frags = self.fragments(cat_id)
        for f in frags:
            if f.get("id") == frag_id:
                for k, v in fields.items():
                    if v is not None:
                        f[k] = v
                if "text" in fields:
                    f["normalized"] = normalize_fragment(fields["text"])
                f["updated_at"] = now_iso()
                self._save_fragments(cat, frags)
                return f
        raise KeyError(frag_id)

    def move_fragment(self, cat_id, frag_id, new_cat_id):
        """Переместить фрагмент в другую категорию (дедуп по приёмнику)."""
        cat = self.get_category(cat_id)
        new_cat = self.get_category(new_cat_id)
        if not cat or not new_cat:
            raise KeyError("категория не найдена")
        frags = self.fragments(cat_id)
        moved = None
        keep = []
        for f in frags:
            if f.get("id") == frag_id:
                moved = f
            else:
                keep.append(f)
        if not moved:
            raise KeyError(frag_id)
        self._save_fragments(cat, keep)
        exist = self.find_fragment(new_cat_id, moved.get("text", ""))
        if not exist:
            moved["category_id"] = new_cat_id
            moved["category_name"] = new_cat.get("name", "")
            moved["source"] = "moved:%s" % moved.get("source", "?")
            moved["updated_at"] = now_iso()
            dst = self.fragments(new_cat_id)
            dst.append(moved)
            self._save_fragments(new_cat, dst)
        return moved

    def merge_fragment(self, cat_id, frag_id, other_text):
        """«Объединить с фрагментом»: другой вариант написания становится
        алиасом; основной текст и нормализация сохраняются."""
        other_text = str(other_text or "").strip()
        if not other_text:
            return None
        cat = self.get_category(cat_id)
        frags = self.fragments(cat_id)
        for f in frags:
            if f.get("id") == frag_id:
                aliases = f.setdefault("aliases", [])
                if other_text not in aliases:
                    aliases.append(other_text)
                f["updated_at"] = now_iso()
                self._save_fragments(cat, frags)
                return f
        raise KeyError(frag_id)

    def remove_fragment(self, cat_id, frag_id):
        """Удалить фрагмент ИЗ КАТЕГОРИИ (мягко: active=false, запись
        остаётся в jsonl с пометкой — историю не теряем)."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        frags = self.fragments(cat_id)
        found = False
        for f in frags:
            if f.get("id") == frag_id:
                f["active"] = False
                f["updated_at"] = now_iso()
                found = True
        if found:
            self._save_fragments(cat, frags)
        return found

    def find_fragment(self, cat_id, text):
        """Поиск фрагмента в категории по тексту/нормализации/алиасам."""
        norm = normalize_fragment(text)
        for f in self.fragments(cat_id):
            if f.get("normalized") == norm:
                return f
            if any(normalize_fragment(a) == norm for a in (f.get("aliases") or [])):
                return f
        return None

    def _norm_index(self):
        """Индекс normalized -> [(cat, frag)] по кэшированным фрагментам.
        Строится один раз на состояние базы (задача 15)."""
        with self._cache_lock:
            idx = self._norm_cache
        if idx is not None:
            return idx
        idx = {}
        with perf.span("mb.norm_index"):
            for cat in self.categories(include_archived=True):
                for f in self.fragments(cat["id"]):
                    keys = [f.get("normalized")]
                    keys += [normalize_fragment(a)
                             for a in (f.get("aliases") or [])]
                    for key in keys:
                        if key:
                            idx.setdefault(key, []).append((cat, f))
        with self._cache_lock:
            self._norm_cache = idx
        return idx

    def find_fragment_by_id(self, frag_id):
        """Найти фрагмент по id (кэш по id — без обхода всех категорий)."""
        if not frag_id:
            return None
        with self._cache_lock:
            idx = getattr(self, "_id_cache", None)
        if idx is None:
            idx = {}
            for cat in self.categories(include_archived=True):
                for f in self.fragments(cat["id"]):
                    if f.get("id"):
                        idx[f["id"]] = f
            with self._cache_lock:
                self._id_cache = idx
        f = idx.get(frag_id)
        return dict(f) if f else None

    def find_fragment_anywhere(self, text):
        """Ищет фрагмент по нормализованному тексту (и алиасам) во ВСЕХ
        категориях, включая архивные. Возвращает список пар (категория,
        фрагмент) — по нему видно, в каких категориях фрагмент уже есть."""
        norm = normalize_fragment(text)
        out = []
        if not norm:
            return out
        for cat, f in self._norm_index().get(norm, []):
            out.append((dict(cat), dict(f)))
        return out

    def active_fragments(self):
        """Все активные фрагменты всех активных категорий."""
        out = []
        for cat in self.categories(include_archived=False):
            if cat.get("active", True) and not cat.get("archived"):
                for f in self.fragments(cat["id"]):
                    if f.get("active", True):
                        out.append((cat, f))
        return out

    def get_category_fragments(self, category_id, usage=None,
                               include_inactive=False, query=None,
                               exact=False):
        """Фрагменты категории (ВСЕ, включая нулевое использование) с
        присоединённой статистикой usage (left join по fragment_id).
        usage — словарь fragment_id -> usage (из DatasetStore.fragment_usage_map);
        если не передан — нулевой usage. Формат элемента (ТЗ раздел 5):
        {id, text, category_id, category_name, kind, active, source,
         updated_at, usage:{total_occurrences, works_count, ai_occurrences,
         human_occurrences, review_occurrences, skip_occurrences,
         other_occurrences}}.
        """
        cat = self.get_category(category_id)
        if not cat:
            return []
        q = normalize_fragment(query) if query else ""
        out = []
        for f in self.fragments(category_id):
            if not include_inactive and not f.get("active", True):
                continue
            if q:
                hay = [f.get("text", ""), f.get("normalized", ""),
                       f.get("note", ""), f.get("source", "")]
                hay += [a for a in (f.get("aliases") or [])]
                if exact:
                    if not any(normalize_fragment(h) == q for h in hay):
                        continue
                else:
                    if not any(q in normalize_fragment(h) for h in hay):
                        continue
            norm = f.get("normalized") or normalize_fragment(f.get("text", ""))
            u = (usage or {}).get(f.get("id"))
            out.append({"id": f.get("id"),
                        "text": f.get("text"),
                        "category_id": category_id,
                        "category_name": cat.get("name", ""),
                        "kind": f.get("kind") or
                        ("word" if " " not in norm else "phrase"),
                        "active": f.get("active", True),
                        "source": f.get("source", ""),
                        "updated_at": f.get("updated_at", ""),
                        "usage": dict(u) if u else zero_usage()})
        return out

    # ============================================================ редактор базы
    # (задача 15): связь фрагмента с категорией != сам фрагмент;
    # добавление в другую категорию не считается дубликатом.

    def fragment_links(self, text):
        """Все связи фрагмента: [{category_id, category_name, fragment_id,
        active, archived, archived_link}] (включая архивные категории)."""
        out = []
        for cat, f in self.find_fragment_anywhere(text):
            out.append({"category_id": cat.get("id"),
                        "category_name": cat.get("name", "?"),
                        "fragment_id": f.get("id"),
                        "active": bool(f.get("active", True)),
                        "archived": bool(f.get("archived") or
                                         cat.get("archived")),
                        "category_archived": bool(cat.get("archived"))})
        return out

    def add_fragment_to_category(self, cat_id, text, kind=None,
                                 source="manual", note=""):
        """Добавить фрагмент в категорию (связь).

        Возвращает {"status": "empty"|"exists"|"added", "fragment",
        "other_categories": [...]}:
          exists — фрагмент УЖЕ есть в этой категории (дубликат не создан);
          added  — создана связь; текст фрагмента не дублируется логически,
                   если он уже есть в других категориях (это не дубликат).
        """
        text = str(text or "").strip()
        norm = normalize_fragment(text)
        if not text or not norm:
            return {"status": "empty", "fragment": None, "other_categories": []}
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        exist = self.find_fragment(cat_id, text)
        others = [{"category_id": c.get("id"), "category_name": c.get("name", "?"),
                   "fragment_id": f.get("id")}
                  for c, f in self.find_fragment_anywhere(text)
                  if c.get("id") != cat_id]
        if exist is not None:
            return {"status": "exists", "fragment": exist,
                    "other_categories": others}
        rec = self.add_fragment(cat_id, text, kind=kind, source=source,
                                note=note)
        return {"status": "added" if rec else "empty", "fragment": rec,
                "other_categories": others}

    def archive_fragment(self, cat_id, frag_id):
        """Архивировать связь фрагмента с категорией (не удаляет данные)."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        frags = self.fragments(cat_id)
        found = False
        for f in frags:
            if f.get("id") == frag_id:
                f["active"] = False
                f["archived"] = True
                f["archived_at"] = now_iso()
                f["updated_at"] = now_iso()
                found = True
        if found:
            self._save_fragments(cat, frags)
        return found

    def restore_fragment(self, cat_id, frag_id):
        """Восстановить архивный фрагмент (снова участвует в автоанализе)."""
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        frags = self.fragments(cat_id)
        found = False
        for f in frags:
            if f.get("id") == frag_id:
                f["active"] = True
                f["archived"] = False
                f.pop("archived_at", None)
                f["updated_at"] = now_iso()
                found = True
        if found:
            self._save_fragments(cat, frags)
        return found

    def edit_fragment(self, cat_id, frag_id, text=None, kind=None, note=None,
                      source=None, active=None):
        """Изменить фрагмент. Возвращает {"ok", "status", "fragment",
        "old_text", "duplicate"}.

        Текст: при изменении проверяются дубликаты ВНУТРИ категории; старое
        значение пишется в историю (`history`), ревизия увеличивается.
        Старые отчёты не переписываются — изменение влияет на будущий
        автоанализ.
        """
        cat = self.get_category(cat_id)
        if not cat:
            raise KeyError(cat_id)
        frags = self.fragments(cat_id)
        target = None
        for f in frags:
            if f.get("id") == frag_id:
                target = f
                break
        if target is None:
            raise KeyError(frag_id)
        old_text = target.get("text", "")
        new_text = old_text if text is None else str(text).strip()
        if not new_text or not normalize_fragment(new_text):
            return {"ok": False, "status": "empty", "fragment": None,
                    "old_text": old_text, "duplicate": False}
        new_norm = normalize_fragment(new_text)
        duplicate = False
        if new_norm != target.get("normalized"):
            for f in frags:
                if f.get("id") == frag_id:
                    continue
                if f.get("normalized") == new_norm:
                    duplicate = True
                    break
        if duplicate:
            return {"ok": False, "status": "duplicate", "fragment": None,
                    "old_text": old_text, "duplicate": True}
        changed_text = new_text != old_text
        if changed_text:
            hist = list(target.get("history") or [])
            hist.append({"text": old_text, "at": now_iso(),
                         "rev": int(target.get("rev") or 0)})
            target["history"] = hist[-20:]
            target["text"] = new_text
            target["normalized"] = new_norm
            target["rev"] = int(target.get("rev") or 0) + 1
            if kind is None and target.get("kind"):
                kind = None  # тип не меняем автоматически, если не указан
        if kind is not None:
            target["kind"] = kind
        if note is not None:
            target["note"] = note
        if source is not None:
            target["source"] = source
        if active is not None:
            target["active"] = bool(active)
            target["archived"] = not bool(active)
        target["updated_at"] = now_iso()
        self._save_fragments(cat, frags)
        return {"ok": True, "status": "updated", "fragment": dict(target),
                "old_text": old_text, "duplicate": False}

    def delete_fragment_everywhere(self, text, backup_root=None, purge=False):
        """Удалить фрагмент из ВСЕХ категорий.

        По умолчанию (purge=False) — архивирование всех связей (данные на
        диске целы). purge=True — физическое удаление записей из phrases.jsonl
        с обязательной резервной копией (backup_root). Возвращает
        {"mode", "affected", "backup"}.
        """
        norm = normalize_fragment(text)
        if not norm:
            return {"mode": "none", "affected": [], "backup": ""}
        links = self.find_fragment_anywhere(text)
        affected = []
        backup_dir = ""
        if purge:
            paths = []
            for cat in {c.get("id"): c for c, _f in links}.values():
                paths.append(str(self._frag_files(cat)[0]))
            if backup_root and paths:
                res = make_backup(backup_root, "delete_fragment_forever",
                                  paths, note="перед физическим удалением «%s»"
                                  % text)
                backup_dir = res.get("dir", "")
            by_cat = {}
            for cat, f in links:
                by_cat.setdefault(cat.get("id"), set()).add(f.get("id"))
            for cat_id, fids in by_cat.items():
                cat = self.get_category(cat_id)
                if not cat:
                    continue
                keep = [f for f in self.fragments(cat_id)
                        if f.get("id") not in fids]
                self._save_fragments(cat, keep)
                affected.append({"category_id": cat_id,
                                 "category_name": cat.get("name", "?"),
                                 "fragment_id": sorted(fids)})
            return {"mode": "purge", "affected": affected, "backup": backup_dir}
        for cat, f in links:
            if self.archive_fragment(cat.get("id"), f.get("id")):
                affected.append({"category_id": cat.get("id"),
                                 "category_name": cat.get("name", "?"),
                                 "fragment_id": f.get("id")})
        return {"mode": "archive", "affected": affected, "backup": backup_dir}

    def _ref_pair(self, ref):
        """Нормализовать ссылку на фрагмент: (cat_id, frag_id) или
        {"category_id", "fragment_id"} (задача 15)."""
        if isinstance(ref, dict):
            return ref.get("category_id"), ref.get("fragment_id") or ref.get("id")
        try:
            return ref[0], ref[1]
        except Exception:
            return None, None

    def bulk_set_active(self, refs, active):
        """Массово архивировать/восстановить связи. refs — [(cat_id, frag_id)]
        или [{"category_id", "fragment_id"}]."""
        done = 0
        for ref in refs or []:
            cat_id, frag_id = self._ref_pair(ref)
            if not cat_id or not frag_id:
                continue
            try:
                ok = (self.restore_fragment(cat_id, frag_id) if active
                      else self.archive_fragment(cat_id, frag_id))
            except Exception:
                ok = False
            if ok:
                done += 1
        return done

    def bulk_add_to_category(self, texts, target_cat_id):
        """Массово добавить тексты в категорию. Возвращает
        {"added", "existing", "empty"} (без дубликатов внутри категории)."""
        added = existing = empty = 0
        for text in texts or []:
            res = self.add_fragment_to_category(target_cat_id, text)
            if res["status"] == "added":
                added += 1
            elif res["status"] == "exists":
                existing += 1
            else:
                empty += 1
        return {"added": added, "existing": existing, "empty": empty}

    def bulk_preview(self, refs, target_cat_id=None, action="add"):
        """Предпросмотр массовой операции (без изменений на диске)."""
        out = {"selected": len(refs or []), "added": 0, "existing": 0,
               "duplicates": 0, "missing": 0}
        for ref in refs or []:
            cat_id, frag_id = self._ref_pair(ref)
            cat = self.get_category(cat_id) if cat_id else None
            if not cat:
                out["missing"] += 1
                continue
            frag = None
            if frag_id:
                frag = next((f for f in self.fragments(cat_id)
                             if f.get("id") == frag_id), None)
            elif isinstance(ref, dict) and ref.get("text"):
                frag = {"text": ref.get("text")}
            if frag is None:
                out["missing"] += 1
                continue
            if action == "add" and target_cat_id:
                if self.find_fragment(target_cat_id, frag.get("text", "")):
                    out["existing"] += 1
                else:
                    out["added"] += 1
            else:
                out["added"] += 1
        return out

    def search_fragments(self, query="", category_id=None, polarity=None,
                         source=None, kind=None, status="active",
                         usage=None, used=None):
        """Поиск фрагментов по полям (задача 15).

        status: "active" | "archived" | "all".
        used:   None | True (есть использования) | False (нет использований).
        Возвращает список записей с полями: fragment, category,
        categories (все связи), usage.
        """
        q = normalize_fragment(query) if query else ""
        usage = usage or {}
        out = []
        for cat in self.categories(include_archived=(status == "all")):
            if category_id and cat.get("id") != category_id:
                continue
            if polarity and cat_polarity(cat) != polarity:
                continue
            for f in self.fragments(cat["id"]):
                archived = bool(f.get("archived")) or not f.get("active", True)
                if status == "active" and archived:
                    continue
                if status == "archived" and not archived:
                    continue
                if source and str(f.get("source", "")) != source:
                    continue
                if kind and (f.get("kind") or "") != kind:
                    continue
                if q:
                    hay = [f.get("text", ""), f.get("normalized", ""),
                           f.get("note", ""), f.get("source", "")]
                    hay += list(f.get("aliases") or [])
                    if not any(q in normalize_fragment(h) for h in hay):
                        continue
                u = usage.get(f.get("id")) or {}
                if used is True and not int(u.get("total_occurrences", 0)):
                    continue
                if used is False and int(u.get("total_occurrences", 0)):
                    continue
                out.append({"fragment": f, "category": cat,
                            "categories": self.fragment_links(f.get("text", "")),
                            "usage": u})
        return out

    def export_jsonl(self, path, category_ids=None, include_archived=False):
        n = 0
        with open(path, "w", encoding="utf-8") as fh:
            for cat, f in self.active_fragments():
                if category_ids and cat["id"] not in category_ids:
                    continue
                fh.write(json.dumps(f, ensure_ascii=False) + "\n")
                n += 1
        return n

    def export_csv(self, path, category_ids=None):
        n = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "category_id", "category_name", "text",
                        "normalized", "kind", "source", "note", "active",
                        "created_at", "updated_at"])
            for cat, f in self.active_fragments():
                if category_ids and cat["id"] not in category_ids:
                    continue
                w.writerow([f.get("id", ""), f.get("category_id", ""),
                            f.get("category_name", ""), f.get("text", ""),
                            f.get("normalized", ""), f.get("kind", ""),
                            f.get("source", ""), f.get("note", ""),
                            f.get("active", True), f.get("created_at", ""),
                            f.get("updated_at", "")])
                n += 1
        return n


# ============================================================ ДАТАСЕТЫ

class DatasetStore:
    """Датасет: data/datasets/<dataset_id>/
        dataset.json
        texts/{human,ai,review,skipped}/  (или linked/external — см. ниже)
        reports/
        index/occurrences.jsonl + occurrences.sqlite
        metadata/labels.csv

    Режимы sources текстов:
      - собственный: texts/<каталог вердикта>/*.txt;
      - linked: meta["link_path"] — существующая папка с вердикт-папками
        (например data/labeled) — данные НЕ копируются;
      - external: meta["external_path"] — произвольная папка, .txt рекурсивно,
        вердикт по имени подпапки или metadata/labels.csv, иначе «на разбор».
    """

    def __init__(self, root_dir):
        self.root_dir = Path(root_dir)
        self.meta_file = self.root_dir / "dataset.json"
        self.meta = _read_json(self.meta_file, {})
        if not self.meta:
            self.meta = {"id": self.root_dir.name,
                         "name": self.root_dir.name,
                         "created_at": now_iso()}
        # Кэш чтения индекса и статистики (задача 15)
        self._ds_lock = threading.RLock()
        self._records_cache = None   # (key, [records])
        self._usage_cache = None     # (key, (usage, works))
        self._texts_cache = None     # (key, [texts])
        self.ds_cache_hits = 0
        self.ds_cache_misses = 0

    @classmethod
    def create(cls, root_dir, name=None, description="", author="",
               type_="", marker_base="", create_default_categories=False):
        ds = cls(root_dir)
        ds.root_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("reports", "index", "metadata"):
            (ds.root_dir / sub).mkdir(parents=True, exist_ok=True)
        for sub in DATASET_TEXT_DIRS:
            (ds.root_dir / "texts" / sub).mkdir(parents=True, exist_ok=True)
        ds.meta = {"id": ds.root_dir.name,
                   "name": name or ds.root_dir.name,
                   "description": description,
                   "author": author,
                   "type": type_,
                   "marker_base": marker_base,
                   "create_default_categories": bool(create_default_categories),
                   "created_at": now_iso()}
        ds._write_meta()
        ds._write_labels_csv([])
        return ds

    @classmethod
    def link(cls, root_dir, link_path, name=None):
        """Подключить существующую папку текстов как датасет (без копирования)."""
        ds = cls(root_dir)
        ds.root_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("reports", "index", "metadata"):
            (ds.root_dir / sub).mkdir(parents=True, exist_ok=True)
        ds.meta = {"id": ds.root_dir.name,
                   "name": name or ds.root_dir.name,
                   "link_path": str(link_path),
                   "linked": True,
                   "created_at": now_iso()}
        ds._write_meta()
        return ds

    @classmethod
    def attach_external(cls, root_dir, external_path, name=None):
        ds = cls(root_dir)
        ds.root_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("reports", "index", "metadata"):
            (ds.root_dir / sub).mkdir(parents=True, exist_ok=True)
        ds.meta = {"id": ds.root_dir.name,
                   "name": name or ds.root_dir.name,
                   "external_path": str(external_path),
                   "external": True,
                   "created_at": now_iso()}
        ds._write_meta()
        return ds

    def _write_meta(self):
        self.meta_file.parent.mkdir(parents=True, exist_ok=True)
        self.meta_file.write_text(json.dumps(self.meta, ensure_ascii=False,
                                             indent=1), encoding="utf-8")

    def save(self):
        self._write_meta()

    # --- тексты
    def _labels_map(self):
        """filename -> verdict из metadata/labels.csv (или корня linked-папки)."""
        out = {}
        cands = [self.root_dir / "metadata" / "labels.csv"]
        link = self.meta.get("link_path")
        if link:
            cands.append(Path(link) / "labels.csv")
        for cand in cands:
            if not cand.exists():
                continue
            try:
                with cand.open(encoding="utf-8-sig", newline="") as fh:
                    for row in csv.DictReader(fh):
                        fn = (row.get("filename") or "").strip()
                        vd = (row.get("verdict") or "").strip()
                        if fn and vd:
                            out[fn] = vd
            except Exception:
                pass
        return out

    # --- источники текстов (DatasetSource) --------------------------------

    def sources(self):
        """Источники текстов датасета (DatasetSource). Если в dataset.json
        ещё нет списка sources (старый формат) — возвращается один
        виртуальный источник по текущему режиму (own/linked/external):
        поведение texts() не меняется (обратная совместимость)."""
        srcs = self.meta.get("sources")
        if isinstance(srcs, list):
            return [dict(s) for s in srcs if isinstance(s, dict) and s.get("id")]
        return [self._legacy_source()]

    def _enabled_source_ids(self):
        """ID включённых источников (None — источников нет: обратная
        совместимость со старыми индексами без source_id)."""
        srcs = self.sources()
        if not srcs:
            return None
        return {s.get("id") for s in srcs if s.get("enabled", True)}

    def _legacy_source(self):
        base = {"id": "src-main",
                "dataset_id": self.meta.get("id", self.root_dir.name),
                "enabled": True, "label": "", "default_verdict": "на разбор",
                "created_at": self.meta.get("created_at") or now_iso(),
                "updated_at": now_iso()}
        link = self.meta.get("link_path")
        ext = self.meta.get("external_path")
        if link:
            base.update({"name": "Связанная папка", "path": str(link),
                         "kind": "folder"})
        elif ext:
            base.update({"name": "Внешняя папка", "path": str(ext),
                         "kind": "folder"})
        else:
            base.update({"name": "Собственные тексты",
                         "path": str(self.root_dir / "texts"), "kind": "own"})
        return base

    def _save_sources(self, srcs):
        self.meta["sources"] = srcs
        self._write_meta()

    def get_source(self, source_id):
        for s in self.sources():
            if s.get("id") == source_id:
                return s
        return None

    def add_source(self, name, path, kind="folder", label="",
                   default_verdict="на разбор", source_id=None, enabled=True):
        """Добавить источник текстов в датасет. Легаси-режим при первом
        добавлении материализуется в список, чтобы существующие тексты не
        потерялись. Для файловых источников (jsonl/csv/sqlite/txt/file)
        тексты извлекаются в texts/imported/<source_id>/."""
        srcs = self.sources()
        kind = kind if kind in SOURCE_KINDS else "folder"
        if default_verdict not in VERDICTS:
            default_verdict = "на разбор"
        src = {"id": source_id or new_id("src"),
               "dataset_id": self.meta.get("id", self.root_dir.name),
               "name": str(name or Path(str(path)).name or "Источник"),
               "path": str(path), "kind": kind, "enabled": bool(enabled),
               "label": str(label or ""),
               "default_verdict": default_verdict,
               "created_at": now_iso(), "updated_at": now_iso()}
        if kind in FILE_SOURCE_KINDS:
            src["imported_dir"] = str(self.root_dir / "texts" / "imported"
                                      / src["id"])
            src["imported_count"] = self._import_source_file(src)
        srcs.append(src)
        self._save_sources(srcs)
        return src

    def update_source(self, source_id, **fields):
        srcs = self.sources()
        out = None
        allowed = ("name", "label", "path", "kind", "enabled",
                   "default_verdict", "imported_dir", "imported_count")
        for s in srcs:
            if s.get("id") == source_id:
                for k, v in fields.items():
                    if k in allowed:
                        s[k] = v
                s["updated_at"] = now_iso()
                out = s
        self._save_sources(srcs)
        return out

    def set_source_enabled(self, source_id, enabled):
        """Выключенный источник не участвует в текстах/статистике, его
        данные и индекс сохраняются — можно включить обратно."""
        return self.update_source(source_id, enabled=bool(enabled))

    def remove_source(self, source_id):
        """Удалить ПОДКЛЮЧЕНИЕ источника. Файлы на диске НЕ удаляются."""
        srcs = [s for s in self.sources() if s.get("id") != source_id]
        self._save_sources(srcs)
        return len(srcs)

    def _read_source_file_items(self, path, src=None):
        """Прочитать файл-источник (txt/jsonl/csv/sqlite) -> [(verdict, text)]."""
        default_vd = (src or {}).get("default_verdict") or "на разбор"
        p = Path(str(path or ""))
        if not p.exists() or not p.is_file():
            return []
        ext = p.suffix.lower()
        out = []
        try:
            if ext == ".jsonl":
                for line in p.read_text(encoding="utf-8-sig",
                                        errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if isinstance(rec, str):
                        txt, vd = rec, default_vd
                    elif isinstance(rec, dict):
                        txt = (rec.get("text") or rec.get("lyrics")
                               or rec.get("content") or "")
                        vd = rec.get("verdict") or default_vd
                    else:
                        continue
                    if str(txt).strip():
                        out.append((vd if vd in VERDICTS else default_vd,
                                    str(txt)))
            elif ext == ".csv":
                with p.open(encoding="utf-8-sig", newline="") as fh:
                    reader = csv.DictReader(fh)
                    fields = reader.fieldnames or []
                    tcol = next((c for c in ("text", "lyrics", "content",
                                             "Текст") if c in fields), None)
                    vcol = next((c for c in ("verdict", "Вердикт")
                                 if c in fields), None)
                    if tcol:
                        for row in reader:
                            txt = str(row.get(tcol) or "").strip()
                            vd = (row.get(vcol) or default_vd) if vcol \
                                else default_vd
                            if txt:
                                out.append((vd if vd in VERDICTS
                                            else default_vd, txt))
                    else:
                        fh.seek(0)
                        for row in csv.reader(fh):
                            if row and row[0].strip():
                                out.append((default_vd, row[0].strip()))
            elif ext in (".sqlite", ".db"):
                con = sqlite3.connect(str(p))
                try:
                    tables = [r[0] for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'")]
                    for tbl in tables:
                        cols = [c[1] for c in con.execute(
                            "PRAGMA table_info(%s)" % tbl)]
                        tcol = next((c for c in cols if c.lower() in
                                     ("text", "lyrics", "content", "текст")),
                                    None)
                        vcol = next((c for c in cols if c.lower() in
                                     ("verdict", "вердикт")), None)
                        if not tcol:
                            continue
                        q = "SELECT %s%s FROM %s" % (
                            tcol, (", " + vcol) if vcol else "", tbl)
                        for row in con.execute(q):
                            txt = str(row[0] or "").strip()
                            vd = str(row[1] or default_vd) if vcol \
                                else default_vd
                            if txt:
                                out.append((vd if vd in VERDICTS
                                            else default_vd, txt))
                finally:
                    con.close()
            else:  # txt / file / любой текстовый файл
                txt = p.read_text(encoding="utf-8-sig", errors="replace")
                if txt.strip():
                    out.append((default_vd, txt))
        except Exception:
            return out
        return out

    def _import_source_file(self, src):
        """Извлечь тексты из файла-источника в texts/imported/<source_id>/
        <вердикт>/NNNNN.txt. Возвращает число записанных произведений."""
        dest_root = Path(src.get("imported_dir") or (
            self.root_dir / "texts" / "imported" / str(src.get("id"))))
        if dest_root.exists():
            shutil.rmtree(dest_root, ignore_errors=True)
        items = self._read_source_file_items(src.get("path"), src)
        n = 0
        for verdict, text in items:
            sub = VERDICT_TO_TEXT_DIR.get(verdict, "review")
            d = dest_root / sub
            d.mkdir(parents=True, exist_ok=True)
            n += 1
            (d / ("%05d.txt" % n)).write_text(text, encoding="utf-8")
        return n

    def scan_source(self, source_id):
        """Прочитать источник: число произведений и разбивка по вердиктам.
        Для файловых источников — переимпорт, если исходный файл новее."""
        src = self.get_source(source_id)
        if src is None:
            return {"texts": 0, "by_verdict": {}}
        if src.get("kind") in FILE_SOURCE_KINDS:
            p = Path(str(src.get("path") or ""))
            marker = Path(str(src.get("imported_dir") or "")) / ".imported_ts"
            need = True
            if marker.exists() and p.exists():
                try:
                    need = p.stat().st_mtime > marker.stat().st_mtime
                except Exception:
                    need = True
            if need:
                srcs = self.sources()
                for s in srcs:
                    if s.get("id") == source_id:
                        s["imported_count"] = self._import_source_file(s)
                        s["updated_at"] = now_iso()
                self._save_sources(srcs)
                try:
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.write_text(now_iso(), encoding="utf-8")
                except Exception:
                    pass
                src = self.get_source(source_id) or src
        texts = self._source_texts(src, self._labels_map())
        per = {}
        for t in texts:
            per[t["verdict"]] = per.get(t["verdict"], 0) + 1
        return {"texts": len(texts), "by_verdict": per}

    def _source_texts(self, src, labels):
        kind = src.get("kind") or "folder"
        if kind == "own":
            return self._own_texts(Path(src.get("path")
                                        or (self.root_dir / "texts")),
                                   src, labels)
        if kind in FILE_SOURCE_KINDS:
            imp = src.get("imported_dir")
            if imp and Path(imp).exists():
                return self._own_texts(Path(imp), src, labels)
            return []
        root = Path(str(src.get("path") or ""))
        if not root.exists() or not root.is_dir():
            return []
        out = []
        seen = set()
        default_vd = src.get("default_verdict") or "на разбор"
        for p in sorted(root.rglob("*.txt")):
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            vd = labels.get(p.name)
            if not vd:
                vd = FOLDER_VERDICT.get(p.parent.name) \
                    or DATASET_TEXT_DIRS.get(p.parent.name)
            if not vd:
                vd = default_vd
            out.append({"path": p,
                        "verdict": vd if vd in VERDICTS else "на разбор",
                        "rel": str(p), "source_id": src.get("id"),
                        "source_name": src.get("name"), "file": p.name})
        return out

    def _own_texts(self, tdir, src, labels):
        out = []
        if not tdir.exists():
            return out
        for sub, verdict in DATASET_TEXT_DIRS.items():
            d = tdir / sub
            if not d.is_dir():
                continue
            for p in sorted(d.glob("*.txt")):
                vd = labels.get(p.name, verdict)
                out.append({"path": p,
                            "verdict": vd if vd in VERDICTS else verdict,
                            "rel": "texts/%s/%s" % (sub, p.name),
                            "source_id": src.get("id"),
                            "source_name": src.get("name"), "file": p.name})
        return out

    def texts(self, source_ids=None, include_disabled=False):
        """Список произведений текущей базы:
        [{"path": Path, "verdict": str, "rel": str, "source_id": str,
          "source_name": str, "file": str}].
        По умолчанию — только включённые источники датасета; source_ids
        явно ограничивает набор (фильтр источников)."""
        out = []
        labels = self._labels_map()
        want = set(source_ids) if source_ids else None
        # Кэш списка текстов (задача 15): ключ — состав/включённость источников
        # + mtime корневых папок (добавление/удаление файла меняет mtime).
        key_parts = []
        srcs = self.sources()
        for s in srcs:
            p = s.get("path") or s.get("imported_dir") or ""
            try:
                mt = Path(p).stat().st_mtime_ns if p else 0
            except Exception:
                mt = 0
            key_parts.append((s.get("id"), s.get("enabled", True),
                              s.get("kind"), p, mt))
        try:
            lt = self.meta_file.stat().st_mtime_ns
        except Exception:
            lt = 0
        key = (tuple(key_parts), lt, tuple(sorted(want)) if want else None,
               bool(include_disabled))
        with self._ds_lock:
            cached = self._texts_cache
            if cached is not None and cached[0] == key:
                self.ds_cache_hits += 1
                return [dict(t) for t in cached[1]]
        for src in srcs:
            if want is not None and src.get("id") not in want:
                continue
            if want is None and not include_disabled \
                    and not src.get("enabled", True):
                continue
            out.extend(self._source_texts(src, labels))
        with self._ds_lock:
            self._texts_cache = (key, out)
        return [dict(t) for t in out]

    def import_files(self, src_dir, verdict="на разбор"):
        """Импортировать .txt из папки в texts/<verdict>/ (дедуп по хэшу)."""
        src = Path(src_dir)
        if not src.is_dir():
            raise NotADirectoryError(src)
        verdict = verdict if verdict in VERDICTS else "на разбор"
        sub = VERDICT_TO_TEXT_DIR[verdict]
        dest = self.root_dir / "texts" / sub
        dest.mkdir(parents=True, exist_ok=True)
        seen = set()
        for t in self.texts():
            try:
                seen.add(self._text_hash(t["path"].read_text(
                    encoding="utf-8-sig", errors="replace")))
            except Exception:
                pass
        copied = skipped = 0
        for p in sorted(src.rglob("*.txt")):
            try:
                h = self._text_hash(p.read_text(encoding="utf-8-sig",
                                                errors="replace"))
            except Exception:
                continue
            if h in seen:
                skipped += 1
                continue
            seen.add(h)
            target = dest / p.name
            n = 2
            while target.exists():
                target = dest / ("%s_%d%s" % (p.stem, n, p.suffix))
                n += 1
            shutil.copy2(p, target)
            copied += 1
        return {"copied": copied, "skipped": skipped}

    @staticmethod
    def _text_hash(text):
        norm = unicodedata.normalize("NFC", (text or "").lower())
        norm = re.sub(r"[^\w\s]", "", norm, flags=re.UNICODE)
        norm = re.sub(r"\s+", " ", norm).strip()
        return hashlib.sha256(norm.encode("utf-8")).hexdigest()

    def write_labels_csv(self, rows):
        self._write_labels_csv(rows)

    def _write_labels_csv(self, rows):
        d = self.root_dir / "metadata"
        d.mkdir(parents=True, exist_ok=True)
        with (d / "labels.csv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["filename", "verdict", "ts"])
            for fn, vd in rows:
                w.writerow([fn, vd, now_iso()])

    # --- индекс вхождений
    @property
    def index_file(self):
        return self.root_dir / "index" / "occurrences.jsonl"

    @property
    def sqlite_file(self):
        return self.root_dir / "index" / "occurrences.sqlite"

    def invalidate_cache(self):
        """Сбросить кэш индекса и статистики использования (задача 15)."""
        with self._ds_lock:
            self._records_cache = None
            self._usage_cache = None
            self._texts_cache = None

    def index_records(self):
        """Записи индекса (кэш по mtime/size файла индекса)."""
        try:
            st = self.index_file.stat()
            key = (st.st_mtime_ns, st.st_size)
        except Exception:
            return []
        with self._ds_lock:
            cached = self._records_cache
            if cached is not None and cached[0] == key:
                self.ds_cache_hits += 1
                return list(cached[1])
        out = []
        with perf.span("ds.index_records"):
            perf.note("files_read", 1)
            perf.note("disk_reads", 1)
            perf.note_bytes(self.index_file)
            for line in self.index_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
        with self._ds_lock:
            self._records_cache = (key, out)
            self._usage_cache = None
            self.ds_cache_misses += 1
        return list(out)

    def index_is_stale(self, base):
        """Индекс устарел, если есть текст новее индекса, состав базы или
        состав/включённость источников изменились после последней сборки."""
        if not self.index_file.exists():
            return True
        try:
            idx_mtime = self.index_file.stat().st_mtime
        except Exception:
            return True
        for t in self.texts():
            try:
                if t["path"].stat().st_mtime > idx_mtime:
                    return True
            except Exception:
                continue
        meta_t = self.root_dir / "index" / "index_meta.json"
        base_sig = self._base_signature(base)
        if meta_t.exists():
            old = _read_json(meta_t, {})
            if old.get("base_signature") != base_sig:
                return True
            if old.get("sources_signature") != self._sources_signature():
                return True
        return False

    @staticmethod
    def _base_signature(base):
        """Подпись состава базы: id+normalized+active всех фрагментов."""
        items = []
        for cat, f in base.active_fragments():
            items.append("%s:%s:%s" % (f.get("id"), f.get("normalized"),
                                       f.get("active", True)))
        items.sort()
        return hashlib.sha1("\n".join(items).encode("utf-8")).hexdigest()

    def _sources_signature(self):
        """Подпись источников: id + включённость + тип + путь."""
        items = []
        for s in self.sources():
            items.append("%s:%s:%s:%s" % (s.get("id"), s.get("enabled", True),
                                          s.get("kind"), s.get("path")))
        items.sort()
        return hashlib.sha1("\n".join(items).encode("utf-8")).hexdigest()

    def build_index(self, base, build_sqlite=True, source_ids=None):
        """Пересборка индекса вхождений фрагментов в тексты датасета.
        Формат записи (ТЗ):
        {"fragment_id", "category_id", "dataset_id", "source_id", "file",
         "file_path", "title", "author", "verdict", "count",
         "occurrence_count", "matches": [{"start", "end", "text"}]}
        source_ids — переиндексировать только эти источники (записи
        остальных сохраняются); None — все включённые источники.
        """
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        perf.note("index_builds", 1)
        frags = base.active_fragments()
        want = set(source_ids) if source_ids else None
        records = []
        if want is not None:
            records = [r for r in self.index_records()
                       if r.get("source_id") not in want]
        texts = self.texts(source_ids=source_ids)
        author = self.meta.get("author", "")
        ds_id = self.meta.get("id", self.root_dir.name)
        for t in texts:
            try:
                text = t["path"].read_text(encoding="utf-8-sig",
                                           errors="replace")
            except Exception:
                continue
            for cat, f in frags:
                needle = f.get("normalized") or normalize_fragment(f.get("text", ""))
                if not needle:
                    continue
                kind = f.get("kind") or ("word" if " " not in needle else "phrase")
                hits = find_matches(text, needle,
                                    word_boundary=(kind == "word"))
                if not hits:
                    continue
                records.append({
                    "fragment_id": f.get("id"),
                    "category_id": cat.get("id"),
                    "dataset_id": ds_id,
                    "source_id": t.get("source_id"),
                    "file": t["path"].name,
                    "file_path": str(t["path"]),
                    "title": t["path"].stem,
                    "author": author,
                    "verdict": t["verdict"],
                    "count": len(hits),
                    "occurrence_count": len(hits),
                    "matches": [{"start": s, "end": e,
                                 "text": text[s:e]} for s, e in hits],
                })
        with self.index_file.open("w", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        (self.root_dir / "index" / "index_meta.json").write_text(
            json.dumps({"built_at": now_iso(),
                        "base_signature": self._base_signature(base),
                        "sources_signature": self._sources_signature(),
                        "records": len(records)}, ensure_ascii=False),
            encoding="utf-8")
        if build_sqlite:
            try:
                build_sqlite_index(self.index_file, self.sqlite_file)
            except Exception:
                pass  # sqlite — производный кэш, его отсутствие не критично
        self.invalidate_cache()
        return {"records": len(records), "texts": len(texts)}

    def _usage_index(self, source_ids=None):
        """(usage_map, works_map) по индексу: usage — словарь fragment_id ->
        статистика (ТЗ раздел 5); works — fragment_id -> множество
        произведений (source_id, file_path). Результат кэшируется по
        (mtime индекса, выбранные источники, включённые источники)."""
        try:
            st = self.index_file.stat()
            idx_key = (st.st_mtime_ns, st.st_size)
        except Exception:
            idx_key = None
        enabled = self._enabled_source_ids()
        cache_key = (idx_key, tuple(sorted(source_ids)) if source_ids else None,
                     tuple(sorted(enabled)) if enabled is not None else None)
        with self._ds_lock:
            cached = self._usage_cache
            if cached is not None and cached[0] == cache_key:
                self.ds_cache_hits += 1
                return cached[1][0], cached[1][1]
        usage = {}
        works = {}
        want = set(source_ids) if source_ids else None
        for r in self.index_records():
            sid = r.get("source_id")
            # выключенный источник не участвует в счётчиках (ТЗ раздел 10),
            # даже если его записи ещё лежат в индексе
            if sid and enabled is not None and sid not in enabled:
                continue
            if want is not None and sid not in want:
                continue
            fid = r.get("fragment_id")
            if not fid:
                continue
            u = usage.get(fid)
            if u is None:
                u = zero_usage()
                usage[fid] = u
                works[fid] = set()
            cnt = int(r.get("count") or r.get("occurrence_count") or 0)
            u["total_occurrences"] += cnt
            key = USAGE_KEYS.get(r.get("verdict"))
            if key:
                u[key] += cnt
            else:
                u["other_occurrences"] += cnt
            works[fid].add((r.get("source_id") or "",
                            r.get("file_path") or r.get("file") or ""))
        for fid, ws in works.items():
            usage[fid]["works_count"] = len(ws)
        with self._ds_lock:
            self._usage_cache = (cache_key, (usage, works))
        return usage, works

    def fragment_usage_map(self, source_ids=None):
        """fragment_id -> usage (ТЗ раздел 5). Фрагменты без совпадений
        в карту не попадают — left join делает вызывающая сторона."""
        return self._usage_index(source_ids)[0]

    def category_usage(self, base, source_ids=None):
        """Счётчики категорий (ТЗ раздел 2) — раздельные величины:
          fragment_count        — уникальные активные фрагменты категории
                                  (из БАЗЫ маркеров, НЕ из индекса);
          fragment_usage_count  — сколько из них встретились в текстах;
          occurrence_count      — все вхождения фрагментов категории;
          works_count           — уникальные произведения с любым фрагментом.
        """
        usage, works = self._usage_index(source_ids)
        out = {}
        for cat in base.categories():
            act = [f for f in base.fragments(cat["id"])
                   if f.get("active", True)]
            occ = 0
            used = 0
            cat_works = set()
            for f in act:
                u = usage.get(f.get("id"))
                if not u:
                    continue
                occ += u["total_occurrences"]
                if u["total_occurrences"] > 0:
                    used += 1
                cat_works |= works.get(f.get("id"), set())
            out[cat["id"]] = {
                "fragment_count": len(act),
                "fragment_usage_count": used,
                "occurrence_count": occ,
                "works_count": len(cat_works),
            }
        return out

    def fragment_stats(self, base, frag_id, source_ids=None):
        """Статистика использования фрагмента: total, works_count,
        by_verdict, список произведений (с source_id)."""
        stats = {"fragment_id": frag_id, "total": 0, "works_count": 0,
                 "by_verdict": {v: 0 for v in VERDICTS}, "works": []}
        want = set(source_ids) if source_ids else None
        enabled = self._enabled_source_ids()
        for r in self.index_records():
            if r.get("fragment_id") != frag_id:
                continue
            sid = r.get("source_id")
            if sid and enabled is not None and sid not in enabled:
                continue  # выключенный источник не участвует в статистике
            if want is not None and sid not in want:
                continue
            cnt = int(r.get("count") or r.get("occurrence_count") or 0)
            stats["total"] += cnt
            stats["works_count"] += 1
            vd = r.get("verdict")
            if vd in stats["by_verdict"]:
                stats["by_verdict"][vd] += cnt
            stats["works"].append({"file": r.get("file"),
                                   "file_path": r.get("file_path"),
                                   "title": r.get("title")
                                   or Path(r.get("file") or "").stem,
                                   "source_id": r.get("source_id"),
                                   "verdict": vd,
                                   "count": cnt,
                                   "matches": r.get("matches") or []})
        stats["works"].sort(key=lambda w: (-w["count"], w["file"] or ""))
        return stats


def build_sqlite_index(jsonl_path, sqlite_path):
    """Производный SQLite-кэш индекса с индексами по dataset_id,
    fragment_id, verdict, file, start (по одной строке на совпадение)."""
    jsonl_path = Path(jsonl_path)
    sqlite_path = Path(sqlite_path)
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    if sqlite_path.exists():
        sqlite_path.unlink()
    con = sqlite3.connect(str(sqlite_path))
    con.execute("""CREATE TABLE occurrences (
        fragment_id TEXT, dataset_id TEXT, file TEXT, verdict TEXT,
        start INTEGER, end INTEGER, text TEXT)""")
    for col in ("dataset_id", "fragment_id", "verdict", "file", "start"):
        con.execute("CREATE INDEX ix_%s ON occurrences (%s)" % (col, col))
    rows = []
    if jsonl_path.exists():
        for line in jsonl_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            for m in (r.get("matches") or []):
                rows.append((r.get("fragment_id"), r.get("dataset_id"),
                             r.get("file"), r.get("verdict"),
                             m.get("start"), m.get("end"), m.get("text")))
    con.executemany("INSERT INTO occurrences VALUES (?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    return len(rows)


# ============================================================ ОБЪЕДИНЕНИЕ БАЗ

def merge_bases(target, source, conflict="merge"):
    """Объединить source в target.

    Категории сопоставляются по stable ID; если ID нет — по нормализованному
    имени. Конфликт имён (разные ID, одинаковое имя) решается стратегией:
      merge    — слить во существующую категорию;
      rename   — переименовать incoming («Имя (2)»);
      separate — создать отдельную категорию (то же, что rename без конфликта);
      skip     — пропустить.
    Фрагменты дедуплицируются по (category_id, normalized); разные категории
    из-за одинакового текста НЕ объединяются. Источник и дата импорта
    сохраняются (source="import:<имя базы>").
    """
    report = {"categories_merged": 0, "categories_created": 0,
              "categories_skipped": 0, "fragments_added": 0,
              "fragments_skipped": 0}
    src_name = source.meta.get("name") or source.root_dir.name
    by_id = {c["id"]: c for c in target.categories()}
    for scat in source.categories():
        tcat = None
        if scat.get("id") in by_id:
            tcat = by_id[scat["id"]]
        else:
            tcat = target.find_category_by_name(scat.get("name", ""))
        if tcat is None:
            if conflict == "skip":
                report["categories_skipped"] += 1
                continue
            if conflict == "rename":
                base_name = scat.get("name", "")
                nm = "%s (2)" % base_name
                n = 2
                while target.find_category_by_name(nm):
                    n += 1
                    nm = "%s (%d)" % (base_name, n)
                tcat = target.add_category(nm, scat.get("color", "#CCCCCC"))
            else:  # separate
                tcat = target.add_category(scat.get("name", ""),
                                           scat.get("color", "#CCCCCC"))
            report["categories_created"] += 1
        elif tcat.get("id") != scat.get("id"):
            # конфликт имён: существующая категория с тем же именем, но другой ID
            if conflict == "skip":
                report["categories_skipped"] += 1
                continue
            if conflict == "rename":
                nm = "%s (2)" % scat.get("name", "")
                n = 2
                while target.find_category_by_name(nm):
                    n += 1
                    nm = "%s (%d)" % (scat.get("name", ""), n)
                tcat = target.add_category(nm, scat.get("color", "#CCCCCC"))
                report["categories_created"] += 1
            else:  # merge — сливаем в существующую
                report["categories_merged"] += 1
        # фрагменты
        existing = {f.get("normalized") for f in target.fragments(tcat["id"])}
        existing_aliases = set()
        for f in target.fragments(tcat["id"]):
            for a in (f.get("aliases") or []):
                existing_aliases.add(normalize_fragment(a))
        moved = []
        for f in source.fragments(scat["id"]):
            norm = f.get("normalized") or normalize_fragment(f.get("text", ""))
            if norm in existing or norm in existing_aliases:
                report["fragments_skipped"] += 1
                continue
            existing.add(norm)
            nf = dict(f)
            nf["category_id"] = tcat["id"]
            nf["category_name"] = tcat.get("name", "")
            nf["source"] = "import:%s" % src_name
            nf["updated_at"] = now_iso()
            moved.append(nf)
            report["fragments_added"] += 1
        if moved:
            all_frags = target.fragments(tcat["id"]) + moved
            cat_obj = target.get_category(tcat["id"])
            target._save_fragments(cat_obj, all_frags)
    return report


# ============================================================ МИГРАЦИЯ

def migrate_legacy(settings_cats, library_phrases, base, backup_paths=()):
    """Миграция со старой модели: категории settings.json -> категории со
    stable ID; library.json -> категория «Библиотека». Идемпотентна (дедуп
    по имени/тексту). При ошибке — резервные копии указанных файлов."""
    report = {"categories_created": 0, "categories_found": 0,
              "library_imported": 0, "errors": []}
    try:
        for c in (settings_cats or []):
            if isinstance(c, dict):
                name = str(c.get("name") or "").strip()
                color = c.get("color") or "#CCCCCC"
                cat_id = c.get("id")
            else:
                name = str(c).strip()
                color = "#CCCCCC"
                cat_id = None
            if not name:
                continue
            before = bool(base.find_category_by_name(name))
            base.add_category(name, color, cat_id=cat_id)
            if before:
                report["categories_found"] += 1
            else:
                report["categories_created"] += 1
        phrases = [str(p).strip() for p in (library_phrases or [])
                   if str(p).strip()]
        if phrases:
            lib = base.find_category_by_name("Библиотека")
            if not lib:
                lib = base.add_category("Библиотека", "#B2DFDB")
            res = base.add_lines(lib["id"], "\n".join(phrases),
                                 as_phrases=False, source="library")
            report["library_imported"] = res["added"]
    except Exception as e:  # noqa: BLE001 — миграция не должна ронять старт
        report["errors"].append(str(e))
        for p in backup_paths:
            try:
                src = Path(p)
                if src.exists():
                    shutil.copy2(src, str(src) + ".mig_bak")
            except Exception:
                pass
    return report


# ============================================================ ЭКСПОРТ ОБУЧЕНИЯ

def build_training_export(dataset, base, verdicts=None, category_ids=None,
                          balance=None):
    """Подготовка обучающей разметки (без обучения модели!).

    Возвращает (records, report):
      records — [{"text", "verdict", "dataset", "annotations":
                  [{"start","end","text","categories":[...],"fragment_ids":[...]}]}]
      report  — {"texts", "by_verdict", "by_category", "annotations"}
    annotations одного диапазона объединяются: категории и fragment_ids
    собираются в списки (одно совпадение может относиться к нескольким
    категориям).
    """
    verdicts = [v for v in (verdicts or []) if v in VERDICTS] or None
    frags = []
    for cat, f in base.active_fragments():
        if category_ids and cat["id"] not in category_ids:
            continue
        frags.append((cat, f))
    by_cat = {}
    records = []
    per_verdict = {}
    for t in dataset.texts():
        vd = t["verdict"]
        if verdicts and vd not in verdicts:
            continue
        try:
            text = t["path"].read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            continue
        spans = []  # (start, end, text, [cat names], [frag ids])
        for cat, f in frags:
            needle = f.get("normalized") or normalize_fragment(f.get("text", ""))
            if not needle:
                continue
            kind = f.get("kind") or ("word" if " " not in needle else "phrase")
            for s, e in find_matches(text, needle, word_boundary=(kind == "word")):
                spans.append((s, e, text[s:e], cat.get("name", ""), f.get("id")))
                by_cat[cat.get("name", "?")] = by_cat.get(cat.get("name", "?"), 0) + 1
        # объединяем одинаковые диапазоны
        merged = {}
        for s, e, txt, cname, fid in spans:
            key = (s, e)
            if key not in merged:
                merged[key] = {"start": s, "end": e, "text": txt,
                               "categories": [], "fragment_ids": []}
            if cname not in merged[key]["categories"]:
                merged[key]["categories"].append(cname)
            merged[key]["fragment_ids"].append(fid)
        annotations = sorted(merged.values(), key=lambda a: a["start"])
        records.append({"text": text, "verdict": vd,
                        "dataset": dataset.meta.get("id", dataset.root_dir.name),
                        "file": t["path"].name,
                        "annotations": annotations})
        per_verdict[vd] = per_verdict.get(vd, 0) + 1
    # балансировка классов: урезаем до минимального класса
    if balance and per_verdict:
        cap = min(per_verdict.values())
        kept = {}
        out = []
        for r in records:
            n = kept.get(r["verdict"], 0)
            if n < cap:
                kept[r["verdict"]] = n + 1
                out.append(r)
        records = out
        per_verdict = kept
    report = {"texts": len(records), "by_verdict": per_verdict,
              "by_category": by_cat,
              "annotations": sum(len(r["annotations"]) for r in records)}
    return records, report


def export_training_jsonl(records, path):
    with open(path, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(records)


def export_training_csv(records, path):
    """Плоский CSV: одна строка на совпадение (аннотацию)."""
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["dataset", "file", "verdict", "start", "end",
                    "annotation_text", "categories", "fragment_ids"])
        for r in records:
            for a in r.get("annotations", []):
                w.writerow([r.get("dataset"), r.get("file"), r.get("verdict"),
                            a.get("start"), a.get("end"), a.get("text"),
                            ";".join(a.get("categories", [])),
                            ";".join(a.get("fragment_ids", []))])
    return sum(len(r.get("annotations", [])) for r in records)


# ---------------------------------------------------------------- автоанализ

def collect_matches(text, fragments):
    """Все вхождения фрагментов базы в тексте.

    fragments — список словарей (или пар (категория, фрагмент)) с полями
    id/text/normalized/category_id/category_name. Возвращает список
    совпадений {start, end, text, category_id, category_name, fragment_id,
    source='auto'} в координатах ИСХОДНОГО текста (текст не меняется).
    Один и тот же диапазон одной категории дважды не попадает в результат."""
    text = text or ""
    out = []
    seen = set()
    norm_cache = {}
    for item in (fragments or []):
        if isinstance(item, (tuple, list)) and len(item) == 2:
            cat, f = item
            frag = dict(f or {})
            frag.setdefault("category_id", (cat or {}).get("id", ""))
            frag.setdefault("category_name", (cat or {}).get("name", ""))
        else:
            frag = dict(item or {})
        needle = frag.get("normalized") or normalize_fragment(frag.get("text", ""))
        if not needle:
            continue
        fid = frag.get("id") or frag.get("fragment_id") or ""
        cid = frag.get("category_id") or ""
        cname = frag.get("category_name") or ""
        for (s, e) in find_matches(text, needle, norm_cache=norm_cache):
            key = (s, e, cid, fid)
            if key in seen:
                continue
            seen.add(key)
            out.append({"start": s, "end": e, "text": text[s:e],
                        "category_id": cid, "category_name": cname,
                        "fragment_id": fid, "source": "auto"})
    return out


def resolve_matches(matches):
    """Приоритет пересекающихся совпадений.

    - Внутри ОДНОЙ категории длинная фраза побеждает короткую: «серые
      бетонные стены» вытесняет «бетонные стены» и «бетон».
    - Разные категории не теряют информацию: совпадения разных категорий
      сохраняются оба (мультикатегорийность).
    - Совпадение, уже накрытое более длинным совпадением той же категории,
      отбрасывается."""
    ordered = sorted(matches or [],
                     key=lambda m: (-(m["end"] - m["start"]), m["start"]))
    kept = []
    for m in ordered:
        dominated = False
        for k in kept:
            if k.get("category_id") != m.get("category_id"):
                continue
            if k["start"] <= m["start"] and m["end"] <= k["end"]:
                dominated = True
                break
        if not dominated:
            kept.append(m)
    kept.sort(key=lambda m: (m["start"], m["end"]))
    return kept


def match_excluded(match, exclusions):
    """Совпадение вручную исключено для ЭТОГО текста?

    exclusions — список записей {start, end, category_id, fragment_id}.
    Исключение действует на ту же категорию и на пересекающийся диапазон;
    если в исключении указан fragment_id — только на этот фрагмент."""
    for ex in (exclusions or []):
        try:
            if ex.get("category_id") and ex["category_id"] != match.get("category_id"):
                continue
            if (ex.get("fragment_id") and match.get("fragment_id")
                    and ex["fragment_id"] != match["fragment_id"]):
                continue
            if ex["start"] < match["end"] and match["start"] < ex["end"]:
                return True
        except Exception:
            continue
    return False


def find_text_matches(text, fragments, exclusions=None):
    """Полный проход автоанализа: собрать совпадения, разрешить пересечения,
    выкинуть вручную исключённые (exclusions). Возвращает список совпадений."""
    matches = resolve_matches(collect_matches(text, fragments))
    if exclusions:
        matches = [m for m in matches if not match_excluded(m, exclusions)]
    return matches


def list_datasets(datasets_dir):
    """Список датасетов в каталоге датасетов."""
    out = []
    p = Path(datasets_dir)
    if not p.exists():
        return out
    for d in sorted(p.iterdir()):
        if d.is_dir() and (d / "dataset.json").exists():
            meta = _read_json(d / "dataset.json", {})
            meta["_dir"] = str(d)
            out.append(meta)
    return out


def list_marker_bases(bases_dir):
    out = []
    p = Path(bases_dir)
    if not p.exists():
        return out
    for d in sorted(p.iterdir()):
        if d.is_dir() and (d / "base.json").exists():
            meta = _read_json(d / "base.json", {})
            meta["_dir"] = str(d)
            out.append(meta)
    return out


# ============================================ РАЗДЕЛЕНИЕ ДАННЫХ И СИНХРОНИЗАЦИЯ
#
# Три независимых типа данных (ТЗ «Разделение датасетов, баз фрагментов и
# обучающих данных»):
#   A. Датасеты текстов      — data/datasets/<id>/      (произведения)
#   B. Базы фрагментов       — data/marker_bases/<id>/  (слова и фразы)
#   C. Обучающие экспорты    — data/training/<exports|prepared|reports>/
# Резервные копии             — data/backups/<дата-время>/
#
# Ни одна операция синхронизации не меняет данные до подтверждения:
# сначала scan_* (предпросмотр), потом apply_* (по подтверждению).

TRAINING_SUBDIRS = ("exports", "prepared", "reports")
BACKUP_KINDS = ("datasets", "marker_bases", "training")
DELETE_CONFIRM_WORD = "УДАЛИТЬ НАВСЕГДА"

# Статусы источника (текстовая подпись обязательна — цвет не единственный
# носитель смысла, ТЗ раздел 4).
SOURCE_STATUS = {
    "enabled": {"icon": "🟢", "label": "Включён", "text": "🟢 Включён",
                "tooltip": "Источник включён: файлы участвуют в статистике и "
                           "автоанализе."},
    "disabled": {"icon": "🔴", "label": "Отключён", "text": "🔴 Отключён",
                 "tooltip": "Источник отключён: файлы на диске остаются, но не "
                            "участвуют в статистике и автоанализе."},
    "changes": {"icon": "🟡", "label": "Есть изменения",
                "text": "🟡 Есть изменения",
                "tooltip": "В папке источника есть новые или изменённые файлы. "
                           "Нажмите «Синхронизировать»."},
    "unavailable": {"icon": "⚪", "label": "Папка недоступна",
                    "text": "⚪ Папка недоступна",
                    "tooltip": "Папка источника недоступна (диск отключён или "
                               "путь изменился). Индекс сохранён, файлы не "
                               "удаляются."},
}
SOURCE_STATUS_TIPS = {
    "enabled": "Источник включён: файлы участвуют в статистике и автоанализе.",
    "disabled": "Источник отключён: файлы на диске остаются, но не участвуют "
                "в статистике и автоанализе. Можно включить обратно.",
    "changes": "В папке источника есть новые или изменённые файлы. "
               "Нажмите «Синхронизировать».",
    "unavailable": "Папка источника недоступна (диск отключён или путь "
                   "изменился). Индекс сохранён, файлы не удаляются.",
}


def source_status(src, has_changes=False):
    """Индикатор источника: код, иконка, текстовая подпись, tooltip.
    Цвет — не единственный носитель смысла (ТЗ раздел 4)."""
    if not src.get("enabled", True):
        st = dict(SOURCE_STATUS["disabled"])
        st["code"] = "disabled"
        st["tooltip"] = SOURCE_STATUS_TIPS["disabled"]
        return st
    path = Path(str(src.get("path") or ""))
    if src.get("kind") not in FILE_SOURCE_KINDS and not path.exists():
        st = dict(SOURCE_STATUS["unavailable"])
        st["code"] = "unavailable"
        st["tooltip"] = SOURCE_STATUS_TIPS["unavailable"]
        return st
    if src.get("kind") in FILE_SOURCE_KINDS and not path.exists():
        st = dict(SOURCE_STATUS["unavailable"])
        st["code"] = "unavailable"
        st["tooltip"] = SOURCE_STATUS_TIPS["unavailable"]
        return st
    code = "changes" if has_changes else "enabled"
    st = dict(SOURCE_STATUS[code])
    st["code"] = code
    st["tooltip"] = SOURCE_STATUS_TIPS[code]
    return st


# ---------------------------------------------------------------- обучение

def ensure_training_dirs(training_dir):
    """Создать структуру data/training/{exports,prepared,reports}."""
    root = Path(training_dir)
    for sub in TRAINING_SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def training_exports(training_dir):
    """Список обучающих экспортов (JSONL/CSV) из training/exports."""
    root = Path(training_dir) / "exports"
    out = []
    if not root.is_dir():
        return out
    for p in sorted(root.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".jsonl", ".csv", ".json"):
            continue
        # служебные файлы (.training_index.json и т.п.) не являются экспортами
        if p.name.startswith("."):
            continue
        try:
            st = p.stat()
        except Exception:
            continue
        out.append({"name": p.name, "path": str(p), "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns, "ext": p.suffix.lower()})
    return out


def scan_training(training_dir):
    """Предпросмотр обучающей папки: новые/изменённые/удалённые файлы."""
    root = Path(training_dir)
    idx_file = root / "exports" / ".training_index.json"
    old = _read_json(idx_file, {}).get("files", {}) if idx_file.exists() else {}
    cur = {}
    for rec in training_exports(training_dir):
        cur[rec["path"]] = rec
    new, modified, unchanged, missing = [], [], 0, []
    for path, rec in cur.items():
        prev = old.get(path)
        if not prev:
            new.append(rec)
        elif prev.get("size") != rec["size"] or prev.get("mtime_ns") != rec["mtime_ns"]:
            modified.append(rec)
        else:
            unchanged += 1
    for path, prev in old.items():
        if path not in cur:
            missing.append({"path": path, "name": prev.get("name", "")})
    return {"available": root.exists(), "new": new, "modified": modified,
            "unchanged": unchanged, "missing": missing, "total": len(cur),
            "has_changes": bool(new or modified or missing),
            "index_file": str(idx_file)}


def apply_training_scan(report):
    """Записать индекс обучающих файлов (служебный файл, данные не меняются)."""
    idx_file = Path(report.get("index_file") or "")
    if not str(idx_file):
        return False
    files = {}
    for key in ("new", "modified"):
        for rec in report.get(key, []):
            files[rec["path"]] = rec
    for path in list(files):
        pass
    # неизменённые записи переносим из старого индекса
    old = _read_json(idx_file, {}).get("files", {}) if idx_file.exists() else {}
    for path, rec in old.items():
        if path not in files and Path(path).exists():
            files[path] = rec
    idx_file.parent.mkdir(parents=True, exist_ok=True)
    idx_file.write_text(json.dumps({"updated_at": now_iso(), "files": files},
                                   ensure_ascii=False, indent=1),
                        encoding="utf-8")
    return True


# ------------------------------------------------------------ метаданные

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path, data):
    """Атомарная запись JSON (временный файл + замена)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    try:
        tmp.replace(p)
    except Exception:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                     encoding="utf-8")
        try:
            tmp.unlink()
        except Exception:
            pass


# ============================================================================
# Задача 16: импорт фрагментов (TXT/CSV/JSONL, кодировки) и рифмовочные группы
# ============================================================================

IMPORT_TYPE_FRAGMENTS = "fragments"
IMPORT_TYPE_RHYME = "rhyme_group"
IMPORT_TYPE_RELATED = "related_group"
IMPORT_TYPE_LABELS = {
    IMPORT_TYPE_FRAGMENTS: "Обычные фрагменты",
    IMPORT_TYPE_RHYME: "Рифмовочная группа",
    IMPORT_TYPE_RELATED: "Группа связанных слов",
}

RHYME_MODE_STRICT = "strict"
RHYME_MODE_NORMAL = "normal"
RHYME_MODE_EXTENDED = "extended"
RHYME_MODE_LABELS = {
    RHYME_MODE_STRICT: "Строгий",
    RHYME_MODE_NORMAL: "Обычный",
    RHYME_MODE_EXTENDED: "Расширенный",
}

# Параметры контекстного анализа по умолчанию (раздел 6 ТЗ 16)
RHYME_DEFAULT_PARAMS = {
    "max_line_distance": 2,
    "same_stanza_only": True,
    "line_end_only": True,
    "min_confidence": 0.7,
    "require_distinct_lines": True,
    "allow_same_line": False,
}

# Режимы анализа (раздел 10 ТЗ 16). Строгий — по умолчанию.
RHYME_MODE_PARAMS = {
    RHYME_MODE_STRICT: {
        "max_line_distance": 1,
        "same_stanza_only": True,
        "line_end_only": True,
        "min_confidence": 0.85,
        "require_distinct_lines": True,
        "allow_same_line": False,
    },
    RHYME_MODE_NORMAL: dict(RHYME_DEFAULT_PARAMS),
    RHYME_MODE_EXTENDED: {
        "max_line_distance": 6,
        "same_stanza_only": False,
        "line_end_only": False,
        "min_confidence": 0.5,
        "require_distinct_lines": False,
        "allow_same_line": True,
    },
}

FRAGMENT_VALUE_FIELDS = ("text", "fragment", "phrase", "value")
CSV_TEXT_COLUMNS = ("text", "fragment", "phrase", "value",
                    "фрагмент", "текст")
CSV_KNOWN_COLUMNS = ("category", "category_id", "kind", "note",
                     "group_id", "group_type", "relation")
JSONL_KNOWN_FIELDS = set(FRAGMENT_VALUE_FIELDS) | set(CSV_KNOWN_COLUMNS)


def detect_and_read_text(path, encoding=None):
    """Чтение текста с определением кодировки (BOM -> utf-8 -> utf-16 ->
    cp1251 -> latin-1). Никогда не падает: {"ok", "text", "encoding",
    "error", "bytes"}. Исходный файл не изменяется."""
    p = Path(path)
    try:
        raw = p.read_bytes()
    except Exception as exc:
        return {"ok": False, "text": "", "encoding": "", "error": str(exc),
                "bytes": 0}
    if encoding:
        try:
            return {"ok": True, "text": raw.decode(encoding),
                    "encoding": encoding, "error": "", "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "text": "", "encoding": encoding,
                    "error": "Кодировка %s не подходит: %s" % (encoding, exc),
                    "bytes": len(raw)}
    text, enc = None, None
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            text, enc = raw.decode("utf-8-sig"), "utf-8-sig"
        except Exception:
            text, enc = None, None
    elif raw.startswith(b"\xff\xfe"):
        try:
            text, enc = raw.decode("utf-16"), "utf-16-le"
        except Exception:
            text, enc = None, None
    elif raw.startswith(b"\xfe\xff"):
        try:
            text, enc = raw.decode("utf-16"), "utf-16-be"
        except Exception:
            text, enc = None, None
    if text is None and len(raw) >= 4 and raw.count(b"\x00") > len(raw) // 4:
        for e in ("utf-16-le", "utf-16-be"):
            try:
                t = raw.decode(e)
                if "\x00" not in t:
                    text, enc = t, e
                    break
            except Exception:
                continue
    if text is None:
        for e in ("utf-8", "cp1251", "latin-1"):
            try:
                text, enc = raw.decode(e), e
                break
            except Exception:
                continue
    if text is None:
        return {"ok": False, "text": "", "encoding": "",
                "error": "Не удалось определить кодировку файла",
                "bytes": len(raw)}
    return {"ok": True, "text": text, "encoding": enc, "error": "",
            "bytes": len(raw)}


def read_text_any(path):
    """Чтение текста: BOM/utf-8/utf-16/cp1251/latin-1 (см. detect_and_read_text)."""
    r = detect_and_read_text(path)
    return r.get("text") if r.get("ok") else ""


def _split_values_quoted(line, seps=",;\t"):
    """Разбить строку на значения по разделителям ВНЕ кавычек.
    Поддерживаются "..." и «...». Внутренние пробелы сохраняются."""
    out, buf = [], []
    quote = None
    for ch in line:
        if quote:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            continue
        if ch in ('"', "'", "«", "»"):
            if ch == "»":
                quote = None
            else:
                quote = ch
            continue
        if ch in seps:
            out.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    out.append("".join(buf))
    return out


def split_fragment_values(blob):
    """Разбор смешанного формата фрагментов (раздел 2 ТЗ 16):
    одна строка = значение, значения через запятую/точку с запятой/таб,
    кавычки защищают запятую внутри фразы, пробелы внутри фразы
    сохраняются. Возвращает список значений (пустые отброшены)."""
    values = []
    for line in str(blob or "").splitlines():
        if not line.strip():
            continue
        for part in _split_values_quoted(line):
            v = part.strip()
            if v:
                values.append(v)
    return values


def parse_fragment_source(path, column=None, encoding=None):
    """Разбор файла фрагментов TXT/CSV/JSONL/JSON без изменения базы.
    Возвращает {"ok","format","encoding","lines_read","values","records",
    "duplicates_inside","empty","warnings","error","file","categories"}.
    records — [{"text","category","category_id","kind","note","group_id",
    "group_type","relation"}]."""
    p = Path(path)
    out = {"ok": False, "file": str(p), "format": "txt", "encoding": "",
           "lines_read": 0, "values": [], "records": [],
           "duplicates_inside": [], "empty": 0, "warnings": [],
           "error": "", "categories": []}
    if not p.exists() or not p.is_file():
        out["error"] = "Файл не найден"
        return out
    rd = detect_and_read_text(p, encoding=encoding)
    if not rd.get("ok"):
        out["error"] = rd.get("error") or "Ошибка чтения файла"
        out["encoding"] = rd.get("encoding") or ""
        return out
    out["encoding"] = rd.get("encoding") or ""
    text = rd.get("text") or ""
    out["lines_read"] = len(text.splitlines())
    ext = p.suffix.lower()
    fmt = "txt"
    if ext in (".jsonl", ".ndjson"):
        fmt = "jsonl"
    elif ext == ".json":
        fmt = "json"
    elif ext in (".csv", ".tsv"):
        fmt = "csv"
    out["format"] = fmt
    warnings = []
    try:
        if fmt == "jsonl":
            unknown_seen = set()
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    out["empty"] += 1
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    warnings.append("Строка JSONL не разобрана: %s"
                                    % line[:40])
                    continue
                if isinstance(rec, str):
                    rec = {"text": rec}
                if not isinstance(rec, dict):
                    continue
                for k in rec.keys():
                    if k not in JSONL_KNOWN_FIELDS and k not in unknown_seen:
                        unknown_seen.add(k)
                        warnings.append("Неизвестное поле JSONL проигнорировано: "
                                        "%s" % k)
                val = ""
                for k in FRAGMENT_VALUE_FIELDS:
                    if str(rec.get(k) or "").strip():
                        val = str(rec.get(k)).strip()
                        break
                if not val:
                    out["empty"] += 1
                    continue
                out["records"].append({
                    "text": val,
                    "category": str(rec.get("category") or "").strip(),
                    "category_id": str(rec.get("category_id") or "").strip(),
                    "kind": rec.get("kind"),
                    "note": str(rec.get("note") or ""),
                    "group_id": rec.get("group_id"),
                    "group_type": rec.get("group_type"),
                    "relation": rec.get("relation"),
                })
        elif fmt == "json":
            data = json.loads(text) if text.strip() else []
            if isinstance(data, dict):
                data = (data.get("fragments") or data.get("phrases")
                        or data.get("records") or [])
            for item in data or []:
                if isinstance(item, str):
                    if item.strip():
                        out["records"].append({"text": item.strip(),
                                               "category": "",
                                               "category_id": "",
                                               "kind": None, "note": "",
                                               "group_id": None,
                                               "group_type": None,
                                               "relation": None})
                    else:
                        out["empty"] += 1
                elif isinstance(item, dict):
                    val = ""
                    for k in FRAGMENT_VALUE_FIELDS:
                        if str(item.get(k) or "").strip():
                            val = str(item.get(k)).strip()
                            break
                    if not val:
                        out["empty"] += 1
                        continue
                    out["records"].append({
                        "text": val,
                        "category": str(item.get("category") or "").strip(),
                        "category_id": str(item.get("category_id") or "").strip(),
                        "kind": item.get("kind"),
                        "note": str(item.get("note") or ""),
                        "group_id": item.get("group_id"),
                        "group_type": item.get("group_type"),
                        "relation": item.get("relation"),
                    })
        elif fmt == "csv":
            delim = "\t" if ext == ".tsv" else ","
            rows = list(csv.reader(text.splitlines(), delimiter=delim))
            header = None
            col_idx = None
            if rows:
                first = [str(c or "").strip().lower() for c in rows[0]]
                if any(c in CSV_TEXT_COLUMNS for c in first):
                    header = first
                    rows = rows[1:]
            if header is not None:
                if column is not None:
                    if isinstance(column, int):
                        col_idx = column
                    else:
                        cl = str(column).strip().lower()
                        col_idx = header.index(cl) if cl in header else None
                        if col_idx is None:
                            try:
                                col_idx = int(cl)
                            except Exception:
                                col_idx = None
                if col_idx is None:
                    for name in CSV_TEXT_COLUMNS:
                        if name in header:
                            col_idx = header.index(name)
                            break
                if col_idx is None:
                    col_idx = 0
                    warnings.append("Колонка с текстом не определена — "
                                    "используется первая колонка")
            else:
                col_idx = int(column) if isinstance(column, int) else 0
            for row in rows:
                if not row or not any(str(c or "").strip() for c in row):
                    out["empty"] += 1
                    continue
                if col_idx >= len(row):
                    out["empty"] += 1
                    continue
                val = str(row[col_idx] or "").strip()
                if not val:
                    out["empty"] += 1
                    continue
                rec = {"text": val, "category": "", "category_id": "",
                       "kind": None, "note": "", "group_id": None,
                       "group_type": None, "relation": None}
                if header is not None:
                    for name in CSV_KNOWN_COLUMNS:
                        if name in header:
                            idx = header.index(name)
                            if idx < len(row) and str(row[idx] or "").strip():
                                rec[name] = str(row[idx]).strip()
                out["records"].append(rec)
        else:
            for line in text.splitlines():
                if not line.strip():
                    out["empty"] += 1
                    continue
                for part in _split_values_quoted(line):
                    v = part.strip()
                    if not v:
                        out["empty"] += 1
                        continue
                    out["records"].append({"text": v, "category": "",
                                           "category_id": "", "kind": None,
                                           "note": "", "group_id": None,
                                           "group_type": None,
                                           "relation": None})
    except Exception as exc:
        out["error"] = "Ошибка разбора файла: %s" % exc
        out["warnings"] = warnings
        return out
    values, dupes = [], []
    seen = {}
    cats = []
    for rec in out["records"]:
        v = rec["text"]
        norm = normalize_fragment(v)
        if not norm:
            out["empty"] += 1
            continue
        if norm in seen:
            dupes.append(v)
            continue
        seen[norm] = v
        values.append(v)
        cname = rec.get("category") or ""
        if cname and cname not in cats:
            cats.append(cname)
    out["values"] = values
    out["duplicates_inside"] = dupes
    out["categories"] = cats
    out["warnings"] = warnings
    out["ok"] = True
    return out


def import_fragment_file(base, cat_id, path, import_type=IMPORT_TYPE_FRAGMENTS,
                         column=None, encoding=None, apply=True,
                         use_file_categories=False, group_name=None,
                         group_params=None, source=None, group_id=None,
                         note=""):
    """Импорт файла в базу (раздел 2, 5, 19 ТЗ 16).

    import_type: "fragments" — обычные фрагменты; "rhyme_group" — рифмовочная
    группа; "related_group" — группа связанных слов (хранится так же, тип
    группы другой). apply=False — только предпросмотр, база не меняется.
    Исходный файл НИКОГДА не изменяется.

    Возвращает отчёт импорта (раздел 3 ТЗ 16)."""
    p = Path(path)
    src = source or ("file:%s" % p.name)
    if import_type in (IMPORT_TYPE_RHYME, IMPORT_TYPE_RELATED):
        return _import_rhyme_group_file(
            base, p, cat_id=cat_id, import_type=import_type,
            group_name=group_name, group_params=group_params,
            apply=apply, source=src, group_id=group_id, encoding=encoding)
    parsed = parse_fragment_source(p, column=column, encoding=encoding)
    report = {
        "ok": bool(parsed.get("ok")), "file": p.name, "path": str(p),
        "format": parsed.get("format"), "encoding": parsed.get("encoding"),
        "import_type": import_type, "lines_read": parsed.get("lines_read", 0),
        "fragments": len(parsed.get("values") or []),
        "added": 0, "existing": 0, "duplicates": len(parsed.get("duplicates_inside") or []),
        "empty": parsed.get("empty", 0), "errors": 0 if parsed.get("ok") else 1,
        "warnings": list(parsed.get("warnings") or []),
        "error": parsed.get("error") or "",
        "new": [], "existing_list": [],
        "duplicates_list": list(parsed.get("duplicates_inside") or []),
        "category_mismatch": [], "group": None,
    }
    if not parsed.get("ok"):
        return report
    cat = base.get_category(cat_id) if cat_id else None
    cat_name = (cat or {}).get("name") or ""
    existing_norms = {}
    if cat is not None:
        existing_norms = {f.get("normalized"): f for f in base.fragments(cat["id"])}
    for rec in parsed.get("records") or []:
        cname = rec.get("category") or ""
        if cname and cat_name and cname != cat_name and not use_file_categories:
            report["category_mismatch"].append({"text": rec["text"],
                                                "category": cname})
    new_recs, existing_list = [], []
    seen_new = set()
    for rec in parsed.get("records") or []:
        norm = normalize_fragment(rec["text"])
        if norm in existing_norms:
            existing_list.append(rec["text"])
            continue
        if norm in seen_new:
            continue  # дубликат внутри файла — только в отчёте
        seen_new.add(norm)
        new_recs.append(rec)
    report["new"] = [r["text"] for r in new_recs]
    report["existing_list"] = existing_list
    report["existing"] = len(existing_list)
    if report["category_mismatch"]:
        report["warnings"].append(
            "Категория в файле не совпадает с текущей категорией «%s»"
            % cat_name)
    if not apply:
        return report
    added = 0
    target_map = {}
    if use_file_categories:
        for rec in new_recs:
            cname = (rec.get("category") or "").strip()
            if not cname or not cat_name or cname == cat_name:
                target_map[rec["text"]] = cat_id
                continue
            if cname not in target_map:
                target_map[cname] = None
        for cname in [k for k, v in target_map.items() if v is None]:
            found = None
            for c in base.categories(include_archived=True):
                if (c.get("name") or "").strip() == cname:
                    found = c.get("id")
                    break
            if found is None:
                nc = base.add_category(cname)
                found = (nc or {}).get("id")
            target_map[cname] = found
    for rec in new_recs:
        target = cat_id
        if use_file_categories:
            cname = (rec.get("category") or "").strip()
            if cname and cname in target_map and target_map[cname]:
                target = target_map[cname]
        if not target:
            continue
        res = base.add_fragment(target, rec["text"], kind=rec.get("kind"),
                                source=src, note=rec.get("note") or note,
                                source_file=p.name)
        if res:
            added += 1
    report["added"] = added
    return report


def _import_rhyme_group_file(base, p, cat_id=None,
                             import_type=IMPORT_TYPE_RHYME,
                             group_name=None, group_params=None, apply=True,
                             source="manual", group_id=None, encoding=None):
    """Импорт рифмовочной группы из файла (раздел 5, 19 ТЗ 16)."""
    report = {"ok": False, "file": p.name, "path": str(p), "format": "rhyme",
              "encoding": "", "import_type": import_type, "lines_read": 0,
              "fragments": 0, "added": 0, "existing": 0, "duplicates": 0,
              "empty": 0, "errors": 0, "warnings": [], "error": "",
              "new": [], "existing_list": [], "duplicates_list": [],
              "category_mismatch": [], "group": None}
    rd = detect_and_read_text(p, encoding=encoding)
    if not rd.get("ok"):
        report["errors"] = 1
        report["error"] = rd.get("error") or "Ошибка чтения файла"
        return report
    report["encoding"] = rd.get("encoding") or ""
    parsed = parse_rhyme_group_text(rd.get("text") or "")
    report["lines_read"] = parsed.get("lines_read", 0)
    report["fragments"] = len(parsed.get("members") or [])
    report["duplicates"] = len(parsed.get("duplicates") or [])
    report["duplicates_list"] = list(parsed.get("duplicates") or [])
    report["empty"] = parsed.get("empty", 0)
    report["warnings"] = list(parsed.get("warnings") or [])
    report["ok"] = True
    if not parsed.get("members"):
        report["warnings"].append("В файле не найдено участников группы")
        return report
    name = group_name or parsed.get("name") or p.stem
    prm = dict(RHYME_DEFAULT_PARAMS)
    prm.update(parsed.get("params") or {})
    prm.update(group_params or {})
    gtype = parsed.get("group_type") or (
        "rhyme_family" if import_type == IMPORT_TYPE_RHYME else "related_group")
    cid = cat_id or None
    if parsed.get("category"):
        for c in base.categories(include_archived=True):
            if (c.get("name") or "").strip() == parsed["category"].strip():
                cid = c.get("id")
                break
    preview = {"group_id": group_id, "name": name, "group_type": gtype,
               "category_id": cid, "members": list(parsed["members"]),
               "params": prm, "source": source}
    report["group"] = preview
    if apply:
        existing = None
        if group_id:
            existing = base.get_rhyme_group(group_id)
        if existing is None:
            existing = None
            for g in base.rhyme_groups(include_archived=True):
                if (g.get("name") or "") == name:
                    existing = g
                    break
        if existing is None:
            rec = base.create_rhyme_group(
                name, parsed["members"], category_id=cid,
                group_type=gtype, params=prm, source=source,
                group_id=group_id)
            report["group"] = rec
            report["added"] = len(rec.get("members") or [])
        else:
            added = 0
            for m in parsed["members"]:
                r = base.add_rhyme_member(existing["group_id"], m)
                if r.get("status") == "added":
                    added += 1
            report["group"] = base.get_rhyme_group(existing["group_id"])
            report["added"] = added
    return report


def sync_rhyme_group(base, group_id, path, apply=False, encoding=None):
    """Повторная синхронизация группы с файлом (раздел 19 ТЗ 16):
    preview добавленных/удалённых участников, связи не удаляются
    автоматически, изменения — только после подтверждения (apply=True)."""
    g = base.get_rhyme_group(group_id)
    out = {"ok": False, "group_id": group_id, "added": [], "removed": [],
           "unchanged": 0, "applied": False, "error": "", "backup": ""}
    if g is None:
        out["error"] = "Группа не найдена"
        return out
    rd = detect_and_read_text(path, encoding=encoding)
    if not rd.get("ok"):
        out["error"] = rd.get("error") or "Ошибка чтения файла"
        return out
    parsed = parse_rhyme_group_text(rd.get("text") or "")
    old = {normalize_fragment(m.get("text")): m for m in g.get("members") or []}
    new = {normalize_fragment(m): m for m in parsed.get("members") or []}
    out["added"] = [new[k] for k in new if k not in old]
    out["removed"] = [old[k].get("text") for k in old if k not in new]
    out["unchanged"] = len([k for k in new if k in old])
    out["ok"] = True
    if apply:
        # резервная копия файла групп перед изменением
        backup = ""
        try:
            bdir = Path(base.root_dir).parent / ".." / "backups"
            bdir = (bdir / "rhyme_groups").resolve()
            bdir.mkdir(parents=True, exist_ok=True)
            if base.groups_file.exists():
                ts = now_iso().replace(":", "").replace("-", "")
                dst = bdir / ("rhyme_groups_%s.json" % ts)
                dst.write_bytes(base.groups_file.read_bytes())
                backup = str(dst)
        except Exception:
            backup = ""
        for text in out["added"]:
            base.add_rhyme_member(group_id, text)
        # удалённые из файла участники НЕ удаляются автоматически: только
        # показываются в preview (раздел 19 ТЗ 16)
        out["applied"] = True
        out["backup"] = backup
    return out


# --- рифмовочные группы: нормализация и разбор формата ---------------------

def _rhyme_group_normalize(g):
    """Привести запись группы к каноничному виду: params + зеркальные
    ключи на верхнем уровне (формат раздела 6 ТЗ 16)."""
    g = dict(g or {})
    prm = dict(RHYME_DEFAULT_PARAMS)
    for k in RHYME_DEFAULT_PARAMS:
        if k in g and g[k] is not None:
            prm[k] = g[k]
    if isinstance(g.get("params"), dict):
        prm.update({k: v for k, v in g["params"].items() if v is not None})
    g["params"] = prm
    for k, v in prm.items():
        g[k] = v
    members, seen = [], set()
    for m in g.get("members") or []:
        if isinstance(m, str):
            m = {"text": m}
        if not isinstance(m, dict):
            continue
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        norm = normalize_fragment(text)
        if norm in seen:
            continue
        seen.add(norm)
        members.append({"fragment_id": m.get("fragment_id"), "text": text,
                        "normalized": norm})
    g["members"] = members
    g.setdefault("group_id", "")
    g.setdefault("name", "Рифмовочная группа")
    g.setdefault("group_type", "rhyme_family")
    g.setdefault("category_id", None)
    g.setdefault("active", True)
    g.setdefault("archived", False)
    g.setdefault("source", "manual")
    g.setdefault("created_at", "")
    g.setdefault("updated_at", "")
    return g


def parse_rhyme_group_text(blob):
    """Разбор текста рифмовочной группы (раздел 5, 19 ТЗ 16).

    Поддерживаются:
      нет — ответ — свет ...   (длинное тире, среднее тире, " - ")
      нет, ответ, свет ...     (запятая/точка с запятой/таб)
      построчно;
      заголовки "# group: Имя", "# type: rhyme_family",
      "# category: ...", "# max_line_distance: 2" и т.п.

    Возвращает {"name","group_type","category","params","members",
    "duplicates","empty","warnings","lines_read"}."""
    text = str(blob or "")
    name, gtype, category = "", "", ""
    params, warnings = {}, []
    body_lines = []
    lines = text.splitlines()
    for line in lines:
        s = line.strip()
        if s.startswith("#"):
            hdr = s.lstrip("#").strip()
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                k = k.strip().lower()
                v = v.strip()
                if k in ("group", "name", "группа", "название"):
                    name = v
                elif k in ("type", "group_type", "тип"):
                    gtype = v
                elif k in ("category", "категория"):
                    category = v
                elif k in RHYME_DEFAULT_PARAMS:
                    params[k] = _coerce_param(k, v)
                else:
                    warnings.append("Неизвестный заголовок: %s" % hdr)
            continue
        body_lines.append(line)
    body = "\n".join(body_lines)
    parts = re.split(r"\s+[—–]\s+|[—–,;\t\n]", body)
    members, duplicates, empty = [], [], 0
    seen = set()
    for part in parts:
        v = part.strip().strip('"').strip("'").strip()
        if not v:
            continue
        norm = normalize_fragment(v)
        if not norm:
            empty += 1
            continue
        if norm in seen:
            duplicates.append(v)
            continue
        seen.add(norm)
        members.append(v)
    return {"name": name, "group_type": gtype, "category": category,
            "params": params, "members": members, "duplicates": duplicates,
            "empty": empty, "warnings": warnings,
            "lines_read": len(lines)}


def _coerce_param(key, value):
    """Привести значение параметра группы к bool/int/float."""
    if isinstance(value, (bool, int, float)):
        return value
    s = str(value).strip().lower()
    if s in ("да", "yes", "true", "1", "on", "вкл"):
        return True
    if s in ("нет", "no", "false", "0", "off", "выкл"):
        return False
    try:
        return int(s)
    except Exception:
        pass
    try:
        return float(s)
    except Exception:
        return value


# --- структура текста и контекстный анализ рифм (раздел 7-11 ТЗ 16) --------

def split_text_structure(text):
    """Разбить текст на строки, строфы и слова с позициями (раздел 8 ТЗ 16).
    Слова = \\S+ (как App.words/spans). Пустая строка разделяет строфы.
    Исходный текст не изменяется."""
    text = str(text or "")
    lines = []
    words = []
    pos = 0
    stanza = 0
    prev_blank = False
    line_index = 0
    for raw in text.splitlines():
        start = pos
        end = pos + len(raw)
        pos = end + 1  # перевод строки
        if not raw.strip():
            prev_blank = True
            continue
        if prev_blank and lines:
            stanza += 1
        prev_blank = False
        tokens = list(re.finditer(r"\S+", raw))
        line_words = []
        for k, m in enumerate(tokens):
            ws, we = start + m.start(), start + m.end()
            w = {"text": m.group(0),
                 "normalized": normalize_fragment(m.group(0)),
                 "line_index": line_index,
                 "stanza_index": stanza,
                 "word_index_in_line": k,
                 "char_start": ws, "char_end": we,
                 "is_line_end": k == len(tokens) - 1,
                 "word_index": len(words)}
            words.append(w)
            line_words.append(w)
        lines.append({"index": line_index, "start": start, "end": end,
                      "text": raw, "stanza_index": stanza,
                      "words": line_words})
        line_index += 1
    return {"lines": lines, "words": words, "text": text}


def rhyme_params_for(group, mode=RHYME_MODE_STRICT):
    """Итоговые параметры контекстного анализа для группы и режима.
    Режим задаёт жёсткие рамки, параметры группы могут их только ужесточить
    (кроме расширенного режима — там параметры группы берутся как есть)."""
    mode = mode if mode in RHYME_MODE_PARAMS else RHYME_MODE_STRICT
    prm = dict(RHYME_MODE_PARAMS[mode])
    gp = dict(RHYME_DEFAULT_PARAMS)
    if isinstance(group, dict):
        if isinstance(group.get("params"), dict):
            gp.update({k: v for k, v in group["params"].items()
                       if v is not None})
        for k in RHYME_DEFAULT_PARAMS:
            if group.get(k) is not None:
                gp[k] = group[k]
    if mode == RHYME_MODE_STRICT:
        prm["line_end_only"] = True
        prm["same_stanza_only"] = True
        prm["allow_same_line"] = False
        prm["require_distinct_lines"] = True
        prm["max_line_distance"] = min(
            int(gp.get("max_line_distance") or 1), 1)
        prm["min_confidence"] = max(
            float(gp.get("min_confidence") or 0.0), 0.85)
    elif mode == RHYME_MODE_NORMAL:
        for k in RHYME_DEFAULT_PARAMS:
            prm[k] = gp.get(k, prm[k])
        prm["max_line_distance"] = int(prm.get("max_line_distance") or 2)
        prm["min_confidence"] = float(prm.get("min_confidence") or 0.7)
    else:  # extended: дальше, внутри строки, ниже уверенность
        prm["line_end_only"] = False
        prm["same_stanza_only"] = False
        prm["max_line_distance"] = max(
            int(gp.get("max_line_distance") or 0), 12)
        prm["min_confidence"] = min(
            float(gp.get("min_confidence") or 1.0), 0.55)
        prm["allow_same_line"] = True
        prm["require_distinct_lines"] = False
    return prm


def _rhyme_confidence(distance, line_end, same_stanza, same_line):
    """Уверенность связи из контекста (только вычислимые признаки)."""
    conf = 1.0
    if not line_end:
        conf -= 0.15
    if distance > 1:
        conf -= 0.05 * (distance - 1)
    if not same_stanza:
        conf -= 0.25
    if same_line:
        conf -= 0.35
    return round(max(0.05, min(1.0, conf)), 2)


def _rhyme_relation_key(rel):
    """Ключ ручного исключения: группа + слова + строки."""
    left = rel.get("left") or {}
    right = rel.get("right") or {}
    return (rel.get("group_id"),
            normalize_fragment(left.get("text")),
            normalize_fragment(right.get("text")),
            int(left.get("line_index", -1)), int(right.get("line_index", -1)))


def analyze_rhyme_relations(text, groups, mode=RHYME_MODE_STRICT,
                            exclusions=None, structure=None):
    """Контекстный анализ рифмовочных групп (раздел 7-11 ТЗ 16).

    ГЛАВНОЕ ПРАВИЛО: слово из группы НЕ связывается с другими словами той же
    группы только потому, что они есть в тексте. Пара создаётся лишь после
    контекстной проверки: конец строки, одна строфа, расстояние между
    строками, разные строки, минимальная уверенность.

    Возвращает {"relations": [...], "unpaired": [...], "mode", "params",
    "structure"}."""
    text = str(text or "")
    st = structure or split_text_structure(text)
    words = st["words"]
    excl_keys = set()
    for ex in exclusions or []:
        if not isinstance(ex, dict):
            continue
        excl_keys.add((ex.get("group_id"),
                       normalize_fragment(ex.get("left_text")),
                       normalize_fragment(ex.get("right_text")),
                       int(ex.get("left_line", -1)),
                       int(ex.get("right_line", -1))))
    relations, unpaired = [], []
    seq = 0
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        if g.get("archived") or not g.get("active", True):
            continue
        gid = g.get("group_id") or ""
        gname = g.get("name") or ""
        members = {normalize_fragment(m.get("text")) for m in
                   (g.get("members") or []) if isinstance(m, dict)}
        members.discard("")
        members.discard(None)
        if not members:
            continue
        prm = rhyme_params_for(g, mode)
        # 1) только реальные вхождения участников группы (один проход)
        occ = [w for w in words if w["normalized"] in members]
        if not occ:
            continue
        # 2) кандидаты по позиции в строке
        if prm.get("line_end_only"):
            cands = [w for w in occ if w["is_line_end"]]
        else:
            cands = list(occ)
        paired = set()
        for i, left in enumerate(cands):
            if i in paired:
                continue
            best = None
            for j in range(i + 1, len(cands)):
                if j in paired:
                    continue
                right = cands[j]
                if right["char_start"] <= left["char_start"]:
                    continue
                dist = abs(right["line_index"] - left["line_index"])
                same_line = dist == 0
                if same_line and not prm.get("allow_same_line"):
                    continue
                if same_line and prm.get("require_distinct_lines", True) \
                        and not prm.get("allow_same_line"):
                    continue
                if dist > int(prm.get("max_line_distance") or 0):
                    # слова дальше по тексту: дальше только больше
                    break
                same_stanza = right["stanza_index"] == left["stanza_index"]
                if prm.get("same_stanza_only") and not same_stanza:
                    continue
                if (left["normalized"] == right["normalized"]
                        and not prm.get("allow_same_line")):
                    # одинаковые словоформы в соседних строках — это не
                    # рифмовочная пара (повтор строки), связь не создаём
                    continue
                conf = _rhyme_confidence(dist, left["is_line_end"]
                                         and right["is_line_end"],
                                         same_stanza, same_line)
                if conf < float(prm.get("min_confidence") or 0.0):
                    continue
                best = (j, right, dist, same_stanza, same_line, conf)
                break
            if best is None:
                continue
            j, right, dist, same_stanza, same_line, conf = best
            rel = {
                "relation_id": "rel-%s-%d-%d" % (gid, left["char_start"],
                                                 right["char_start"]),
                "relation_type": "rhyme_pair",
                "group_id": gid, "group_name": gname,
                "category_id": g.get("category_id"),
                "left": {"fragment_id": g.get("fragment_id"),
                         "text": left["text"],
                         "line_index": left["line_index"],
                         "start": left["char_start"],
                         "end": left["char_end"],
                         "word_index": left["word_index"]},
                "right": {"fragment_id": None,
                          "text": right["text"],
                          "line_index": right["line_index"],
                          "start": right["char_start"],
                          "end": right["char_end"],
                          "word_index": right["word_index"]},
                "same_stanza": bool(same_stanza),
                "line_distance": int(dist),
                "confidence": conf,
                "source": "auto", "active": True,
                "reason": "line_end" if prm.get("line_end_only")
                else "context",
                "params": dict(prm),
            }
            if _rhyme_relation_key(rel) in excl_keys:
                continue
            seq += 1
            rel["relation_id"] = "rel-%s-%d" % (gid, seq)
            relations.append(rel)
            paired.add(i)
            paired.add(j)
        # 3) отдельные совпадения группы без подтверждённой пары
        for i, w in enumerate(cands):
            if i in paired:
                continue
            unpaired.append({"group_id": gid, "group_name": gname,
                             "text": w["text"],
                             "normalized": w["normalized"],
                             "line_index": w["line_index"],
                             "start": w["char_start"], "end": w["char_end"],
                             "word_index": w["word_index"]})
    return {"relations": relations, "unpaired": unpaired,
            "mode": mode, "structure": st}


def rhyme_report_text(analysis):
    """Текстовый отчёт по рифмам (раздел 15 ТЗ 16): подтверждённые пары
    отдельно, одиночные совпадения группы — отдельно."""
    out = []
    rels = (analysis or {}).get("relations") or []
    unpaired = (analysis or {}).get("unpaired") or []
    out.append("Рифмовочные пары:")
    if rels:
        for i, r in enumerate(rels, start=1):
            left, right = r.get("left") or {}, r.get("right") or {}
            out.append("%d. %s ↔ %s" % (i, left.get("text"),
                                        right.get("text")))
            out.append("   Строки: %d–%d" % (
                int(left.get("line_index", 0)) + 1,
                int(right.get("line_index", 0)) + 1))
            out.append("   Группа: %s" % (r.get("group_name") or ""))
            out.append("   Уверенность: %d%%" % round(
                float(r.get("confidence") or 0) * 100))
    else:
        out.append("подтверждённых пар нет.")
    out.append("")
    out.append("Отдельные совпадения группы:")
    if unpaired:
        for u in unpaired:
            out.append("- %s" % u.get("text"))
        out.append("Для них подтверждённая пара в текущем контексте "
                   "не найдена.")
    else:
        out.append("нет.")
    return "\n".join(out)


def file_meta(path, root=None, with_hash=True):
    """Метаданные файла для индекса синхронизации (ТЗ раздел 7)."""
    p = Path(path)
    rel = p.name
    if root is not None:
        try:
            rel = p.resolve().relative_to(Path(root).resolve()).as_posix()
        except Exception:
            rel = str(p)
    try:
        st = p.stat()
    except Exception:
        return {"path": str(p), "relative_path": rel, "size": 0,
                "mtime_ns": 0, "sha256": "", "status": "unavailable",
                "last_seen": now_iso()}
    return {"path": str(p), "relative_path": rel, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns,
            "sha256": sha256_file(p) if with_hash else "",
            "status": "active", "last_seen": now_iso()}


def _norm_text_hash(text):
    """Хеш нормализованного текста (без пунктуации, регистр и пробелы не
    важны) — для поиска дубликатов, различающихся пробелами/переносами."""
    return DatasetStore._text_hash(text)


# ------------------------------------------------- сканирование текстов

def _scan_index_file(dataset):
    return dataset.root_dir / "index" / "scan.json"


def _load_scan_index(dataset):
    f = _scan_index_file(dataset)
    if not f.exists():
        return {"files": {}, "updated_at": ""}
    return _read_json(f, {"files": {}, "updated_at": ""})


def scan_text_source(dataset, source_id=None, with_hash=True):
    """Предпросмотр изменений источника текстов БЕЗ изменения данных.
    Возвращает new / modified / missing / unchanged и дубликаты текстов."""
    src = (dataset.get_source(source_id) if source_id
           else (dataset.sources() or [None])[0])
    if src is None:
        return {"available": False, "source_id": "", "source_name": "",
                "new": [], "modified": [], "missing": [], "unchanged": 0,
                "duplicates": [], "total": 0, "has_changes": False,
                "status": "unavailable"}
    path = Path(str(src.get("path") or ""))
    available = path.exists()
    idx = _load_scan_index(dataset)
    old = _scan_baseline_map(dataset, src, path)
    bl_corrupted = bool(getattr(dataset, "_baseline_corrupted", False))
    if old is None:
        old = (idx.get("files") or {}).get(str(src.get("id")), {})
    if not available:
        # недоступный источник: файлы НЕ удаляются, индекс сохраняется
        return {"available": False, "source_id": src.get("id"),
                "source_name": src.get("name"), "path": str(path),
                "new": [], "modified": [], "missing": [], "deleted": [],
                "unchanged": 0,
                "duplicates": [], "total": 0, "has_changes": False,
                "status": "unavailable",
                "change_set_id": "",
                "status_info": source_status(src, False)}
    try:
        texts = dataset._source_texts(src, dataset._labels_map())
    except Exception:
        texts = []
    cur = {}
    new, modified, unchanged = [], [], 0
    hashes = {}
    norm_hashes = {}
    for t in texts:
        p = t["path"]
        key = str(p)
        try:
            st = p.stat()
        except Exception:
            continue
        prev = old.get(key)
        rec = {"path": key, "relative_path": t.get("rel") or p.name,
               "file": p.name, "verdict": t.get("verdict"),
               "size": st.st_size, "mtime_ns": st.st_mtime_ns,
               "sha256": "", "status": "active", "last_seen": now_iso()}
        changed = True
        if prev is not None:
            same_size = prev.get("size") == st.st_size
            same_mtime = prev.get("mtime_ns") == st.st_mtime_ns
            if same_size and same_mtime:
                rec["sha256"] = prev.get("sha256", "")
                changed = False
        if changed and with_hash:
            try:
                rec["sha256"] = sha256_file(p)
            except Exception:
                rec["sha256"] = ""
            if prev is not None and prev.get("sha256") and \
                    prev.get("sha256") == rec["sha256"]:
                changed = False
        if prev is None:
            rec["status"] = "new"
            new.append(rec)
        elif changed:
            rec["status"] = "modified"
            rec["old_sha256"] = prev.get("sha256", "")
            modified.append(rec)
        else:
            rec["status"] = "unchanged"
            unchanged += 1
        cur[key] = rec
        if rec.get("sha256"):
            hashes.setdefault(rec["sha256"], []).append(rec)
        try:
            txt = read_text_any(p)
        except Exception:
            txt = ""
        nh = _norm_text_hash(txt)
        if nh:
            norm_hashes.setdefault(nh, []).append(rec)
    missing = []
    for key, prev in old.items():
        if key not in cur:
            rec = dict(prev)
            rec["status"] = "missing"
            missing.append(rec)
    duplicates = _text_duplicates(hashes, norm_hashes)
    rep = {"available": True, "source_id": src.get("id"),
           "source_name": src.get("name"), "path": str(path),
           "new": new, "modified": modified, "missing": missing,
           "deleted": missing,
           "unchanged": unchanged, "duplicates": duplicates,
           "total": len(cur), "has_changes": bool(new or modified or missing),
           "status": "changes" if (new or modified or missing) else "enabled",
           "status_info": source_status(src, bool(new or modified or missing)),
           "baseline_corrupted": bl_corrupted,
           "files": cur}
    rep["change_set_id"] = (change_set_id_for_source(rep)
                            if (new or modified or missing) else "")
    return rep


def _text_duplicates(hashes, norm_hashes):
    """Пары дубликатов: 1) полное совпадение SHA-256 файла; 2) совпадение
    нормализованного текста (пробелы/переносы/пунктуация не важны)."""
    out = []
    seen_pairs = set()
    for sha, recs in (hashes or {}).items():
        if len(recs) < 2:
            continue
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                a, b = recs[i], recs[j]
                key = tuple(sorted((a["path"], b["path"])))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                out.append({"kind": "sha256", "match": 100,
                            "a": a.get("relative_path") or a.get("file"),
                            "b": b.get("relative_path") or b.get("file"),
                            "a_path": a["path"], "b_path": b["path"]})
    for nh, recs in (norm_hashes or {}).items():
        if len(recs) < 2:
            continue
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                a, b = recs[i], recs[j]
                key = tuple(sorted((a["path"], b["path"])))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                out.append({"kind": "normalized", "match": 100,
                            "a": a.get("relative_path") or a.get("file"),
                            "b": b.get("relative_path") or b.get("file"),
                            "a_path": a["path"], "b_path": b["path"]})
    return out


def find_text_duplicates(dataset, source_id=None):
    """Дубликаты текстов по всем включённым источникам датасета
    (или по указанному источнику). Ничего не удаляет и не меняет."""
    rep = scan_text_source(dataset, source_id)
    return rep.get("duplicates", [])


def apply_text_scan(dataset, report, apply_deletions=True):
    """Записать индекс сканирования источника (служебный файл; тексты и
    файлы пользователя не меняются) и обновить baseline источника (ТЗ 12).
    apply_deletions=False — удаления НЕ подтверждены: baseline сохраняет
    удалённые записи, чтобы изменение не потерялось. Возвращает число
    файлов в индексе."""
    src_id = report.get("source_id")
    if not src_id:
        return 0
    idx = _load_scan_index(dataset)
    files = idx.setdefault("files", {})
    old = files.get(src_id) or {}
    merged = {}
    # ранее известные файлы сохраняем (в т.ч. временно недоступные/missing)
    for key, rec in old.items():
        merged[key] = rec
    for key, rec in (report.get("files") or {}).items():
        rec = dict(rec)
        rec["status"] = "active"
        merged[key] = rec
    for rec in report.get("missing", []):
        r = dict(rec)
        r["status"] = "missing"
        merged.setdefault(r.get("path"), r)
    files[src_id] = merged
    idx["updated_at"] = now_iso()
    f = _scan_index_file(dataset)
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(f, idx)
    # baseline = фактическое состояние после применения (ТЗ 12 раздел 3)
    update_text_baseline(dataset, report, apply_deletions=apply_deletions)
    prev_state = get_source_sync_state(dataset, src_id)
    upd = {"pending_changes": not bool(apply_deletions)
           and bool(report.get("missing")),
           "pending_deletions": not bool(apply_deletions)
           and bool(report.get("missing")),
           "last_sync_at": now_iso(),
           "sync_revision": int(prev_state.get("sync_revision") or 0) + 1}
    if report.get("change_set_id"):
        upd["last_applied_change_set_id"] = report["change_set_id"]
    update_source_sync_state(dataset, src_id, **upd)
    _update_deleted_archive(dataset, src_id, report,
                            apply_deletions=bool(apply_deletions))
    return len(merged)


def _update_deleted_archive(dataset, src_id, report, apply_deletions=True):
    """Архив удалённых текстов источника (ТЗ 12 раздел 6): запись не
    удаляется безвозвратно — она остаётся в sync_state (deleted_from_source).
    Вернувшийся файл убирается из архива."""
    prev = get_source_sync_state(dataset, src_id)
    arch = list(prev.get("deleted_from_source") or [])
    cur_paths = {str(rec.get("path")) for rec in
                 (report.get("files") or {}).values() if isinstance(rec, dict)}
    if apply_deletions:
        known = {str(a.get("path")) for a in arch}
        for rec in report.get("missing", []) or []:
            p = str(rec.get("path") or "")
            if not p or p in known:
                continue
            arch.append({"path": p,
                         "relative_path": rec.get("relative_path") or rec.get("file", ""),
                         "sha256": rec.get("sha256", ""),
                         "status": "deleted_from_source",
                         "deleted_at": now_iso()})
            known.add(p)
    if cur_paths:
        arch = [a for a in arch if str(a.get("path")) not in cur_paths]
    if arch != list(prev.get("deleted_from_source") or []):
        update_source_sync_state(dataset, src_id, deleted_from_source=arch)
    return arch


def scan_dataset_sources(dataset, source_ids=None):
    """Предпросмотр по всем источникам датасета (включённые и отключённые)."""
    reports = []
    for src in dataset.sources():
        if source_ids is not None and src.get("id") not in source_ids:
            continue
        rep = scan_text_source(dataset, src.get("id"))
        rep["enabled"] = bool(src.get("enabled", True))
        reports.append(rep)
    total_new = sum(len(r.get("new", [])) for r in reports)
    total_mod = sum(len(r.get("modified", [])) for r in reports)
    total_del = sum(len(r.get("missing", [])) for r in reports)
    dups = []
    for r in reports:
        dups.extend(r.get("duplicates", []))
    return {"sources": reports, "new": total_new, "modified": total_mod,
            "missing": total_del, "duplicates": dups,
            "has_changes": bool(total_new or total_mod or total_del or dups)}


def apply_dataset_scan(dataset, report):
    """Применить индекс сканирования ко всем источникам отчёта."""
    n = 0
    for rep in report.get("sources", []):
        n += apply_text_scan(dataset, rep)
    return n


def sync_text_source(dataset, source_id=None):
    """Синхронизация источника: импорт файловых источников (jsonl/csv/...),
    обновление индекса сканирования. Тексты пользователя НЕ изменяются и
    НЕ удаляются. Возвращает {"report", "texts", "by_verdict"}."""
    rep = scan_text_source(dataset, source_id)
    src_id = rep.get("source_id")
    if src_id:
        src = dataset.get_source(src_id)
        if src and src.get("kind") in FILE_SOURCE_KINDS:
            try:
                dataset.scan_source(src_id)
            except Exception:
                pass
            rep = scan_text_source(dataset, source_id)
    apply_text_scan(dataset, rep)
    src = dataset.get_source(rep.get("source_id")) if rep.get("source_id") else None
    texts = dataset._source_texts(src, dataset._labels_map()) if src else []
    per = {}
    for t in texts:
        per[t["verdict"]] = per.get(t["verdict"], 0) + 1
    return {"report": rep, "texts": len(texts), "by_verdict": per}


# ------------------------------------------- фрагменты: разбор и дубликаты

FRAG_SEPARATORS = {"comma": ",", "semicolon": ";", "tab": "\t",
                   "newline": "\n", "mixed": "смешанный"}


def parse_fragment_text(blob):
    """Разбор файла фрагментов. Поддерживаются запятая, точка с запятой,
    перенос строки, табуляция и смешанный формат. Возвращает уникальные
    значения, дубликаты внутри файла и число пустых значений."""
    text = str(blob or "")
    raw_lines = text.splitlines()
    seps = set()
    parts = []
    empty = 0
    for line in raw_lines:
        if not line.strip():
            empty += 1
            continue
        if "\t" in line:
            seps.add("tab")
            chunks = line.split("\t")
        elif ";" in line:
            seps.add("semicolon")
            chunks = line.split(";")
        elif "," in line:
            seps.add("comma")
            chunks = line.split(",")
        else:
            seps.add("newline")
            chunks = [line]
        parts.extend(c.strip() for c in chunks)
    if len(seps) > 1:
        separator = "mixed"
    elif seps:
        separator = next(iter(seps))
    else:
        separator = "none"
    values, dupes = [], []
    seen = {}
    for p in parts:
        if not p:
            empty += 1
            continue
        norm = normalize_fragment(p)
        if not norm:
            empty += 1
            continue
        if norm in seen:
            dupes.append(p)
            continue
        seen[norm] = p
        values.append(p)
    return {"separator": separator, "values": values,
            "duplicates_inside": dupes, "empty": empty,
            "lines": len(raw_lines), "total": len(parts)}


def fragment_plan(base, cat_id, path):
    """Предпросмотр импорта файла фрагментов в категорию: новые, уже
    существующие, дубликаты внутри файла, межкатегорийные совпадения.
    База НЕ изменяется."""
    p = Path(str(path or ""))
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": "Файл не найден", "path": str(p),
                "category_id": cat_id, "new": [], "existing": [],
                "duplicates_inside": [], "empty": 0, "total": 0,
                "other_categories": [], "separator": "none", "lines": 0}
    ext = p.suffix.lower()
    if ext == ".jsonl":
        vals, dupes = [], []
        seen_v = {}
        for line in read_text_any(p).splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                v = str(rec.get("text") or "").strip()
            elif isinstance(rec, str):
                v = rec.strip()
            else:
                v = ""
            if not v:
                continue
            norm = normalize_fragment(v)
            if norm in seen_v:
                dupes.append(v)
                continue
            seen_v[norm] = v
            vals.append(v)
        parsed = {"separator": "jsonl", "values": vals,
                  "duplicates_inside": dupes, "empty": 0,
                  "lines": len(vals), "total": len(vals)}
    elif ext == ".csv":
        vals, dupes = [], []
        seen_v = {}
        with p.open(encoding="utf-8-sig", newline="") as fh:
            for i, row in enumerate(csv.reader(fh)):
                if not row:
                    continue
                v = str(row[0] or "").strip()
                if i == 0 and v.lower() in ("text", "phrase", "fragment",
                                            "фрагмент", "текст"):
                    continue
                if not v:
                    continue
                norm = normalize_fragment(v)
                if norm in seen_v:
                    dupes.append(v)
                    continue
                seen_v[norm] = v
                vals.append(v)
        parsed = {"separator": "csv", "values": vals,
                  "duplicates_inside": dupes, "empty": 0,
                  "lines": len(vals), "total": len(vals)}
    else:
        parsed = parse_fragment_text(read_text_any(p))
    existing_norms = {f.get("normalized") for f in base.fragments(cat_id)}
    new, existing = [], []
    for v in parsed["values"]:
        if normalize_fragment(v) in existing_norms:
            existing.append(v)
        else:
            new.append(v)
    other = []
    for v in parsed["values"]:
        found = [c.get("name") for c, f in base.find_fragment_anywhere(v)
                 if c.get("id") != cat_id]
        if found:
            other.append({"text": v, "categories": found})
    return {"ok": True, "path": str(p), "category_id": cat_id,
            "values": parsed["values"],
            "separator": parsed["separator"], "lines": parsed["lines"],
            "total": parsed["total"], "new": new, "existing": existing,
            "duplicates_inside": parsed["duplicates_inside"],
            "empty": parsed["empty"], "other_categories": other,
            "has_changes": bool(new)}


def apply_fragment_plan(base, cat_id, plan, source="file", note="",
                        apply_deletions=True):
    """Записать в категорию ТОЛЬКО новые значения из плана. Исходный файл
    пользователя не изменяется. Возвращает {"added", "skipped"}.
    Фрагменты получают происхождение (source / source_file) — это нужно,
    чтобы отличать внешние файлы от ручных записей (ТЗ 12 раздел 7)."""
    if not plan or not plan.get("ok"):
        return {"added": 0, "skipped": 0}
    added = skipped = 0
    path = Path(str(plan.get("path") or ""))
    src = source or ("file:%s" % path.name)
    if src in ("file", "sync", "external_file", "file:"):
        src = "external_file"
    src_file = path.name if path.name else None
    for v in plan.get("new", []):
        rec = base.add_fragment(cat_id, v, source=src, note=note,
                                source_file=src_file)
        if rec:
            added += 1
        else:
            skipped += 1
    # файл фрагментов запоминается в baseline (для обнаружения удалений);
    # при неприменённых удалениях прежние значения сохраняются
    if path.exists():
        try:
            register_fragment_file(base, cat_id, path,
                                   apply_deletions=apply_deletions)
        except Exception:
            pass
    return {"added": added, "skipped": skipped}


def cross_category_matches(base, text):
    """Категории, в которых фрагмент уже есть (по normalized), кроме
    указанной. Межкатегорийная связь — допустимое состояние, не ошибка."""
    norm = normalize_fragment(text)
    out = []
    if not norm:
        return out
    for cat, f in base.find_fragment_anywhere(text):
        out.append({"category_id": cat.get("id"), "category_name": cat.get("name"),
                    "fragment_id": f.get("id")})
    return out


def fragment_categories(base, text):
    """Все категории фрагмента (мультикатегорийность, задача 13.1).

    Один и тот же фрагмент (по normalized / алиасам) может находиться в
    НЕСКОЛЬКИХ категориях — это НЕ дубликат. Дубликат — только одинаковый
    normalized ВНУТРИ одной категории.

    Возвращает [{"id", "name"}] — стабильные category_id и имена категорий
    (в порядке категорий базы)."""
    norm = normalize_fragment(text)
    if not norm:
        return []
    out = []
    for cat, _f in base.find_fragment_anywhere(text):
        cid = cat.get("id") or ""
        if any(c["id"] == cid for c in out):
            continue
        out.append({"id": cid, "name": cat.get("name", "?")})
    return out


def fragment_record(base, frag, start=None, end=None):
    """Структура фрагмента для отчёта (задача 13.1):
    {text, fragment_id, category_ids, categories, start, end}.

    Все категории фрагмента берутся из базы по normalized (стабильные
    category_id), а не только из категории, где лежит запись."""
    text = str((frag or {}).get("text") or "")
    cats = fragment_categories(base, text)
    if not cats:
        cats = [{"id": (frag or {}).get("category_id") or "",
                 "name": (frag or {}).get("category_name") or ""}]
    return {
        "text": text,
        "fragment_id": (frag or {}).get("id") or "",
        "category_ids": [c["id"] for c in cats],
        "categories": cats,
        "start": start,
        "end": end,
    }


def fragment_duplicate_check(base, cat_id, text):
    """Проверка дубликата ВНУТРИ одной категории.

    Возвращает {"duplicate": bool, "fragment": запись|None,
    "other_categories": [{"category_id","category_name","fragment_id"}...]}.
    Одинаковый фрагмент в другой категории — НЕ дубликат."""
    norm = normalize_fragment(text)
    if not norm:
        return {"duplicate": False, "fragment": None, "other_categories": []}
    dup = base.find_fragment(cat_id, text)
    others = []
    for cat, f in base.find_fragment_anywhere(text):
        if cat.get("id") == cat_id:
            continue
        others.append({"category_id": cat.get("id"),
                       "category_name": cat.get("name"),
                       "fragment_id": f.get("id")})
    return {"duplicate": dup is not None, "fragment": dup,
            "other_categories": others}


def cleanup_fragment_file(path, backups_root, keep_values=None,
                          operation="cleanup_duplicates", session=""):
    """Очистить исходный файл фрагментов от дубликатов. ПЕРЕД изменением
    создаётся резервная копия в data/backups/<дата-время>/."""
    p = Path(str(path or ""))
    if not p.exists():
        return {"ok": False, "error": "Файл не найден", "removed": 0,
                "backup": ""}
    blob = read_text_any(p)
    parsed = parse_fragment_text(blob)
    values = list(keep_values) if keep_values is not None else parsed["values"]
    before = parsed["total"]
    backup = make_backup(backups_root, operation,
                         [str(p)], note="перед очисткой дубликатов",
                         session=session)
    p.write_text("\n".join(values) + ("\n" if values else ""),
                 encoding="utf-8")
    return {"ok": True, "path": str(p), "kept": len(values),
            "removed": max(0, before - len(values)),
            "duplicates_inside": parsed["duplicates_inside"],
            "backup": backup.get("dir", ""),
            "backup_manifest": backup.get("manifest_path", "")}


def scan_fragment_folder(base, folder, cat_id=None):
    """Предпросмотр всех файлов фрагментов в папке (по категориям базы:
    <base>/categories/<slug>/phrases.txt, phrases.jsonl и любые *.txt/csv
    внутри папки категории)."""
    folder = Path(str(folder or ""))
    out = {"folder": str(folder), "available": folder.exists(),
           "files": [], "new": 0, "existing": 0, "duplicates": 0,
           "has_changes": False}
    if not folder.is_dir():
        return out
    cats = base.categories()
    for cat in cats:
        cdir = Path(cat.get("_dir") or base._cat_dir(cat))
        if not cdir.is_dir():
            continue
        if folder != cdir and cdir != folder and folder not in cdir.parents \
                and cdir not in folder.parents:
            continue
        for p in sorted(cdir.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".txt", ".csv", ".jsonl"):
                continue
            plan = fragment_plan(base, cat["id"], p)
            if not plan.get("ok"):
                continue
            out["files"].append({"path": str(p), "category_id": cat["id"],
                                 "category_name": cat.get("name"),
                                 "new": len(plan["new"]),
                                 "existing": len(plan["existing"]),
                                 "duplicates": len(plan["duplicates_inside"]),
                                 "empty": plan["empty"],
                                 "other_categories": plan["other_categories"],
                                 "plan": plan})
            out["new"] += len(plan["new"])
            out["existing"] += len(plan["existing"])
            out["duplicates"] += len(plan["duplicates_inside"])
    out["has_changes"] = bool(out["new"])
    return out


# ----------------------------------------------------------- резервные копии

def _backup_kind_for(path):
    parts = [p.lower() for p in Path(path).parts]
    for kind in BACKUP_KINDS:
        if kind in parts:
            return kind
    return "files"


def make_backup(backups_root, operation, paths=(), note="", session="",
                result="ok"):
    """Резервная копия перед опасным действием.
    Структура: data/backups/<YYYY-MM-DD_HH-MM-SS>/manifest.json +
    datasets/ | marker_bases/ | training/ | files/."""
    root = Path(str(backups_root or ""))
    if not str(root):
        return {"ok": False, "error": "не задана папка резервных копий"}
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    bdir = root / stamp
    n = 2
    while bdir.exists():
        bdir = root / ("%s_%d" % (stamp, n))
        n += 1
    bdir.mkdir(parents=True, exist_ok=True)
    manifest = {"created_at": now_iso(), "operation": operation, "note": note,
                "session": session, "result": result, "files": [],
                "backup_dir": str(bdir)}
    for src in (paths or []):
        sp = Path(str(src or ""))
        if not str(sp) or not sp.exists():
            continue
        kind = _backup_kind_for(sp)
        dest_dir = bdir / kind
        dest_dir.mkdir(parents=True, exist_ok=True)
        try:
            if sp.is_dir():
                dest = dest_dir / sp.name
                k = 2
                while dest.exists():
                    dest = dest_dir / ("%s_%d" % (sp.name, k))
                    k += 1
                shutil.copytree(sp, dest)
                files = []
                for f in dest.rglob("*"):
                    if f.is_file():
                        files.append({"path": str(f),
                                      "sha256": sha256_file(f)})
                manifest["files"].append({"original": str(sp),
                                          "backup": str(dest),
                                          "kind": kind, "is_dir": True,
                                          "entries": files})
            else:
                dest = dest_dir / sp.name
                k = 2
                while dest.exists():
                    dest = dest_dir / ("%s_%d%s" % (sp.stem, k, sp.suffix))
                    k += 1
                shutil.copy2(sp, dest)
                manifest["files"].append({"original": str(sp),
                                          "backup": str(dest), "kind": kind,
                                          "is_dir": False,
                                          "sha256": sha256_file(dest)})
        except Exception as exc:
            manifest["files"].append({"original": str(sp), "error": str(exc),
                                      "kind": kind})
    mpath = bdir / "manifest.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    return {"ok": True, "dir": str(bdir), "manifest": manifest,
            "manifest_path": str(mpath)}


def list_backups(backups_root):
    """Список резервных копий (новые сверху)."""
    root = Path(str(backups_root or ""))
    out = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir(), reverse=True):
        if not d.is_dir():
            continue
        mp = d / "manifest.json"
        if not mp.exists():
            continue
        man = _read_json(mp, {})
        out.append({"dir": str(d), "name": d.name,
                    "operation": man.get("operation", ""),
                    "created_at": man.get("created_at", ""),
                    "files": len(man.get("files", [])),
                    "result": man.get("result", "")})
    return out


def restore_backup(backup_dir, overwrite=True):
    """Восстановить файлы из резервной копии по manifest.json. По умолчанию
    существующие файлы перезаписываются (перед восстановлением вызывающий
    код может сделать ещё одну копию). Возвращает {"restored", "errors"}."""
    bdir = Path(str(backup_dir or ""))
    mp = bdir / "manifest.json"
    if not mp.exists():
        return {"restored": 0, "errors": ["manifest.json не найден"]}
    man = _read_json(mp, {})
    restored, errors = 0, []
    for rec in man.get("files", []):
        orig = Path(str(rec.get("original") or ""))
        src = Path(str(rec.get("backup") or ""))
        if not str(orig) or not str(src) or not src.exists():
            continue
        try:
            if rec.get("is_dir"):
                if orig.exists() and not overwrite:
                    errors.append("существует: %s" % orig)
                    continue
                if orig.exists():
                    shutil.rmtree(orig, ignore_errors=True)
                shutil.copytree(src, orig)
                restored += 1
            else:
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, orig)
                restored += 1
        except Exception as exc:
            errors.append("%s: %s" % (orig, exc))
    return {"restored": restored, "errors": errors}


# ------------------------------------------------- защита от удаления

def physical_delete(path, confirm_word="", confirm1=False, confirm2=False):
    """Физическое удаление пользовательских данных — ТОЛЬКО при двойном
    подтверждении и вводе слова DELETE_CONFIRM_WORD («УДАЛИТЬ НАВСЕГДА»).
    Во всех остальных случаях ничего не делает и возвращает причину."""
    word = str(confirm_word or "").strip().upper()
    if not (confirm1 and confirm2):
        return {"deleted": False, "reason": "double_confirmation_required",
                "path": str(path)}
    if word != DELETE_CONFIRM_WORD.upper():
        return {"deleted": False, "reason": "confirm_word_required",
                "path": str(path)}
    p = Path(str(path or ""))
    if not str(p) or not p.exists():
        return {"deleted": False, "reason": "not_found", "path": str(p)}
    try:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    except Exception as exc:
        return {"deleted": False, "reason": "error: %s" % exc, "path": str(p)}
    return {"deleted": not p.exists(), "reason": "ok", "path": str(p)}


def delete_target_info(path):
    """Сводка для окна подтверждения физического удаления: точный путь,
    число файлов, размер, категория операции."""
    p = Path(str(path or ""))
    info = {"path": str(p), "exists": p.exists(), "is_dir": False,
            "files": 0, "size": 0, "kind": "файл"}
    if not p.exists():
        return info
    if p.is_dir():
        info["is_dir"] = True
        info["kind"] = "папка"
        try:
            for f in p.rglob("*"):
                if f.is_file():
                    info["files"] += 1
                    try:
                        info["size"] += f.stat().st_size
                    except Exception:
                        pass
        except Exception:
            pass
    else:
        info["files"] = 1
        try:
            info["size"] = p.stat().st_size
        except Exception:
            pass
    return info


def archive_path(path, archive_root):
    """Архивировать (переместить) файл/папку вместо удаления. Возвращает
    новый путь."""
    p = Path(str(path or ""))
    root = Path(str(archive_root or ""))
    if not p.exists():
        return ""
    root.mkdir(parents=True, exist_ok=True)
    dest = root / p.name
    n = 2
    while dest.exists():
        dest = root / ("%s_%d" % (p.name, n))
        n += 1
    shutil.move(str(p), str(dest))
    return str(dest)


# ------------------------------------------------- сводный отчёт синхронизации

def build_sync_report(dataset=None, base=None, training_dir=None,
                      with_hash=True):
    """Полный предпросмотр синхронизации: тексты + фрагменты + обучение.
    Ничего не изменяет — только читает и считает."""
    rep = {"texts": {"sources": [], "new": 0, "modified": 0, "missing": 0,
                     "duplicates": [], "has_changes": False},
           "fragments": {"categories": 0, "fragments": 0, "files": [],
                         "new": 0, "existing": 0, "duplicates": 0,
                         "other_categories": [], "has_changes": False},
           "training": {"new": [], "modified": [], "missing": [],
                        "unchanged": 0, "has_changes": False},
           "has_changes": False}
    if dataset is not None:
        trep = scan_dataset_sources(dataset)
        rep["texts"] = trep
    if base is not None:
        cats = base.categories()
        n_frag = 0
        for c in cats:
            n_frag += len(base.fragments(c["id"]))
        frep = {"categories": len(cats), "fragments": n_frag, "files": [],
                "new": 0, "existing": 0, "duplicates": 0,
                "other_categories": [], "has_changes": False}
        for c in cats:
            cdir = Path(c.get("_dir") or base._cat_dir(c))
            for name in ("phrases.txt", "phrases.csv"):
                p = cdir / name
                if not p.exists():
                    continue
                plan = fragment_plan(base, c["id"], p)
                if not plan.get("ok"):
                    continue
                frep["files"].append({
                    "path": str(p), "category_id": c["id"],
                    "category_name": c.get("name"),
                    "new": len(plan["new"]),
                    "existing": len(plan["existing"]),
                    "duplicates": len(plan["duplicates_inside"]),
                    "other_categories": plan["other_categories"],
                    "plan": plan})
                frep["new"] += len(plan["new"])
                frep["existing"] += len(plan["existing"])
                frep["duplicates"] += len(plan["duplicates_inside"])
                frep["other_categories"].extend(plan["other_categories"])
        frep["has_changes"] = bool(frep["new"])
        # удалённые фрагменты (ТЗ 12 раздел 7) — из сравнения с baseline
        try:
            fdel = scan_fragment_deletions(base)
        except Exception:
            fdel = {"deleted": [], "manual_kept": []}
        frep["deleted"] = fdel.get("deleted", [])
        frep["manual_kept"] = fdel.get("manual_kept", [])
        try:
            frep["restored"] = scan_fragment_restores(base)
        except Exception:
            frep["restored"] = []
        frep["has_changes"] = bool(frep["new"] or frep["deleted"]
                                   or frep["restored"])
        frep["change_set_id"] = change_set_id_fragments(frep)
        rep["fragments"] = frep
    if training_dir:
        rep["training"] = scan_training(training_dir)
    rep["has_changes"] = bool(rep["texts"].get("has_changes")
                              or rep["fragments"].get("has_changes")
                              or rep["training"].get("has_changes"))
    rep["change_set_ids"] = {}
    for s in (rep.get("texts", {}) or {}).get("sources", []):
        if s.get("new") or s.get("modified") or s.get("missing"):
            rep["change_set_ids"][str(s.get("source_id"))] = \
                s.get("change_set_id") or change_set_id_for_source(s)
    rep["change_set_id"] = change_set_id(rep)
    rep["changes"] = collect_sync_changes(rep)
    return rep


def format_sync_report(rep):
    """Текст предпросмотра синхронизации (для окна подтверждения)."""
    t = rep.get("texts", {})
    f = rep.get("fragments", {})
    tr = rep.get("training", {})
    lines = ["Найдены изменения:", "", "Тексты:"]
    lines.append("Новых файлов: %d" % t.get("new", 0))
    lines.append("Изменённых файлов: %d" % t.get("modified", 0))
    lines.append("Удалённых файлов: %d" % t.get("missing", 0))
    lines.append("Возможных дубликатов: %d" % len(t.get("duplicates", [])))
    lines += ["", "Фрагменты:"]
    lines.append("Новых строк: %d" % f.get("new", 0))
    lines.append("Уже существующих: %d" % f.get("existing", 0))
    lines.append("Дубликатов: %d" % f.get("duplicates", 0))
    lines.append("Конфликтов: %d" % len(f.get("other_categories", [])))
    lines.append("Удалённых фрагментов: %d" % len(f.get("deleted", [])))
    lines += ["", "Обучающие файлы:"]
    lines.append("Новых файлов: %d" % len(tr.get("new", [])))
    if not rep.get("has_changes"):
        lines = ["Изменений не найдено."]
        return "\n".join(lines)
    # удалённые файлы и фрагменты — отдельным блоком (ТЗ 12 разделы 5, 9)
    deleted_files = []
    for s in t.get("sources", []) or []:
        for rec in s.get("missing", []) or []:
            deleted_files.append((s.get("source_name") or s.get("source_id"),
                                  rec.get("relative_path") or rec.get("file")))
    if deleted_files:
        lines += ["", "Удалённые файлы (не удаляются с диска):"]
        for name, rel in deleted_files:
            lines.append("- %s (%s)" % (rel, name))
    if f.get("deleted"):
        lines += ["", "Удалённые фрагменты:"]
        for d in f.get("deleted"):
            lines.append("- %s (категория: %s, источник: %s)" % (
                d.get("text") or d.get("normalized"),
                d.get("category_name") or d.get("category_id"),
                d.get("source_file") or "?"))
    if f.get("manual_kept"):
        lines += ["", "Ручные фрагменты (не будут удалены):"]
        for d in f.get("manual_kept"):
            lines.append("- %s (категория: %s)" % (
                d.get("text") or d.get("normalized"),
                d.get("category_name") or d.get("category_id")))
    if deleted_files or f.get("deleted"):
        lines += ["",
                  "Внимание: будут изменены активные записи по удалённым "
                  "файлам/фрагментам. Физические файлы приложения удаляться "
                  "не будут. Продолжить?"]
    return "\n".join(lines)


# ============================================================================
# BASELINE СИНХРОНИЗАЦИИ И ОБНАРУЖЕНИЕ УДАЛЕНИЙ (ТЗ 12)
# ============================================================================
#
# Baseline — состояние источника, с которым сравниваются будущие изменения.
# После успешного применения синхронизации baseline перестраивается по
# фактическому состоянию: если файлы/фрагменты не менялись, diff пуст и
# уведомление не показывается (в т.ч. после перезапуска программы).
#
# Файлы состояния (служебные, атомарная запись):
#   data/datasets/<id>/index/baseline.json  — baseline текстовых источников
#   data/datasets/<id>/index/sync_state.json — состояние синхронизации
#   data/marker_bases/<id>/sync/baseline.json — baseline файлов фрагментов
#   data/marker_bases/<id>/sync/state.json   — состояние синхронизации базы

SYNC_STATE_VERSION = 1

# Индикаторы состояния синхронизации (ТЗ 12 раздел 16): цвет + текстовая
# подпись, цвет не единственный носитель смысла.
SYNC_STATUS = {
    "up_to_date": {
        "icon": "🟢", "label": "Актуально",
        "text": "🟢 Актуально",
        "tooltip": "Источник актуален: текущее состояние совпадает с последним "
                   "успешно применённым baseline."},
    "pending": {
        "icon": "🟡", "label": "Требуется синхронизация",
        "text": "🟡 Требуется синхронизация",
        "tooltip": "Найдены новые или изменённые файлы. Нажмите "
                   "«Синхронизировать»."},
    "deletions": {
        "icon": "🟠", "label": "Найдены удаления",
        "text": "🟠 Найдены удаления · Требуется подтверждение",
        "tooltip": "Файлы или фрагменты исчезли из источника. Физически "
                   "ничего не удаляется — нужно подтверждение."},
    "pending_deletions": {
        "icon": "🟠", "label": "Остались неприменённые удаления",
        "text": "🟠 Остались неприменённые удаления",
        "tooltip": "Добавления и изменения применены, но удаления ждут "
                   "отдельного подтверждения."},
    "unavailable": {
        "icon": "⚪", "label": "Источник недоступен",
        "text": "⚪ Источник недоступен",
        "tooltip": "Папка или диск недоступны. Индекс и baseline сохранены, "
                   "файлы не удаляются."},
    "disabled": {
        "icon": "🔴", "label": "Отключён",
        "text": "🔴 Отключён",
        "tooltip": "Источник отключён: файлы на диске остаются, но не "
                   "участвуют в статистике и автоанализе."},
}


# ------------------------------------------------- атомарная запись состояния

def atomic_write_json(path, data, backup=True):
    """Атомарная запись JSON (ТЗ 12 раздел 15): временный файл -> flush/fsync
    -> os.replace. Перед заменой предыдущее состояние копируется в .bak."""
    p = Path(str(path))
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    blob = json.dumps(data, ensure_ascii=False, indent=1)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(blob)
        try:
            fh.flush()
            os.fsync(fh.fileno())
        except Exception:
            pass
    if backup and p.exists():
        try:
            shutil.copy2(p, p.with_name(p.name + ".bak"))
        except Exception:
            pass
    os.replace(tmp, p)
    return str(p)


def _read_json_tolerant(path):
    """Прочитать JSON; при повреждении вернуть (None, True) и сохранить
    повреждённый файл для диагностики (ТЗ 12 раздел 15)."""
    p = Path(str(path))
    if not p.exists():
        return None, False
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data, False
        return None, True
    except Exception:
        return None, True


def _preserve_corrupted(path):
    p = Path(str(path))
    if not p.exists():
        return ""
    dst = p.with_name(p.name + ".corrupt.json")
    try:
        i = 1
        while dst.exists():
            dst = p.with_name("%s.corrupt%d.json" % (p.name, i))
            i += 1
        shutil.copy2(p, dst)
        return str(dst)
    except Exception:
        return ""


# ---------------------------------------------------------- baseline текстов

def text_baseline_file(dataset):
    return dataset.root_dir / "index" / "baseline.json"


def dataset_sync_state_file(dataset):
    return dataset.root_dir / "index" / "sync_state.json"


def load_text_baseline(dataset):
    """Baseline текстовых источников датасета. Повреждённый файл не ломает
    работу: возвращается пустой baseline с флагом _corrupted (файлы НЕ
    считаются удалёнными)."""
    f = text_baseline_file(dataset)
    data, corrupted = _read_json_tolerant(f)
    if corrupted:
        _preserve_corrupted(f)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", SYNC_STATE_VERSION)
    data.setdefault("sources", {})
    data.setdefault("updated_at", "")
    data["_corrupted"] = bool(corrupted)
    return data


def save_text_baseline(dataset, baseline):
    data = dict(baseline or {})
    data.pop("_corrupted", None)
    data["version"] = SYNC_STATE_VERSION
    data["updated_at"] = now_iso()
    atomic_write_json(text_baseline_file(dataset), data)
    return data


def _scan_baseline_map(dataset, src, path):
    """Старые записи источника из baseline (ключ — абсолютный путь).
    None — baseline для источника ещё нет (fallback на индекс сканирования)."""
    bl = load_text_baseline(dataset)
    try:
        dataset._baseline_corrupted = bool(bl.get("_corrupted"))
    except Exception:
        pass
    if bl.get("_corrupted"):
        return None
    bl_src = (bl.get("sources") or {}).get(str(src.get("id")))
    if not bl_src or not bl_src.get("files"):
        return None
    out = {}
    for rel, rec in (bl_src.get("files") or {}).items():
        if not isinstance(rec, dict):
            continue
        rec = dict(rec)
        key = rec.get("path") or str(Path(path) / rel)
        rec["path"] = key
        rec["relative_path"] = rec.get("relative_path") or rel
        rec["file"] = rec.get("file") or Path(key).name
        out[key] = rec
    return out


def update_text_baseline(dataset, report, apply_deletions=True):
    """Перестроить baseline источника по фактическому состоянию отчёта.
    apply_deletions=False — удаления не подтверждены: удалённые записи
    сохраняются в baseline, чтобы изменение не потерялось."""
    bl = load_text_baseline(dataset)
    srcs = bl.setdefault("sources", {})
    sid = str(report.get("source_id") or "")
    if not sid:
        return bl
    prev = srcs.get(sid) or {}
    files = {}
    for key, rec in (report.get("files") or {}).items():
        if not isinstance(rec, dict):
            continue
        rel = rec.get("relative_path") or rec.get("file") or Path(key).name
        files[rel] = {"path": rec.get("path", key),
                      "relative_path": rel,
                      "sha256": rec.get("sha256", ""),
                      "size": rec.get("size", 0),
                      "mtime_ns": rec.get("mtime_ns", 0),
                      "status": "active"}
    if not apply_deletions:
        for rel, old in (prev.get("files") or {}).items():
            if rel not in files:
                files[rel] = old
    srcs[sid] = {"source_id": sid,
                 "path": report.get("path", prev.get("path", "")),
                 "name": report.get("source_name", prev.get("name", "")),
                 "scanned_at": now_iso(),
                 "applied_at": now_iso(),
                 "files": files,
                 "fragments": prev.get("fragments") or {},
                 "sync_revision": int(prev.get("sync_revision") or 0) + 1}
    save_text_baseline(dataset, bl)
    return bl


# ------------------------------------------------- состояние синхронизации

def _load_state_file(path):
    data, corrupted = _read_json_tolerant(path)
    if corrupted:
        _preserve_corrupted(path)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("sources", {})
    return data


def get_source_sync_state(dataset, source_id):
    st = _load_state_file(dataset_sync_state_file(dataset))
    rec = (st.get("sources") or {}).get(str(source_id)) or {}
    return dict(rec) if isinstance(rec, dict) else {}


def update_source_sync_state(dataset, source_id, **fields):
    path = dataset_sync_state_file(dataset)
    st = _load_state_file(path)
    srcs = st.setdefault("sources", {})
    rec = dict(srcs.get(str(source_id)) or {})
    rec.update(fields)
    rec["source_id"] = str(source_id)
    rec["updated_at"] = now_iso()
    srcs[str(source_id)] = rec
    st["updated_at"] = now_iso()
    atomic_write_json(path, st)
    return rec


def fragment_baseline_file(base):
    return base.root_dir / "sync" / "baseline.json"


def base_sync_state_file(base):
    return base.root_dir / "sync" / "state.json"


def load_fragment_baseline(base):
    f = fragment_baseline_file(base)
    data, corrupted = _read_json_tolerant(f)
    if corrupted:
        _preserve_corrupted(f)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("version", SYNC_STATE_VERSION)
    data.setdefault("files", {})
    data.setdefault("fragments", {})
    data.setdefault("updated_at", "")
    data["_corrupted"] = bool(corrupted)
    return data


def save_fragment_baseline(base, bl):
    data = dict(bl or {})
    data.pop("_corrupted", None)
    data["version"] = SYNC_STATE_VERSION
    data["updated_at"] = now_iso()
    atomic_write_json(fragment_baseline_file(base), data)
    return data


def get_fragment_sync_state(base):
    st = _load_state_file(base_sync_state_file(base))
    rec = {k: v for k, v in st.items() if k != "sources"}
    return rec


def update_fragment_sync_state(base, **fields):
    path = base_sync_state_file(base)
    st = _load_state_file(path)
    st.update(fields)
    st["updated_at"] = now_iso()
    atomic_write_json(path, st)
    return st


# ------------------------------------------------- baseline файлов фрагментов

def register_fragment_file(base, cat_id, path, apply_deletions=True):
    """Запомнить файл фрагментов в baseline базы (значения, хеш, категория).
    Нужно, чтобы обнаруживать удалённые из файла фрагменты (ТЗ 12 раздел 7).
    apply_deletions=False — прежние значения сохраняются (удаления ещё не
    подтверждены)."""
    p = Path(str(path or ""))
    if not p.exists() or not p.is_file():
        return None
    plan = fragment_plan(base, cat_id, p)
    if not plan.get("ok"):
        return None
    vals = list(plan.get("values") or [])
    norms, texts = [], {}
    for v in vals:
        n = normalize_fragment(v)
        if not n:
            continue
        norms.append(n)
        texts.setdefault(n, v)
    bl = load_fragment_baseline(base)
    prev = (bl.get("files") or {}).get(str(p)) or {}
    if not apply_deletions:
        for n in (prev.get("values") or []):
            if n not in norms:
                norms.append(n)
                texts.setdefault(n, (prev.get("texts") or {}).get(n, n))
    rec = {"category_id": cat_id, "source_file": p.name, "path": str(p),
           "values": norms, "texts": texts,
           "sha256": sha256_file(p), "updated_at": now_iso()}
    bl.setdefault("files", {})[str(p)] = rec
    save_fragment_baseline(base, bl)
    return rec


def scan_fragment_deletions(base):
    """Обнаружить фрагменты, исчезнувшие из файлов фрагментов (сравнение с
    baseline). Ничего не удаляет: только план (ТЗ 12 раздел 7)."""
    out = {"deleted": [], "manual_kept": [], "missing_files": [],
           "corrupted": False}
    bl = load_fragment_baseline(base)
    if bl.get("_corrupted"):
        out["corrupted"] = True
        return out
    seen = set()
    for path_str, rec in (bl.get("files") or {}).items():
        if not isinstance(rec, dict):
            continue
        p = Path(str(path_str))
        cat_id = rec.get("category_id")
        if not cat_id or not base.get_category(cat_id):
            continue
        if not p.exists():
            out["missing_files"].append(str(p))
            continue  # файл недоступен — не считаем удалением
        plan = fragment_plan(base, cat_id, p)
        if not plan.get("ok"):
            continue
        cur_norms = {normalize_fragment(v) for v in plan.get("values") or []}
        cur_norms.discard("")
        for norm in (rec.get("values") or []):
            if norm in cur_norms:
                continue
            frag = None
            for f in base.fragments(cat_id):
                if f.get("normalized") == norm:
                    frag = f
                    break
            if frag is None:
                continue
            src = str(frag.get("source") or "")
            sf = frag.get("source_file")
            if not sf and src.startswith("file:"):
                sf = src[5:]
            manual = (src in ("manual", "generated") or not sf) and                 src not in ("external_file", "imported")
            item = {"category_id": cat_id,
                    "category_name": (base.get_category(cat_id) or {}).get("name", ""),
                    "fragment_id": frag.get("id"),
                    "normalized": norm,
                    "text": frag.get("text") or (rec.get("texts") or {}).get(norm, norm),
                    "source": src, "source_file": sf or p.name,
                    "path": str(p),
                    "origin": "manual" if manual else "external_file"}
            key = (cat_id, frag.get("id"))
            if key in seen:
                continue
            seen.add(key)
            if manual:
                out["manual_kept"].append(item)
            else:
                out["deleted"].append(item)
    return out


def archive_fragment(base, cat_id, frag_id, reason="deleted_from_source"):
    """Мягко убрать фрагмент из активной базы: active=False, archived=True.
    Запись остаётся в phrases.jsonl — восстановима (ТЗ 12 разделы 6, 7)."""
    cat = base.get_category(cat_id)
    if not cat:
        return False
    frags = base.fragments(cat_id)
    found = False
    for f in frags:
        if f.get("id") == frag_id:
            f["active"] = False
            f["archived"] = True
            f["archive_reason"] = reason
            f["archived_at"] = now_iso()
            f["updated_at"] = now_iso()
            found = True
    if found:
        base._save_fragments(cat, frags)
    return found


def restore_fragment(base, cat_id, frag_id):
    """Вернуть архивный фрагмент в активные (ТЗ 12 разделы 12, 13)."""
    cat = base.get_category(cat_id)
    if not cat:
        return False
    frags = base.fragments(cat_id)
    found = False
    for f in frags:
        if f.get("id") == frag_id:
            f["active"] = True
            f["archived"] = False
            f.pop("archive_reason", None)
            f.pop("archived_at", None)
            f["updated_at"] = now_iso()
            found = True
    if found:
        base._save_fragments(cat, frags)
    return found


def apply_fragment_deletions(base, deletions):
    """Применить подтверждённые удаления фрагментов: только внешние записи
    (source=external_file/imported), ручные — пропускаются с предупреждением.
    Физически ничего не удаляется — только архивирование."""
    archived, skipped = [], []
    for item in deletions or []:
        src = str(item.get("source") or "")
        if item.get("origin") == "manual" or src in ("manual", "generated"):
            skipped.append(item)
            continue
        if archive_fragment(base, item.get("category_id"),
                            item.get("fragment_id")):
            archived.append(item)
        else:
            skipped.append(item)
    return {"archived": archived, "skipped": skipped,
            "count": len(archived)}


def scan_fragment_restores(base):
    """Фрагменты, вернувшиеся в файл фрагментов после архивирования:
    archived -> active (ТЗ 12 разделы 12, 13). Ничего не меняет."""
    out = []
    seen = set()
    bl = load_fragment_baseline(base)
    if bl.get("_corrupted"):
        return out
    for path_str, rec in (bl.get("files") or {}).items():
        if not isinstance(rec, dict):
            continue
        cat_id = rec.get("category_id")
        p = Path(str(path_str))
        if not cat_id or not p.exists() or not base.get_category(cat_id):
            continue
        plan = fragment_plan(base, cat_id, p)
        if not plan.get("ok"):
            continue
        cur = {normalize_fragment(v) for v in plan.get("values") or []}
        cur.discard("")
        for f in base.fragments(cat_id):
            if f.get("archived") and f.get("normalized") in cur:
                # возврат засчитывается только в тот файл, из которого
                # фрагмент был удалён (source_file), иначе чужой файл
                # категории (phrases.txt) ложно «восстанавливал» фрагмент
                sf = f.get("source_file")
                if sf and sf != p.name:
                    continue
                key = (cat_id, f.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                out.append({"category_id": cat_id,
                            "fragment_id": f.get("id"),
                            "normalized": f.get("normalized"),
                            "text": f.get("text"),
                            "path": str(p)})
    return out


def apply_fragment_restores(base, items):
    """Вернуть архивные фрагменты в активные (файл снова их содержит)."""
    restored = []
    for item in items or []:
        if restore_fragment(base, item.get("category_id"),
                            item.get("fragment_id")):
            restored.append(item)
    return {"restored": restored, "count": len(restored)}


def rebuild_fragment_baseline(base, apply_deletions=True):
    """Построить baseline базы по фактическому состоянию: файлы категорий,
    известные файлы фрагментов и все фрагменты (ТЗ 12 раздел 3).
    apply_deletions=False — удаления не подтверждены: прежние значения
    сохраняются в baseline, чтобы удаление не потерялось."""
    bl = load_fragment_baseline(base)
    prev_files = bl.get("files") or {}
    files = {}
    candidates = []
    for path_str, rec in prev_files.items():
        if isinstance(rec, dict) and rec.get("category_id"):
            candidates.append((str(path_str), rec.get("category_id")))
    for cat in base.categories():
        cdir = Path(cat.get("_dir") or base._cat_dir(cat))
        for name in ("phrases.txt", "phrases.csv"):
            p = cdir / name
            if p.exists():
                candidates.append((str(p), cat["id"]))
    seen = set()
    for path_str, cat_id in candidates:
        if path_str in seen:
            continue
        seen.add(path_str)
        p = Path(path_str)
        if not p.exists() or not base.get_category(cat_id):
            continue
        plan = fragment_plan(base, cat_id, p)
        if not plan.get("ok"):
            continue
        vals = list(plan.get("values") or [])
        norms, texts = [], {}
        for v in vals:
            n = normalize_fragment(v)
            if not n:
                continue
            norms.append(n)
            texts.setdefault(n, v)
        if not apply_deletions:
            prev_rec = prev_files.get(path_str) or {}
            for n in (prev_rec.get("values") or []):
                if n not in norms:
                    norms.append(n)
                    texts.setdefault(n, (prev_rec.get("texts") or {}).get(n, n))
        files[path_str] = {"category_id": cat_id, "source_file": p.name,
                           "path": path_str, "values": norms, "texts": texts,
                           "sha256": sha256_file(p), "updated_at": now_iso()}
    frags = {}
    for cat in base.categories():
        for f in base.fragments(cat["id"]):
            key = "%s/%s" % (cat["id"], f.get("normalized"))
            frags[key] = {"normalized": f.get("normalized"),
                          "category_id": cat["id"],
                          "text": f.get("text"),
                          "source": f.get("source", "manual"),
                          "source_file": f.get("source_file"),
                          "fragment_id": f.get("id"),
                          "status": "active" if f.get("active", True) else "archived"}
    data = {"version": SYNC_STATE_VERSION, "files": files,
            "fragments": frags, "updated_at": now_iso()}
    save_fragment_baseline(base, data)
    return data


# ---------------------------------------------------- идентификатор изменений

def change_set_id_for_source(rep):
    """Идентификатор набора изменений источника: sha256 от source_id,
    хешей новых/изменённых файлов и удалённых записей (ТЗ 12 раздел 14)."""
    parts = [str(rep.get("source_id") or "")]
    for rec in rep.get("new", []) or []:
        parts.append("+%s:%s" % (rec.get("relative_path") or rec.get("file"),
                                 rec.get("sha256") or rec.get("size")))
    for rec in rep.get("modified", []) or []:
        parts.append("~%s:%s" % (rec.get("relative_path") or rec.get("file"),
                                 rec.get("sha256") or rec.get("size")))
    for rec in rep.get("missing", []) or []:
        parts.append("-%s" % (rec.get("relative_path") or rec.get("file")))
    return hashlib.sha256("|".join(sorted(parts)).encode("utf-8")).hexdigest()[:32]


def change_set_id_fragments(frep):
    parts = []
    for fl in frep.get("files", []) or []:
        for v in (fl.get("plan", {}) or {}).get("new", []) or []:
            parts.append("+%s/%s" % (fl.get("category_id"),
                                     normalize_fragment(v)))
    for d in frep.get("deleted", []) or []:
        parts.append("-%s/%s" % (d.get("category_id"), d.get("normalized")))
    for d in frep.get("restored", []) or []:
        parts.append("^%s/%s" % (d.get("category_id"), d.get("normalized")))
    return hashlib.sha256("|".join(sorted(parts)).encode("utf-8")).hexdigest()[:32]


def change_set_id(report):
    """Единый идентификатор текущего набора изменений отчёта."""
    parts = []
    for sid, cid in sorted((report.get("change_set_ids") or {}).items()):
        parts.append("%s:%s" % (sid, cid))
    f = report.get("fragments", {}) or {}
    if f.get("new") or f.get("deleted") or f.get("restored"):
        parts.append("fragments:%s" % change_set_id_fragments(f))
    if not parts:
        return ""
    return hashlib.sha256("|".join(sorted(parts)).encode("utf-8")).hexdigest()[:32]


def change_set_applied(dataset, base, report):
    """True, если текущий набор изменений уже применён (baseline актуален).
    Уведомление показывать только если current != last_applied (ТЗ 12 разд. 14)."""
    if not report.get("has_changes"):
        return True
    for sid, cid in (report.get("change_set_ids") or {}).items():
        if dataset is None:
            continue
        rec = get_source_sync_state(dataset, sid)
        if rec.get("last_applied_change_set_id") != cid:
            return False
    f = report.get("fragments", {}) or {}
    if base is not None and (f.get("new") or f.get("deleted") or f.get("restored")):
        st = get_fragment_sync_state(base)
        if st.get("last_applied_change_set_id") !=                 (f.get("change_set_id") or change_set_id_fragments(f)):
            return False
    return True


def mark_report_applied(dataset, base, report, apply_deletions=True):
    """Отметить набор изменений как применённый (после успешной синхронизации)."""
    if dataset is not None:
        for sid, cid in (report.get("change_set_ids") or {}).items():
            update_source_sync_state(
                dataset, sid,
                last_applied_change_set_id=cid,
                pending_changes=False if apply_deletions else True,
                pending_deletions=False if apply_deletions else True,
                last_sync_at=now_iso(),
                sync_status="up_to_date" if apply_deletions else "pending")
    if base is not None:
        f = report.get("fragments", {}) or {}
        if f.get("new") or f.get("deleted") or f.get("restored"):
            update_fragment_sync_state(
                base,
                last_applied_change_set_id=(f.get("change_set_id")
                                            or change_set_id_fragments(f)),
                pending_changes=False if apply_deletions else True,
                last_sync_at=now_iso())
    return True


# ---------------------------------------------------- объекты изменений (diff)

def collect_sync_changes(rep):
    """Единый список изменений отчёта (ТЗ 12 раздел 8):
    added / modified / deleted / missing / duplicate / conflict."""
    out = []
    t = rep.get("texts", {}) or {}
    for s in t.get("sources", []) or []:
        sid = s.get("source_id")
        for rec in s.get("new", []) or []:
            out.append({"source_id": sid, "kind": "text", "action": "added",
                        "path": rec.get("path", ""),
                        "relative_path": rec.get("relative_path", ""),
                        "old_hash": "", "new_hash": rec.get("sha256", ""),
                        "old_value": "", "new_value": "",
                        "category_id": "", "fragment_id": "",
                        "severity": "info"})
        for rec in s.get("modified", []) or []:
            out.append({"source_id": sid, "kind": "text", "action": "modified",
                        "path": rec.get("path", ""),
                        "relative_path": rec.get("relative_path", ""),
                        "old_hash": rec.get("old_sha256", ""),
                        "new_hash": rec.get("sha256", ""),
                        "old_value": "", "new_value": "",
                        "category_id": "", "fragment_id": "",
                        "severity": "warning"})
        for rec in s.get("missing", []) or []:
            out.append({"source_id": sid, "kind": "text", "action": "deleted",
                        "path": rec.get("path", ""),
                        "relative_path": rec.get("relative_path", ""),
                        "old_hash": rec.get("sha256", ""), "new_hash": "",
                        "old_value": "", "new_value": "",
                        "category_id": "", "fragment_id": "",
                        "severity": "danger"})
    for d in t.get("duplicates", []) or []:
        out.append({"source_id": "", "kind": "text", "action": "duplicate",
                    "path": d.get("a_path", ""),
                    "relative_path": d.get("a", ""),
                    "old_hash": "", "new_hash": "",
                    "old_value": d.get("b", ""), "new_value": d.get("kind", ""),
                    "category_id": "", "fragment_id": "",
                    "severity": "warning"})
    f = rep.get("fragments", {}) or {}
    for fl in f.get("files", []) or []:
        for v in (fl.get("plan", {}) or {}).get("new", []) or []:
            out.append({"source_id": "", "kind": "fragment", "action": "added",
                        "path": fl.get("path", ""),
                        "relative_path": Path(str(fl.get("path", ""))).name,
                        "old_hash": "", "new_hash": "",
                        "old_value": "", "new_value": v,
                        "category_id": fl.get("category_id", ""),
                        "fragment_id": "", "severity": "info"})
    for d in f.get("deleted", []) or []:
        out.append({"source_id": "", "kind": "fragment", "action": "deleted",
                    "path": d.get("path", ""),
                    "relative_path": d.get("source_file", ""),
                    "old_hash": "", "new_hash": "",
                    "old_value": d.get("normalized", ""), "new_value": "",
                    "category_id": d.get("category_id", ""),
                    "fragment_id": d.get("fragment_id", ""),
                    "severity": "danger"})
    for d in f.get("manual_kept", []) or []:
        out.append({"source_id": "", "kind": "fragment", "action": "conflict",
                    "path": d.get("path", ""),
                    "relative_path": d.get("source_file", ""),
                    "old_hash": "", "new_hash": "",
                    "old_value": d.get("normalized", ""), "new_value": "",
                    "category_id": d.get("category_id", ""),
                    "fragment_id": d.get("fragment_id", ""),
                    "severity": "warning"})
    return out


# ---------------------------------------------------- индикатор синхронизации

def sync_status_info(src, scan=None, state=None):
    """Индикатор состояния синхронизации источника (ТЗ 12 раздел 16):
    🟢 Актуально / 🟡 Требуется синхронизация / 🟠 Найдены удаления /
    ⚪ Источник недоступен. Только зелёный — нет необработанных изменений."""
    state = state or {}
    code = "up_to_date"
    if not src.get("enabled", True):
        code = "disabled"
    elif scan is not None and not scan.get("available", True):
        code = "unavailable"
    elif state.get("pending_deletions"):
        code = "pending_deletions"
    elif scan is not None and (scan.get("new") or scan.get("modified")):
        code = "pending"
    elif scan is not None and scan.get("missing"):
        code = "deletions"
    st = dict(SYNC_STATUS[code])
    st["code"] = code
    counts = {"new": 0, "modified": 0, "deleted": 0}
    if scan:
        counts = {"new": len(scan.get("new", []) or []),
                  "modified": len(scan.get("modified", []) or []),
                  "deleted": len(scan.get("missing", []) or [])}
    st["counts"] = counts
    st["last_sync_at"] = state.get("last_sync_at", "")
    text = st["text"]
    if code == "up_to_date" and st["last_sync_at"]:
        text = "%s · Последняя синхронизация: %s" % (text, st["last_sync_at"])
    if code == "pending":
        text = "%s · Новых: %d · Изменённых: %d · Удалённых: %d" % (
            text, counts["new"], counts["modified"], counts["deleted"])
    if code == "deletions":
        text = "%s · Удалённых: %d" % (text, counts["deleted"])
    st["text"] = text
    return st


def source_sync_report(dataset, source_id):
    """Сканирование одного источника + индикатор синхронизации."""
    src = dataset.get_source(source_id) if dataset else None
    if src is None:
        return None, None
    rep = scan_text_source(dataset, source_id)
    state = get_source_sync_state(dataset, source_id)
    return rep, sync_status_info(src, rep, state)


# ============================================================================
# Задача 13.3: статусы произведений, пакетный разбор, навигация, статистика
# ============================================================================

# Хранимые статусы произведения (метаданные, отдельно от файла на диске).
STATUS_NOT_REVIEWED = "not_reviewed"
STATUS_IN_PROGRESS = "in_progress"
STATUS_REVIEWED = "reviewed"
STATUS_SKIPPED = "skipped"
STATUS_ARCHIVED = "archived"
REVIEW_STATUSES = (STATUS_NOT_REVIEWED, STATUS_IN_PROGRESS, STATUS_REVIEWED,
                   STATUS_SKIPPED, STATUS_ARCHIVED)

# Отображаемые статусы (очередь «На разбор» важнее сохранённого статуса).
STATUS_QUEUE = "queue"
STATUS_UNAVAILABLE = "unavailable"

STATUS_ICONS = {
    STATUS_NOT_REVIEWED: "⚪",
    STATUS_IN_PROGRESS: "🟡",
    STATUS_REVIEWED: "🟢",
    STATUS_QUEUE: "🔴",
    STATUS_SKIPPED: "🟠",
    STATUS_ARCHIVED: "⚫",
    STATUS_UNAVAILABLE: "⚠️",
}

STATUS_LABELS = {
    STATUS_NOT_REVIEWED: "Не просмотрен",
    STATUS_IN_PROGRESS: "Разбирался",
    STATUS_REVIEWED: "Разобран",
    STATUS_QUEUE: "На разбор",
    STATUS_SKIPPED: "Пропущен",
    STATUS_ARCHIVED: "В архиве",
    STATUS_UNAVAILABLE: "Источник недоступен",
}

STATUS_COLORS = {
    STATUS_NOT_REVIEWED: "#9E9E9E",
    STATUS_IN_PROGRESS: "#F9A825",
    STATUS_REVIEWED: "#2E7D32",
    STATUS_QUEUE: "#C62828",
    STATUS_SKIPPED: "#EF6C00",
    STATUS_ARCHIVED: "#616161",
    STATUS_UNAVAILABLE: "#8D6E63",
}


def status_label(status):
    """«🔴 На разбор» — иконка + текст (цвет не единственный носитель)."""
    st = status if status in STATUS_LABELS else STATUS_NOT_REVIEWED
    return "%s %s" % (STATUS_ICONS.get(st, "⚪"), STATUS_LABELS.get(st, st))


def load_statuses(path):
    """Хранилище статусов произведений: {"items": {имя: {status, ...}}}."""
    p = Path(path) if path else None
    if p is not None and p.exists():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                items = d.get("items")
                if isinstance(items, dict):
                    return {"items": {str(k): dict(v) for k, v in items.items()
                                      if isinstance(v, dict)}}
                # старый/плоский формат {имя: {...}}
                flat = {str(k): dict(v) for k, v in d.items()
                        if isinstance(v, dict) and k != "_meta"}
                if flat:
                    return {"items": flat}
        except Exception:
            pass
    return {"items": {}}


def save_statuses(path, data):
    """Атомарная запись хранилища статусов (чужие поля сохраняются)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data or {})
    payload.setdefault("items", {})
    payload["updated_at"] = now_iso()
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, p)
    return payload


def statuses_items(store):
    if isinstance(store, dict) and isinstance(store.get("items"), dict):
        return store["items"]
    if isinstance(store, dict):
        return store
    return {}


def get_product_status(name, store):
    rec = statuses_items(store).get(str(name or "")) or {}
    st = rec.get("status") if isinstance(rec, dict) else None
    return st if st in REVIEW_STATUSES else STATUS_NOT_REVIEWED


def set_product_status(name, store, status, **extra):
    """Установить статус произведению name (мутирует store, возвращает запись)."""
    if status not in REVIEW_STATUSES:
        status = STATUS_NOT_REVIEWED
    items = store.setdefault("items", {}) if isinstance(store, dict) else None
    if items is None:
        return {}
    rec = dict(items.get(str(name)) or {})
    rec["status"] = status
    rec["updated_at"] = now_iso()
    for k, v in (extra or {}).items():
        if v is not None:
            rec[k] = v
    items[str(name)] = rec
    return rec


def effective_status(name, verdict, store=None):
    """Отображаемый статус произведения.

    Текст в очереди «На разбор» (вердикт «на разбор») показывается красным
    независимо от наличия меток — сохранённый статус при этом не теряется.
    Иначе — сохранённый статус, а без него: «пропуск» → Пропущен,
    всё остальное → Не просмотрен."""
    vd = (verdict or "").strip().lower()
    if vd == "на разбор":
        return STATUS_QUEUE
    st = get_product_status(name, store)
    if st != STATUS_NOT_REVIEWED:
        return st
    if vd == "пропуск":
        return STATUS_SKIPPED
    return STATUS_NOT_REVIEWED


def effective_status_label(name, verdict, store=None):
    return status_label(effective_status(name, verdict, store))


def row_label(name, verdict, store=None, width=0):
    """Строка списка произведений: «🔴 На разбор      song_01.txt»."""
    head = effective_status_label(name, verdict, store)
    if width and len(head) < width:
        head = head + " " * (width - len(head))
    return "%s      %s" % (head, name) if not width else "%s %s" % (head, name)


def row_tooltip_text(item, store=None, labels=None):
    """Подробная подсказка строки списка произведений."""
    item = item or {}
    name = item.get("name") or ""
    verdict = item.get("verdict") or ""
    st = effective_status(name, verdict, store)
    labels = labels or {}
    marks = item.get("marks_count")
    auto = item.get("auto_matches")
    lines = [
        "Название: %s" % (item.get("title") or name or "—"),
        "Путь: %s" % (item.get("path") or "—"),
        "Статус: %s" % status_label(st),
        "Вердикт: %s" % (verdict or "—"),
        "Источник: %s" % (item.get("source_name") or "—"),
        "Меток: %s" % ("—" if marks is None else marks),
        "Последнее сохранение: %s" % (item.get("last_saved") or "—"),
        "Совпадений автоанализа: %s" % ("—" if auto is None else auto),
    ]
    return "\n".join(lines)


# --- фильтры пакетного разбора --------------------------------------------

BATCH_FILTER_ALL = "all"
BATCH_FILTER_REVIEW = "review"
BATCH_FILTER_AI = "ai"
BATCH_FILTER_HUMAN = "human"
BATCH_FILTER_NOT_REVIEWED = "not_reviewed"
BATCH_FILTER_MANUAL = "manual"
BATCH_FILTERS = (BATCH_FILTER_ALL, BATCH_FILTER_REVIEW, BATCH_FILTER_AI,
                 BATCH_FILTER_HUMAN, BATCH_FILTER_NOT_REVIEWED,
                 BATCH_FILTER_MANUAL)
BATCH_FILTER_LABELS = {
    BATCH_FILTER_ALL: "Все тексты",
    BATCH_FILTER_REVIEW: "Только «На разбор»",
    BATCH_FILTER_AI: "Только ИИ-тексты",
    BATCH_FILTER_HUMAN: "Только человеческие тексты",
    BATCH_FILTER_NOT_REVIEWED: "Только неразобранные",
    BATCH_FILTER_MANUAL: "Только с ручными метками",
}


def batch_filter_items(items, flt=BATCH_FILTER_ALL, store=None,
                       marked_names=None):
    """Отфильтровать произведения для пакетного разбора.

    items: [{"name", "path", "verdict", ...}]; marked_names — имена файлов с
    ручными метками; store — хранилище статусов (для «неразобранных»)."""
    marked = set(marked_names or [])
    out = []
    for it in (items or []):
        vd = (it.get("verdict") or "").strip()
        name = it.get("name") or ""
        if flt == BATCH_FILTER_REVIEW and vd != "на разбор":
            continue
        if flt == BATCH_FILTER_AI and vd != "ИИ":
            continue
        if flt == BATCH_FILTER_HUMAN and vd != "человек":
            continue
        if flt == BATCH_FILTER_NOT_REVIEWED:
            eff = effective_status(name, vd, store)
            if eff not in (STATUS_NOT_REVIEWED, STATUS_QUEUE):
                continue
        if flt == BATCH_FILTER_MANUAL and name not in marked:
            continue
        out.append(it)
    return out


class BatchNavigator:
    """Список выбранных произведений + текущий индекс (пакетный разбор)."""

    def __init__(self, items=None):
        self.items = list(items or [])
        self.index = 0

    def set_items(self, items, index=0):
        self.items = list(items or [])
        self.index = max(0, min(int(index or 0),
                                max(0, len(self.items) - 1)))
        return self

    def __len__(self):
        return len(self.items)

    def current(self):
        if 0 <= self.index < len(self.items):
            return self.items[self.index]
        return None

    def has_prev(self):
        return self.index > 0 and bool(self.items)

    def has_next(self):
        return 0 <= self.index < len(self.items) - 1

    def next(self):
        if self.has_next():
            self.index += 1
            return self.current()
        return None

    def prev(self):
        if self.has_prev():
            self.index -= 1
            return self.current()
        return None

    def position_text(self):
        if not self.items:
            return "Текст 0 из 0"
        return "Текст %d из %d" % (self.index + 1, len(self.items))

    def index_of(self, path_or_name):
        key = str(path_or_name)
        for i, it in enumerate(self.items):
            p = it.get("path")
            if p is not None and str(p) == key:
                return i
            if str(it.get("name") or "") == key:
                return i
        return -1


def collect_products(dataset=None, labeled_dirs=None):
    """Произведения для счётчиков и пакетного разбора.

    Источники: ВКЛЮЧЁННЫЕ источники активного датасета (dataset.texts()) и
    папки вердиктов станка (labeled_dirs: {вердикт: Path}). Отключённые
    источники не входят. Один и тот же файл (по resolved-пути) считается
    один раз, даже если подключён несколькими источниками."""
    out = []
    seen = set()

    def _key(p):
        try:
            return str(Path(p).resolve())
        except Exception:
            return str(p)

    if dataset is not None:
        try:
            texts = dataset.texts()
        except Exception:
            texts = []
        for t in texts:
            p = Path(t.get("path"))
            key = _key(p)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "name": t.get("file") or p.name,
                "path": p,
                "verdict": t.get("verdict") or "на разбор",
                "source_id": t.get("source_id"),
                "source_name": t.get("source_name") or "",
                "exists": p.exists(),
            })
    for verdict, d in (labeled_dirs or {}).items():
        try:
            d = Path(d)
        except Exception:
            continue
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.txt")):
            key = _key(p)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "name": p.name,
                "path": p,
                "verdict": verdict,
                "source_id": "labeled",
                "source_name": "База вердиктов",
                "exists": True,
            })
    return out


def product_stats(products, store=None):
    """Статистика произведений: всего, ИИ, человек, на разбор, разобрано,
    в процессе, архив, пропуск, не просмотрено, недоступно, возможные
    дубликаты (по хэшу нормализованного текста)."""
    st = {"total": 0, "ai": 0, "human": 0, "review": 0, "reviewed": 0,
          "in_progress": 0, "archive": 0, "skipped": 0, "not_reviewed": 0,
          "unavailable": 0, "duplicates": 0}
    hashes = {}
    for pr in (products or []):
        st["total"] += 1
        verdict = (pr.get("verdict") or "").strip()
        if verdict == "ИИ":
            st["ai"] += 1
        elif verdict == "человек":
            st["human"] += 1
        elif verdict == "на разбор":
            st["review"] += 1
        elif verdict == "пропуск":
            st["skipped"] += 1
        name = pr.get("name") or ""
        eff = effective_status(name, verdict, store)
        if eff == STATUS_REVIEWED:
            st["reviewed"] += 1
        elif eff == STATUS_IN_PROGRESS:
            st["in_progress"] += 1
        elif eff == STATUS_ARCHIVED:
            st["archive"] += 1
        elif eff == STATUS_NOT_REVIEWED:
            st["not_reviewed"] += 1
        p = pr.get("path")
        try:
            p = Path(p)
            if not p.exists():
                st["unavailable"] += 1
                continue
            h = DatasetStore._text_hash(p.read_text(encoding="utf-8-sig",
                                                    errors="replace"))
            if h in hashes:
                st["duplicates"] += 1
            else:
                hashes[h] = name
        except Exception:
            st["unavailable"] += 1
    return st


def product_stats_text(stats):
    """Текст блока «Статистика произведений» для вкладки «База»."""
    s = stats or {}
    return "\n".join([
        "Всего произведений: %d" % s.get("total", 0),
        "ИИ: %d" % s.get("ai", 0),
        "Человек: %d" % s.get("human", 0),
        "На разбор: %d" % s.get("review", 0),
        "Разобрано: %d" % s.get("reviewed", 0),
        "В процессе: %d" % s.get("in_progress", 0),
        "Архив: %d" % s.get("archive", 0),
        "Возможные дубликаты: %d" % s.get("duplicates", 0),
    ])


# ---------------------------------------------------------------- задача 14:
# полярность маркеров (positive / negative / neutral), веса категорий,
# статистика по полярностям, фильтры просмотра и оценка с положительными
# маркерами. Полярность хранится В МЕТАДАННЫХ категории и НИКОГДА не
# определяется по её отображаемому имени.

POLARITY_POSITIVE = "positive"
POLARITY_NEGATIVE = "negative"
POLARITY_NEUTRAL = "neutral"
POLARITIES = (POLARITY_POSITIVE, POLARITY_NEGATIVE, POLARITY_NEUTRAL)

POLARITY_ICONS = {
    POLARITY_POSITIVE: "\U0001F7E2",   # зелёный круг
    POLARITY_NEGATIVE: "\U0001F534",   # красный круг
    POLARITY_NEUTRAL: "\U0001F535",    # синий круг
}

POLARITY_LABELS = {
    POLARITY_POSITIVE: "Положительный",
    POLARITY_NEGATIVE: "Негативный",
    POLARITY_NEUTRAL: "Нейтральный",
}

POLARITY_GROUP_TITLES = {
    POLARITY_POSITIVE: "Положительные маркеры",
    POLARITY_NEGATIVE: "Негативные маркеры",
    POLARITY_NEUTRAL: "Нейтральные маркеры",
}

# цветовая гамма полярности (подсказка для темы/легенды; конкретная
# категория может иметь свой пользовательский цвет)
POLARITY_COLORS = {
    POLARITY_POSITIVE: "#2E7D32",
    POLARITY_NEGATIVE: "#C62828",
    POLARITY_NEUTRAL: "#1565C0",
}

MARKER_GROUP_POSITIVE = "positive"
MARKER_GROUP_NEGATIVE = "negative"
MARKER_GROUP_NEUTRAL = "neutral"
MARKER_GROUP_CUSTOM = "custom"
MARKER_GROUPS = (MARKER_GROUP_POSITIVE, MARKER_GROUP_NEGATIVE,
                 MARKER_GROUP_NEUTRAL, MARKER_GROUP_CUSTOM)

# рекомендуемые веса (кнопка «Восстановить рекомендуемые веса»)
DEFAULT_WEIGHT_BY_POLARITY = {
    POLARITY_POSITIVE: 1.0,
    POLARITY_NEGATIVE: 1.0,
    POLARITY_NEUTRAL: 0.0,
}

# предел вклада положительных маркеров в оценку (симметрично штрафу
# негативных: старый штраф ограничен 5 баллами)
MAX_POSITIVE_BOOST = 5.0

_POLARITY_ALIASES = {
    "positive": POLARITY_POSITIVE,
    "pos": POLARITY_POSITIVE,
    "plus": POLARITY_POSITIVE,
    "плюс": POLARITY_POSITIVE,
    "положительный": POLARITY_POSITIVE,
    "положительная": POLARITY_POSITIVE,
    "положительные": POLARITY_POSITIVE,
    "negative": POLARITY_NEGATIVE,
    "neg": POLARITY_NEGATIVE,
    "minus": POLARITY_NEGATIVE,
    "минус": POLARITY_NEGATIVE,
    "негативный": POLARITY_NEGATIVE,
    "негативная": POLARITY_NEGATIVE,
    "негативные": POLARITY_NEGATIVE,
    "neutral": POLARITY_NEUTRAL,
    "нейтральный": POLARITY_NEUTRAL,
    "нейтральная": POLARITY_NEUTRAL,
    "нейтральные": POLARITY_NEUTRAL,
}


def normalize_polarity(value, default=POLARITY_NEGATIVE):
    """Приводит значение полярности к одному из POLARITIES.

    Принимает английские и русские варианты («positive», «Положительный»…).
    Неизвестное/пустое значение -> default. Полярность НЕ выводится из
    названия категории — только из этого поля метаданных."""
    if value is None:
        return default
    s = str(value).strip().lower()
    if s in POLARITIES:
        return s
    return _POLARITY_ALIASES.get(s, default)


def cat_polarity(cat, default=POLARITY_NEGATIVE):
    """Полярность категории из МЕТАДАННЫХ (cat['polarity']).

    Старые категории без поля трактуются как negative (старая система
    штрафовала любые метки) — это и есть безопасная миграция без угадывания
    по имени. См. migrate_categories_polarity()."""
    if not isinstance(cat, dict):
        return default
    if cat.get("polarity") is not None:
        return normalize_polarity(cat.get("polarity"), default)
    # поле marker_group тоже может нести полярность (positive/negative/neutral)
    grp = str(cat.get("marker_group") or "").strip().lower()
    if grp in POLARITIES:
        return grp
    return default


def cat_marker_group(cat, default=None):
    """Логическая группа маркера (positive/negative/neutral/custom)."""
    if not isinstance(cat, dict):
        return default or MARKER_GROUP_NEGATIVE
    grp = str(cat.get("marker_group") or "").strip().lower()
    if grp in MARKER_GROUPS:
        return grp
    pol = cat_polarity(cat)
    return {POLARITY_POSITIVE: MARKER_GROUP_POSITIVE,
            POLARITY_NEGATIVE: MARKER_GROUP_NEGATIVE,
            POLARITY_NEUTRAL: MARKER_GROUP_NEUTRAL}.get(pol,
                                                         MARKER_GROUP_NEGATIVE)


def cat_weight(cat, default=None):
    """Вес категории в формуле оценки (настраивается, не зашит в код)."""
    if isinstance(cat, dict):
        w = cat.get("weight")
        if w is not None:
            try:
                return float(w)
            except (TypeError, ValueError):
                pass
    if default is not None:
        return float(default)
    return DEFAULT_WEIGHT_BY_POLARITY.get(cat_polarity(cat), 1.0)


def cat_enabled_for_score(cat):
    """Учитывается ли категория в формуле оценки (по умолчанию — да,
    кроме neutral, если вес не задан явно)."""
    if not isinstance(cat, dict):
        return True
    if cat.get("enabled_for_score") is None:
        return cat_polarity(cat) != POLARITY_NEUTRAL
    v = cat.get("enabled_for_score")
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "нет", "no", "")
    return bool(v)


def cat_active(cat):
    """Активна ли категория (мягкое удаление/архив — active=false)."""
    if not isinstance(cat, dict):
        return True
    v = cat.get("active")
    if v is None:
        return True
    if isinstance(v, str):
        return v.strip().lower() not in ("0", "false", "нет", "no", "")
    return bool(v)


def category_meta(cat):
    """Snapshot метаданных категории для отчёта: полярность, группа, вес,
    участие в оценке. Старые отчёты сохраняют этот снимок на момент
    создания — изменение типа категории не переписывает историю."""
    cat = cat if isinstance(cat, dict) else {}
    pol = cat_polarity(cat)
    return {
        "id": str(cat.get("id") or ""),
        "name": cat.get("name") or "?",
        "color": cat.get("color") or "#888888",
        "polarity": pol,
        "marker_group": cat_marker_group(cat),
        "weight": cat_weight(cat),
        "enabled_for_score": cat_enabled_for_score(cat),
        "active": cat_active(cat),
    }


def migrate_categories_polarity(cats, default=POLARITY_NEGATIVE):
    """Безопасная миграция категорий без полярности.

    Старые категории без `polarity` получают `default` (negative — так
    работала прежняя формула: любая метка штрафовала) и `marker_group`.
    Результат ФИКСИРУЕТСЯ в данных (а не угадывается по названию при каждом
    чтении). Возвращает (cats, changed_names) — исходный список не
    мутируется."""
    out = []
    changed = []
    for c in (cats or []):
        if not isinstance(c, dict):
            out.append(c)
            continue
        c2 = dict(c)
        if not c2.get("polarity"):
            c2["polarity"] = normalize_polarity(default, POLARITY_NEGATIVE)
            if not c2.get("marker_group"):
                c2["marker_group"] = cat_marker_group(c2)
            changed.append(str(c2.get("name") or ""))
        out.append(c2)
    return out, changed


def polarity_stats(fragments, cats=None):
    """Статистика по полярностям: positive / negative / neutral.

    fragments — список фрагментов отчёта (review_facts['fragments']):
    {text, start, end, category_ids, polarity, categories...}.
    Считаем: уникальные фрагменты (по нормализованному тексту), вхождения
    (все связи фрагмент-категория), категории (уникальные id).
    Мультикатегорийный фрагмент учитывается в детальной статистике в обеих
    полярностях, но физически остаётся ОДНИМ фрагментом."""
    out = {}
    for pol in POLARITIES:
        out[pol] = {"unique": 0, "occurrences": 0, "categories": 0,
                    "category_ids": []}
    seen_unique = {pol: set() for pol in POLARITIES}
    for fr in (fragments or []):
        pols = fr.get("polarities")
        if pols is None:
            pol = fr.get("polarity")
            pols = [normalize_polarity(pol)] if pol else []
        pols = [normalize_polarity(p) for p in (pols or [])]
        if not pols:
            continue
        key = normalize_fragment(fr.get("text") or "")
        for pol in pols:
            rec = out[pol]
            rec["occurrences"] += 1
            if key not in seen_unique[pol]:
                seen_unique[pol].add(key)
                rec["unique"] += 1
            for cid in (fr.get("category_ids") or []):
                if cid and cid not in rec["category_ids"]:
                    rec["category_ids"].append(cid)
    for pol in POLARITIES:
        out[pol]["categories"] = len(out[pol]["category_ids"])
    return out


def polarity_stats_text(stats):
    """Текстовый блок статистики по полярностям для отчёта/окна статистики."""
    st = stats or {}
    lines = []
    for pol in (POLARITY_POSITIVE, POLARITY_NEGATIVE, POLARITY_NEUTRAL):
        rec = st.get(pol) or {}
        lines.append("%s %s: %d" % (
            POLARITY_ICONS.get(pol, ""), POLARITY_GROUP_TITLES[pol],
            int(rec.get("unique", 0))))
    total = sum(int((st.get(p) or {}).get("unique", 0)) for p in POLARITIES)
    lines.append("Всего отмеченных фрагментов: %d" % total)
    return "\n".join(lines)


def polarity_stats_detail_text(stats):
    """Детальная статистика: уникальные фрагменты, вхождения, категории."""
    st = stats or {}
    lines = []
    for pol in (POLARITY_POSITIVE, POLARITY_NEGATIVE, POLARITY_NEUTRAL):
        rec = st.get(pol) or {}
        lines.append("%s %s:" % (POLARITY_ICONS.get(pol, ""),
                                 POLARITY_GROUP_TITLES[pol]))
        lines.append("    %d уникальных фрагментов" % int(rec.get("unique", 0)))
        lines.append("    %d вхождений" % int(rec.get("occurrences", 0)))
        lines.append("    %d категорий" % int(rec.get("categories", 0)))
    return "\n".join(lines)


# --- фильтры просмотра разметки (задача 14) -----------------------------

VIEW_FILTER_ALL = "all"
VIEW_FILTER_POSITIVE = "positive"
VIEW_FILTER_NEGATIVE = "negative"
VIEW_FILTER_NEUTRAL = "neutral"
VIEW_FILTER_CATEGORY = "category"
VIEW_FILTER_MULTI = "multi"
VIEW_FILTER_AUTO = "auto"
VIEW_FILTER_MANUAL = "manual"

VIEW_FILTERS = (VIEW_FILTER_ALL, VIEW_FILTER_POSITIVE, VIEW_FILTER_NEGATIVE,
                VIEW_FILTER_NEUTRAL, VIEW_FILTER_CATEGORY, VIEW_FILTER_MULTI,
                VIEW_FILTER_AUTO, VIEW_FILTER_MANUAL)

VIEW_FILTER_LABELS = {
    VIEW_FILTER_ALL: "Все маркеры",
    VIEW_FILTER_POSITIVE: "Только положительные",
    VIEW_FILTER_NEGATIVE: "Только негативные",
    VIEW_FILTER_NEUTRAL: "Только нейтральные",
    VIEW_FILTER_CATEGORY: "Только выбранная категория",
    VIEW_FILTER_MULTI: "Только мультикатегорийные фрагменты",
    VIEW_FILTER_AUTO: "Только авторазметка",
    VIEW_FILTER_MANUAL: "Только ручная разметка",
}

VIEW_MODE_ALL = "all"
VIEW_MODE_SELECTED = "selected"
VIEW_MODE_DIM = "dim"
VIEW_MODE_OUTLINE = "outline"
VIEW_MODE_NONE = "none"

VIEW_MODES = (VIEW_MODE_ALL, VIEW_MODE_SELECTED, VIEW_MODE_DIM,
              VIEW_MODE_OUTLINE, VIEW_MODE_NONE)

VIEW_MODE_LABELS = {
    VIEW_MODE_ALL: "Все окраски",
    VIEW_MODE_SELECTED: "Только выбранные",
    VIEW_MODE_DIM: "Приглушить остальные",
    VIEW_MODE_OUTLINE: "Только контуры",
    VIEW_MODE_NONE: "Без подсветки",
}


def fragment_matches_filter(fragment, flt=None, cats=None):
    """Подходит ли фрагмент под фильтр просмотра.

    flt — словарь:
      mode: all|positive|negative|neutral|category|multi|auto|manual
      category_ids: список стабильных ID категорий (для mode=category)
      polarities: список полярностей (несколько категорий/групп)
    Фильтрация идёт ТОЛЬКО по category_id / polarity / marker_group /
    source — НЕ по отображаемому имени категории (переименование не ломает
    фильтр)."""
    flt = flt or {}
    mode = str(flt.get("mode") or VIEW_FILTER_ALL).strip().lower()
    if mode in ("", VIEW_FILTER_ALL):
        return True
    pols = [normalize_polarity(p) for p in (flt.get("polarities") or [])]
    cat_ids = [str(x) for x in (flt.get("category_ids") or []) if x]
    f_pols = fragment.get("polarities")
    if f_pols is None:
        p = fragment.get("polarity")
        f_pols = [normalize_polarity(p)] if p else []
    f_pols = [normalize_polarity(p) for p in f_pols]
    f_ids = [str(x) for x in (fragment.get("category_ids") or []) if x]
    if mode == VIEW_FILTER_POSITIVE:
        return POLARITY_POSITIVE in f_pols
    if mode == VIEW_FILTER_NEGATIVE:
        return POLARITY_NEGATIVE in f_pols
    if mode == VIEW_FILTER_NEUTRAL:
        return POLARITY_NEUTRAL in f_pols
    if mode == VIEW_FILTER_MULTI:
        return bool(fragment.get("multi")) or len(f_ids) > 1
    if mode == VIEW_FILTER_AUTO:
        return str(fragment.get("source") or "") == "auto"
    if mode == VIEW_FILTER_MANUAL:
        return str(fragment.get("source") or "manual") != "auto"
    if mode == VIEW_FILTER_CATEGORY:
        if cat_ids:
            return any(cid in f_ids for cid in cat_ids)
        if pols:
            return any(p in f_pols for p in pols)
        return True
    if pols and any(p in f_pols for p in pols):
        return True
    if cat_ids and any(cid in f_ids for cid in cat_ids):
        return True
    return not (pols or cat_ids)


def filter_fragments(fragments, flt=None, cats=None):
    """Отфильтрованный список фрагментов (исходный список не меняется)."""
    return [fr for fr in (fragments or [])
            if fragment_matches_filter(fr, flt, cats)]


def filter_stats_text(fragments, flt=None, cats=None):
    """Легенда текущего просмотра: «Текущий просмотр: …» + категории с
    количеством. Пустой результат — понятное сообщение."""
    flt = flt or {}
    mode = str(flt.get("mode") or VIEW_FILTER_ALL).strip().lower()
    chosen = filter_fragments(fragments, flt, cats)
    if not chosen:
        return ("Для выбранного фильтра фрагменты не найдены.\n"
                "Разметка текста не изменена.")
    names = {}
    for fr in chosen:
        for nm in (fr.get("category_names") or []):
            names[nm] = names.get(nm, 0) + 1
    if mode in VIEW_FILTER_LABELS:
        title = VIEW_FILTER_LABELS[mode]
    elif flt.get("category_ids"):
        title = ", ".join(flt["category_ids"])
    else:
        title = "Все маркеры"
    lines = ["Текущий просмотр: %s" % title, ""]
    for nm, cnt in sorted(names.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append("%s — %d" % (nm, cnt))
    return "\n".join(lines)


def matches_list_text(fragments, flt=None, cats=None):
    """Список совпадений для окна «Показать список совпадений»."""
    chosen = filter_fragments(fragments, flt, cats)
    if not chosen:
        return ["Для выбранного фильтра фрагменты не найдены.",
                "Разметка текста не изменена."]
    out = []
    for n, fr in enumerate(chosen, start=1):
        out.append("%d. «%s»" % (n, fr.get("text") or ""))
        out.append("   Категории: %s" % ", ".join(
            fr.get("category_names") or ["?"]))
        pols = fr.get("polarities") or []
        if pols:
            out.append("   Типы: %s" % ", ".join(
                POLARITY_LABELS.get(normalize_polarity(p), p) for p in pols))
        out.append("   Источник: %s" % (
            "Автоанализ" if str(fr.get("source") or "") == "auto"
            else "Ручная разметка"))
        out.append("   Позиция: %s–%s" % (fr.get("start", 0), fr.get("end", 0)))
    return out


# --- формула оценки с положительными маркерами --------------------------

def score_components(facts):
    """Составные части оценки (задача 14).

    Возвращает словарь:
      base_score         — 10 (исходная база шкалы 1..10);
      negative_score     — штраф за негативные маркеры (min 5);
      positive_score     — надбавка за положительные (min MAX_POSITIVE_BOOST);
      neutral_adjustment — 0 (нейтральные маркеры на оценку не влияют);
      repeat_penalty     — штраф за повторы словоформ (как в старой формуле);
      density_*          — взвешенная плотность на 100 слов;
      raw                — итог до округления.

    ОБРАТНАЯ СОВМЕСТИМОСТЬ: если положительных маркеров нет и все веса
    равны 1.0, результат совпадает со старой формулой
        10 − min(5, 0.5×метки_на_100_слов) − min(3, 10×доля_повторов)."""
    words = float((facts or {}).get("words") or 0)
    comp = {
        "base_score": 10.0,
        "negative_score": 0.0,
        "positive_score": 0.0,
        "neutral_adjustment": 0.0,
        "repeat_penalty": 0.0,
        "density_negative": 0.0,
        "density_positive": 0.0,
        "raw": None,
        "weights": {},
    }
    if words <= 0:
        return comp
    neg = pos = 0.0
    all_unit_weights = True
    for c in ((facts or {}).get("cats") or []):
        pol = normalize_polarity(c.get("polarity"))
        if not c.get("enabled_for_score", True):
            continue
        w = float(c.get("weight", DEFAULT_WEIGHT_BY_POLARITY.get(pol, 1.0)))
        if abs(w - 1.0) > 1e-9:
            all_unit_weights = False
        # количество: слова категории (как в старой формуле), иначе фрагменты
        n = c.get("word_count")
        if n is None:
            n = c.get("count", 0)
        if pol == POLARITY_POSITIVE:
            pos += abs(w) * float(n)
            comp["weights"][c.get("id") or c.get("name") or "?"] = {
                "polarity": pol, "weight": w,
                "count": int(c.get("count", 0)),
                "contribution": abs(w) * float(n),
            }
        elif pol == POLARITY_NEGATIVE:
            neg += abs(w) * float(n)
            comp["weights"][c.get("id") or c.get("name") or "?"] = {
                "polarity": pol, "weight": w,
                "count": int(c.get("count", 0)),
                "contribution": -abs(w) * float(n),
            }
    # ОБРАТНАЯ СОВМЕСТИМОСТЬ: при весах 1.0 и только негативных метках
    # штраф считается ровно как в старой формуле — по marks_total (число
    # отмеченных слов, а не пар слово-категория).
    marks_total = float((facts or {}).get("marks_total") or 0)
    if all_unit_weights and pos == 0.0 and marks_total and neg > marks_total:
        neg = marks_total
    comp["density_negative"] = neg / words * 100.0
    comp["density_positive"] = pos / words * 100.0
    comp["negative_score"] = min(5.0, 0.5 * comp["density_negative"])
    comp["positive_score"] = min(MAX_POSITIVE_BOOST,
                                 0.5 * comp["density_positive"])
    uniq = float((facts or {}).get("uniq") or 0)
    repeat_share = (words - uniq) / words
    comp["repeat_penalty"] = min(3.0, 10.0 * repeat_share)
    comp["raw"] = (comp["base_score"] + comp["positive_score"]
                   - comp["negative_score"] - comp["repeat_penalty"]
                   + comp["neutral_adjustment"])
    return comp


def review_score(facts, min_words=20):
    """Оценка 1..10 по формуле с положительными маркерами (задача 14).

    score = 10 + positive_score − negative_score − repeat_penalty;
    positive_score = min(5, 0.5 × взвешенная плотность положительных);
    negative_score = min(5, 0.5 × взвешенная плотность негативных);
    repeat_penalty = min(3, 10 × доля повторов) — как в старой формуле.

    Без положительных маркеров и с весом 1.0 результат совпадает со старой
    формулой. Объём меньше min_words слов — оценка не выводится (None)."""
    if not facts or facts.get("words", 0) < min_words:
        return None
    comp = score_components(facts)
    if comp["raw"] is None:
        return None
    return max(1, min(10, int(round(comp["raw"]))))
