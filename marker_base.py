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

    def active_fragments(self):
        """Все активные фрагменты всех активных категорий."""
        out = []
        for cat in self.categories(include_archived=False):
            if cat.get("active", True) and not cat.get("archived"):
                for f in self.fragments(cat["id"]):
                    if f.get("active", True):
                        out.append((cat, f))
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

    def texts(self):
        """Список произведений: [{"path": Path, "verdict": str, "rel": str}]."""
        out = []
        labels = self._labels_map()
        link = self.meta.get("link_path")
        ext = self.meta.get("external_path")
        if link:
            root = Path(link)
            if root.exists():
                seen = set()
                for folder, verdict in FOLDER_VERDICT.items():
                    d = root / folder
                    if not d.is_dir():
                        continue
                    for p in sorted(d.glob("*.txt")):
                        key = str(p.resolve())
                        if key in seen:  # легаси- и текущая папки — без двойного счёта
                            continue
                        seen.add(key)
                        out.append({"path": p, "verdict": verdict,
                                    "rel": str(p)})
        elif ext:
            root = Path(ext)
            if root.exists():
                for p in sorted(root.rglob("*.txt")):
                    vd = labels.get(p.name)
                    if not vd:
                        vd = FOLDER_VERDICT.get(p.parent.name, "на разбор")
                    out.append({"path": p, "verdict": vd,
                                "rel": str(p.relative_to(root))})
        else:
            tdir = self.root_dir / "texts"
            if tdir.exists():
                for sub, verdict in DATASET_TEXT_DIRS.items():
                    d = tdir / sub
                    if d.is_dir():
                        for p in sorted(d.glob("*.txt")):
                            vd = labels.get(p.name, verdict)
                            out.append({"path": p, "verdict": vd,
                                        "rel": "texts/%s/%s" % (sub, p.name)})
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
        """Индекс устарел, если есть текст новее индекса или состав базы
        изменился после последней сборки."""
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

    def build_index(self, base, build_sqlite=True):
        """Полная пересборка индекса вхождений фрагментов в тексты датасета.
        Формат записи (ТЗ):
        {"fragment_id", "dataset_id", "file", "verdict", "count",
         "matches": [{"start", "end", "text"}]}
        """
        self.index_file.parent.mkdir(parents=True, exist_ok=True)
        frags = base.active_fragments()
        records = []
        for t in self.texts():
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
                    "dataset_id": self.meta.get("id", self.root_dir.name),
                    "file": t["path"].name,
                    "file_path": str(t["path"]),
                    "verdict": t["verdict"],
                    "count": len(hits),
                    "matches": [{"start": s, "end": e,
                                 "text": text[s:e]} for s, e in hits],
                })
        with self.index_file.open("w", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        (self.root_dir / "index" / "index_meta.json").write_text(
            json.dumps({"built_at": now_iso(),
                        "base_signature": self._base_signature(base),
                        "records": len(records)}, ensure_ascii=False),
            encoding="utf-8")
        if build_sqlite:
            try:
                build_sqlite_index(self.index_file, self.sqlite_file)
            except Exception:
                pass  # sqlite — производный кэш, его отсутствие не критично
        return {"records": len(records), "texts": len(self.texts())}

    def fragment_stats(self, base, frag_id):
        """Статистика использования фрагмента: total, works_count,
        by_verdict, список произведений."""
        stats = {"fragment_id": frag_id, "total": 0, "works_count": 0,
                 "by_verdict": {v: 0 for v in VERDICTS}, "works": []}
        for r in self.index_records():
            if r.get("fragment_id") != frag_id:
                continue
            cnt = int(r.get("count") or 0)
            stats["total"] += cnt
            stats["works_count"] += 1
            vd = r.get("verdict")
            if vd in stats["by_verdict"]:
                stats["by_verdict"][vd] += cnt
            stats["works"].append({"file": r.get("file"),
                                   "file_path": r.get("file_path"),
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