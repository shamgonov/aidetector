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
import re
import shutil
import sqlite3
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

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


def find_matches(text, needle_norm, word_boundary=True):
    """Совпадения нормализованного фрагмента в тексте.

    needle_norm — уже нормализованная фраза/слово. Возвращает список
    (start, end) в координатах ИСХОДНОГО текста (непересекающиеся).

    Однословный фрагмент ищется в обычном нормализованном виде (пунктуация
    сохраняется); при word_boundary=True слово совпадает только целиком
    (не внутри другого слова: «бетон» не найдётся в «бетончик»).
    Фраза из нескольких слов ищется в компактном виде (пунктуация между
    словами не мешает), но подсветка накрывает точные символы оригинала."""
    if not needle_norm:
        return []
    phrase = " " in needle_norm.strip()
    if phrase:
        norm, pos = build_norm_map(text, compact=True)
        needle = compact_form(needle_norm)
        boundary = True  # границы фразы — тоже по буквам/цифрам
    else:
        norm, pos = build_norm_map(text, compact=False)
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
        return self.cats_dir / (cat.get("slug") or slugify(cat.get("name", "")))

    def categories(self, include_archived=True):
        """Все категории базы. Источник истины — category.json внутри папки
        (имя папки может быть изменено вручную — ID из JSON важнее)."""
        out = []
        if not self.cats_dir.exists():
            return out
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir():
                continue
            cj = p / "category.json"
            if cj.exists():
                cat = _read_json(cj, {})
                if not cat:
                    continue
                cat.setdefault("id", p.name)
                cat["slug"] = cat.get("slug") or p.name
                cat["_dir"] = str(p)
            else:
                # папка без category.json — не удаляем, помечаем как нераспознанную
                cat = {"id": p.name, "name": p.name, "slug": p.name,
                       "color": "#CCCCCC", "active": True, "archived": False,
                       "unrecognized": True, "_dir": str(p)}
            if not include_archived and cat.get("archived"):
                continue
            out.append(cat)
        return out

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
        d = self._cat_dir(cat)
        d.mkdir(parents=True, exist_ok=True)
        data = {k: v for k, v in cat.items() if not k.startswith("_")}
        data["updated_at"] = now_iso()
        (d / "category.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        return d

    def add_category(self, name, color="#CCCCCC", cat_id=None,
                     description="", slug=None):
        """Создать категорию со стабильным ID. Дедуп по нормализованному
        имени (включая архивные): повтор — возвращает существующую."""
        name = str(name or "").strip()
        if not name:
            raise ValueError("пустое имя категории")
        exist = self.find_category_by_name(name)
        if exist:
            return exist
        cat = {"id": cat_id or new_id("cat"),
               "name": name,
               "slug": slug or slugify(name),
               "color": color,
               "description": description,
               "active": True,
               "archived": False,
               "created_at": now_iso(),
               "updated_at": now_iso()}
        # конфликт slug — добавляем суффикс, существующую папку не трогаем
        d = self._cat_dir(cat)
        n = 2
        while d.exists():
            cat["slug"] = "%s-%d" % (cat["slug"], n)
            d = self._cat_dir(cat)
            n += 1
        self._write_category(cat)
        (d / "phrases.jsonl").touch(exist_ok=True)
        (d / "phrases.txt").write_text("", encoding="utf-8")
        return cat

    def rename_category(self, cat_id, new_name):
        """Переименование через программу: имя в category.json, папка
        переименовывается в новый slug (конфликт — суффикс, перезапись
        запрещена). ID и фрагменты сохраняются."""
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
        cat["name"] = new_name
        cat["slug"] = slugify(new_name, prefix=cat.get("id", "cat").split("-")[0])
        new_dir = self._cat_dir(cat)
        n = 2
        while new_dir.exists() and new_dir != old_dir:
            cat["slug"] = "%s-%d" % (cat["slug"], n)
            new_dir = self._cat_dir(cat)
            n += 1
        if old_dir.exists() and old_dir != new_dir:
            old_dir.rename(new_dir)
        self._write_category(cat)
        return cat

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

    def sync_from_disk(self, import_drops=True):
        """Обновление после внешних изменений: переименование папок на диске,
        новые category.json, drop-файлы (*.txt кроме phrases.txt) в папках
        категорий. Нераспознанные папки НЕ удаляются — помечаются и
        возвращаются в отчёте."""
        report = {"renamed": 0, "imported": 0, "unrecognized": []}
        if not self.cats_dir.exists():
            return report
        for p in sorted(self.cats_dir.iterdir()):
            if not p.is_dir():
                continue
            cj = p / "category.json"
            if cj.exists():
                cat = _read_json(cj, {})
                slug = cat.get("slug")
                if slug and p.name != slug:
                    # папку могли переименовать вручную: ID из category.json
                    # важнее имени папки; приводим имя папки к slug
                    target = self.cats_dir / slug
                    if not target.exists():
                        try:
                            p.rename(target)
                            report["renamed"] += 1
                        except Exception:
                            report["unrecognized"].append(p.name)
                if import_drops:
                    report["imported"] += self._import_drops(cat, p)
            else:
                report["unrecognized"].append(p.name)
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
        out = []
        if not pj.exists():
            return out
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
        return out

    def _save_fragments(self, cat, frags):
        pj, pt = self._frag_files(cat)
        pj.parent.mkdir(parents=True, exist_ok=True)
        pj.write_text("".join(json.dumps(f, ensure_ascii=False) + "\n"
                              for f in frags), encoding="utf-8")
        # человекочитаемая копия: один фрагмент в строку
        pt.write_text("\n".join(f.get("text", "") for f in frags) + ("\n" if frags else ""),
                      encoding="utf-8")

    def add_fragment(self, cat_id, text, kind=None, source="manual",
                     note="", aliases=None, force=False):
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
        rec = {"id": new_id("frag"),
               "category_id": cat_id,
               "category_name": (self.get_category(cat_id) or {}).get("name", ""),
               "text": text,
               "normalized": norm,
               "kind": kind,
               "aliases": [str(a).strip() for a in (aliases or []) if str(a).strip()],
               "source": source,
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

    def find_fragment_anywhere(self, text):
        """Ищет фрагмент по нормализованному тексту (и алиасам) во ВСЕХ
        категориях, включая архивные. Возвращает список пар (категория,
        фрагмент) — по нему видно, в каких категориях фрагмент уже есть."""
        norm = normalize_fragment(text)
        out = []
        if not norm:
            return out
        for cat in self.categories(include_archived=True):
            for f in self.fragments(cat["id"]):
                if f.get("normalized") == norm or any(
                        normalize_fragment(a) == norm
                        for a in (f.get("aliases") or [])):
                    out.append((cat, f))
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
        for src in self.sources():
            if want is not None and src.get("id") not in want:
                continue
            if want is None and not include_disabled \
                    and not src.get("enabled", True):
                continue
            out.extend(self._source_texts(src, labels))
        return out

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

    def index_records(self):
        out = []
        if not self.index_file.exists():
            return out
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
        return out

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
        return {"records": len(records), "texts": len(texts)}

    def _usage_index(self, source_ids=None):
        """(usage_map, works_map) по индексу: usage — словарь fragment_id ->
        статистика (ТЗ раздел 5); works — fragment_id -> множество
        произведений (source_id, file_path)."""
        usage = {}
        works = {}
        want = set(source_ids) if source_ids else None
        enabled = self._enabled_source_ids()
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
        for (s, e) in find_matches(text, needle):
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