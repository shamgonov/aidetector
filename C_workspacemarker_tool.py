# -*- coding: utf-8 -*-
"""Станок разметки — детектор ИИ-песен.
Локальный инструмент: фасовка целых текстов + закраска фраз/рифм в библиотеку.
"""
import csv
import datetime
import json
import os
import re
import shutil
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog, colorchooser

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
CORPUS_DIR = os.path.join(DATA_DIR, "corpus", "singme")
MARKERS_DIR = os.path.join(DATA_DIR, "markers")
LABELED_DIR = os.path.join(DATA_DIR, "labeled")
LABELS_CSV = os.path.join(DATA_DIR, "labels.csv")
REPORTS_DIR = os.path.join(DATA_DIR, "reports")
CATS_FILE = os.path.join(MARKERS_DIR, "categories.json")
LIB_FILE = os.path.join(MARKERS_DIR, "library.json")

PRESET_CATS = [
    {"slug": "cliche",       "name": "Клише",        "color": "#fff176"},
    {"slug": "ai_marker",    "name": "ИИ-маркер",    "color": "#ef5350"},
    {"slug": "moveton",      "name": "Моветон",      "color": "#ffa726"},
    {"slug": "dumb_rhyme",   "name": "Тупая рифма",  "color": "#4dd0e1"},
    {"slug": "line_break",   "name": "Сбой строки",  "color": "#42a5f5"},
    {"slug": "stanza_square","name": "Квадрат",      "color": "#ab47bc"},
]

VERDICTS = [
    ("ai",     "1 ИИ"),
    ("human",  "2 человек"),
    ("sporno", "3 спорно"),
    ("skip",   "4 пропуск"),
]
VERDICT_FOLDERS = {"ai": "ai", "human": "human", "sporno": "sporno"}


def ensure_dirs():
    for d in (DATA_DIR, CORPUS_DIR, MARKERS_DIR, LABELED_DIR, REPORTS_DIR):
        os.makedirs(d, exist_ok=True)


def norm(s):
    return re.sub(r"\s+", " ", s or "").strip().lower()


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def load_counts():
    c = {"human": 0, "ai": 0, "sporno": 0, "skip": 0}
    try:
        with open(LABELS_CSV, "r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                v = (row.get("verdict") or "").strip()
                if v in c:
                    c[v] += 1
    except Exception:
        pass
    return c


def sanitize_cats(raw):
    """Чистит список категорий: битые цвета -> заводские, дубликаты (по slug и по имени) -> удаляются."""
    out = []
    seen_slugs = set()
    seen_names = set()
    for c in (raw if isinstance(raw, list) else []):
        if not isinstance(c, dict):
            continue
        name = (c.get("name") or "").strip()
        if not name:
            continue
        color = c.get("color")
        if not (isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color or "")):
            color = None
        slug = (c.get("slug") or "").strip() or ("cat_" + re.sub(r"[^a-zа-я0-9]+", "_", norm(name)).strip("_"))
        key_slug = slug
        key_name = norm(name)
        if key_slug in seen_slugs or key_name in seen_names:
            continue  # дубликат — пропускаем
        if not color:
            # восстанавливаем заводской цвет по имени, иначе — нейтральный
            for p in PRESET_CATS:
                if p["name"] == name:
                    color = p["color"]
                    break
            if not color:
                color = "#90a4ae"
        out.append({"slug": slug, "name": name, "color": color})
        seen_slugs.add(key_slug)
        seen_names.add(key_name)
    return out



class App:
    def __init__(self):
        ensure_dirs()
        self.root = tk.Tk()
        self.root.title("Станок разметки — детектор ИИ-песен")
        self.root.geometry("1250x780")

        raw_cats = load_json(CATS_FILE, None)
        self.cats = sanitize_cats(raw_cats)
        if not self.cats:
            self.cats = [dict(c) for c in PRESET_CATS]
        if self.cats != raw_cats:
            save_json(CATS_FILE, self.cats)  # оздоровленный файл: дубликаты убраны

        self.lib = load_json(LIB_FILE, [])

        self.files = sorted(
            f for f in os.listdir(CORPUS_DIR)
            if f.lower().endswith(".txt") and os.path.getsize(os.path.join(CORPUS_DIR, f)) > 0
        )
        self.done = set()
        try:
            with open(LABELS_CSV, "r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    self.done.add((row.get("file") or "").strip())
        except Exception:
            pass
        self.queue = [f for f in self.files if f not in self.done]
        self.pos = 0
        self.cur_name = None
        self.cur_text = ""
        self.marks = []
        self.pairs = []
        self.pair_mode = None      # None | "first" | "second"
        self.pair_first = None
        self.cur_cat = self.cats[0]["slug"] if self.cats else None
        self.flash_jobs = []
        self.report_items = []

        self.status = tk.StringVar()
        self.alpha_var = tk.DoubleVar(value=1.0)
        self.top_var = tk.BooleanVar(value=True)

        self._build()
        if self.queue:
            self._load_file(0)
        else:
            self.text.insert("1.0", "Корпус разобран — в очереди пусто.\n"
                                    "Положите новые .txt в data\\corpus\\singme и перезапустите станок.")
            self._set_status("всё размечено")

    # ---------- каркас ----------

    def _build(self):
        top = tk.Frame(self.root)
        top.pack(fill="x", padx=6, pady=4)

        tk.Checkbutton(top, text="поверх всех окон", variable=self.top_var,
                       command=self._apply_top).pack(side="left")
        tk.Label(top, text="прозрачность:").pack(side="left", padx=(12, 2))
        tk.Scale(top, from_=0.4, to=1.0, resolution=0.05, orient="horizontal",
                 length=140, variable=self.alpha_var, command=self._apply_alpha
                 ).pack(side="left")

        for slug, label in VERDICTS:
            color = {"ai": "#ef5350", "human": "#66bb6a", "sporno": "#ffa726", "skip": "#9e9e9e"}[slug]
            tk.Button(top, text=label, bg=color, fg="white",
                      command=lambda s=slug: self._verdict(s)).pack(side="left", padx=(10, 0), ipadx=6)

        tk.Button(top, text="Вставить фразу в библиотеку",
                  command=self._paste_phrase).pack(side="right", padx=4)
        tk.Button(top, text="Библиотека", command=self._open_library).pack(side="right", padx=4)
        tk.Button(top, text="Открыть файл…", command=self._open_any).pack(side="right", padx=4)

        self._apply_top()

        main = tk.Frame(self.root)
        main.pack(fill="both", expand=True)

        self.left_frame = tk.Frame(main, width=200)
        self.left_frame.pack(side="left", fill="y", padx=4, pady=2)
        self.left_frame.pack_propagate(False)

        mid = tk.Frame(main)
        mid.pack(side="left", fill="both", expand=True)

        self.counter_lbl = tk.Label(mid, anchor="w", font=("Segoe UI", 10, "bold"))
        self.counter_lbl.pack(fill="x", padx=6, pady=(2, 0))

        self.text = tk.Text(mid, wrap="word", font=("Consolas", 11),
                            state="disabled", relief="flat")
        self.text.pack(fill="both", expand=True, padx=6, pady=2)
        self.text.tag_configure("sel", background="#bbdefb")
        self.text.bind("<Button-1>", self._on_click)
        self.text.bind("<Key-1>", lambda e: self._hotcat(0))
        self.text.bind("<Key-2>", lambda e: self._hotcat(1))
        self.text.bind("<Key-3>", lambda e: self._hotcat(2))
        self.text.bind("<Key-4>", lambda e: self._hotcat(3))
        self.text.bind("<Key-5>", lambda e: self._hotcat(4))
        self.text.bind("<Key-6>", lambda e: self._hotcat(5))
        self.text.bind("<Control-s>", lambda e: self._save_markup())

        self.root.bind("<Key-1>", lambda e: self._hotcat(0))
        self.root.bind("<Key-2>", lambda e: self._hotcat(1))
        self.root.bind("<Key-3>", lambda e: self._hotcat(2))
        self.root.bind("<Key-4>", lambda e: self._hotcat(3))
        self.root.bind("<Key-5>", lambda e: self._hotcat(4))
        self.root.bind("<Key-6>", lambda e: self._hotcat(5))
        self.root.bind("<Control-s>", lambda e: self._save_markup())

        self.report = tk.Text(main, width=40, font=("Segoe UI", 9),
                              state="disabled", relief="flat", wrap="word")
        self.report.pack(side="right", fill="y", padx=4, pady=2)

        self.status_lbl = tk.Label(self.root, textvariable=self.status, anchor="w",
                                   bg="#eceff1", padx=6)
        self.status_lbl.pack(fill="x", side="bottom")

        self._rebuild_left()
        self._set_status("категория выбрана — выделите фрагмент мышью")

    def _apply_top(self):
        self.root.attributes("-topmost", bool(self.top_var.get()))

    def _apply_alpha(self, _v=None):
        try:
            self.root.attributes("-alpha", float(self.alpha_var.get()))
        except Exception:
            pass

    # ---------- левая панель ----------

    def _rebuild_left(self):
        for w in self.left_frame.winfo_children():
            w.destroy()
        self.cat_buttons = {}
        for c in self.cats:
            b = tk.Button(self.left_frame, text=c["name"], bg=c["color"],
                          command=lambda s=c["slug"]: self._select_cat(s))
            b.pack(fill="x", padx=6, pady=2, ipady=3)
            self.cat_buttons[c["slug"]] = b
        ttk.Separator(self.left_frame).pack(fill="x", padx=6, pady=8)
        tk.Button(self.left_frame, text="+ Новая категория",
                  command=self._new_cat).pack(fill="x", padx=6, pady=2)
        tk.Button(self.left_frame, text="↔ Связать пару",
                  command=self._start_pair).pack(fill="x", padx=6, pady=(10, 2))
        tk.Button(self.left_frame, text="Целая строка",
                  command=self._mark_line).pack(fill="x", padx=6, pady=2)
        tk.Button(self.left_frame, text="Целая строфа",
                  command=self._mark_stanza).pack(fill="x", padx=6, pady=2)
        tk.Button(self.left_frame, text="Снять последнее",
                  command=self._undo_last).pack(fill="x", padx=6, pady=2)
        tk.Button(self.left_frame, text="Развязать последнюю пару",
                  command=self._unlink_last_pair).pack(fill="x", padx=6, pady=2)
        ttk.Separator(self.left_frame).pack(fill="x", padx=6, pady=8)
        tk.Button(self.left_frame, text="Сохранить разметку (Ctrl+S)",
                  command=self._save_markup).pack(fill="x", padx=6, pady=2)
        tk.Button(self.left_frame, text="Экспорт отчёта",
                  command=self._export_report).pack(fill="x", padx=6, pady=2)
        tk.Label(self.left_frame, text="1–6 — выбор категории\nпара: «Связать» →\nклик по первому и второму месту",
                 justify="left", fg="#607d8b").pack(fill="x", padx=6, pady=(14, 0))
        if self.cats:
            self._select_cat(self.cur_cat or self.cats[0]["slug"])
        else:
            self._set_status("нет категорий")

    def _hotcat(self, idx):
        if 0 <= idx < len(self.cats):
            self._select_cat(self.cats[idx]["slug"])

    def _select_cat(self, slug):
        self.cur_cat = slug
        for s, b in self.cat_buttons.items():
            try:
                b.config(relief="sunken" if s == slug else "raised")
            except Exception:
                pass
        name = self._cat_by_slug(slug)
        self._set_status(f"категория: {name} — выделите фрагмент мышью")

    def _cat_by_slug(self, slug):
        for c in self.cats:
            if c["slug"] == slug:
                return c["name"]
        return slug or "—"

    def _cat_color(self, slug):
        for c in self.cats:
            if c["slug"] == slug:
                return c["color"]
        return "#cccccc"

    def _new_cat(self):
        name = simpledialog.askstring("Новая категория", "Название категории:", parent=self.root)
        if not name or not name.strip():
            return
        rgb, hexc = colorchooser.askcolor(title="Цвет категории", parent=self.root)
        color = hexc if isinstance(hexc, str) and hexc else "#90a4ae"
        slug = "cat_" + re.sub(r"[^a-zа-я0-9]+", "_", norm(name)).strip("_") or "cat_x"
        i = 2
        base = slug
        while any(c["slug"] == slug for c in self.cats):
            slug = f"{base}_{i}"
            i += 1
        self.cats.append({"slug": slug, "name": name.strip(), "color": color})
        save_json(CATS_FILE, self.cats)
        self._rebuild_left()

    # ---------- загрузка текста ----------

    def _load_file(self, i):
        if not self.queue or not (0 <= i < len(self.queue)):
            self._set_status("всё размечено — очередь пуста")
            return
        self.pos = i
        name = self.queue[i]
        path = os.path.join(CORPUS_DIR, name)
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                self.cur_text = f.read()
        except Exception:
            self.cur_text = ""
        self.cur_name = name
        self.marks = []
        self.pairs = []
        self.pair_mode = None
        self.pair_first = None

        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", self.cur_text)
        t.config(state="disabled")

        saved = self._load_saved(path)
        if saved:
            self.marks = saved.get("marks", [])
            self.pairs = saved.get("pairs", [])
        self._redraw_all()
        self._rebuild_report()
        total = len(self.files)
        done = total - len(self.queue)
        self.counter_lbl.config(
            text=f"{done + 1}/{total}   {len(self.cur_text.split())} слов — {name}")
        self._set_status("размечайте: выделяйте фрагменты, связывайте пары, ставьте вердикт")

    def _saved_path(self, name=None):
        n = name or self.cur_name
        if not n:
            return None
        return os.path.join(CORPUS_DIR, n + ".marks.json")

    def _load_saved(self, path):
        return load_json(path + ".marks.json", None) or {}

    # ---------- закраска ----------

    def _add_tag(self, tag, a, b, color, border=False):
        self.text.tag_configure(tag, background=color, borderwidth=2 if border else 0,
                                relief="solid" if border else "flat")
        self.text.tag_add(tag, self._offset_to_index(a), self._offset_to_index(b))

    def _clear_marks_tags(self):
        for tag in self.text.tag_names():
            if tag.startswith("mk_") or tag.startswith("pr_") or tag.startswith("auto_") \
               or tag == "flash":
                self.text.tag_delete(tag)

    def _redraw_all(self):
        self._clear_marks_tags()
        # автоскан библиотеки — красим первым, чтобы живые метки лежали поверх
        j = 0
        for entry in self.lib:
            rx = self._lib_regex(entry.get("text", ""))
            if not rx:
                continue
            for m in re.finditer(rx, self.cur_text, flags=re.IGNORECASE):
                self._add_tag(f"auto_{j}", m.start(), m.end(),
                              self._cat_color(entry.get("cat", "")))
                j += 1
        for k, mk in enumerate(self.marks):
            self._add_tag(f"mk_{k}", mk["a"], mk["b"], self._cat_color(mk["cat"]))
        for k, pr in enumerate(self.pairs):
            col = self._cat_color(pr["cat"])
            self._add_tag(f"pr_{k}a", pr["a"][0], pr["a"][1], col, border=True)
            self._add_tag(f"pr_{k}b", pr["b"][0], pr["b"][1], col, border=True)

    def _lib_regex(self, phrase):
        words = (phrase or "").split()
        if not words:
            return None
        return r"\s*".join(re.escape(w) for w in words)

    def _sel_offsets(self):
        try:
            a = self._index_to_offset(self.text.index("sel.first"))
            b = self._index_to_offset(self.text.index("sel.last"))
        except Exception:
            return None
        if b <= a:
            return None
        return a, b

    def _add_mark(self, a, b, cat, kind="frag"):
        if self.cur_name is None:
            return
        self.marks.append({"cat": cat, "a": a, "b": b, "kind": kind})
        self._push_lib(self.cur_text[a:b], cat)
        self._redraw_all()
        self._rebuild_report()

    def _add_selection(self):
        r = self._sel_offsets()
        if not r or self.cur_cat is None:
            self._set_status("сначала выделите фрагмент в тексте")
            return
        self._add_mark(r[0], r[1], self.cur_cat)
        self.text.tag_remove("sel", "1.0", "end")

    def _on_click(self, event):
        try:
            idx = self.text.index(f"@{event.x},{event.y}")
        except Exception:
            return
        off = self._index_to_offset(idx)
        self.last_click = off
        if self.pair_mode:
            self._pair_click(off)
            return "break"

    def _word_bounds(self, off):
        m = re.search(r"\S+", self.cur_text[off:])
        if m:
            return off + m.start(), off + m.end()
        return off, off + 1

    def _start_pair(self):
        if self.cur_name is None:
            return
        r = self._sel_offsets()
        if r:  # выделение уже есть — это первое место
            self.pair_first = r
            self.pair_mode = "second"
            self.text.tag_remove("sel", "1.0", "end")
            self._set_status("режим связывания: кликните по ВТОРОМУ месту")
        else:
            self.pair_mode = "first"
            self._set_status("режим связывания: кликните по ПЕРВОМУ месту")

    def _pair_click(self, off):
        s, e = self._word_bounds(off)
        if self.pair_mode == "first":
            self.pair_first = (s, e)
            self.pair_mode = "second"
            self._set_status("режим связывания: кликните по ВТОРОМУ месту")
            return
        if self.pair_mode == "second":
            a = self.pair_first
            if a and (s, e) != a:
                self.pairs.append({"cat": self.cur_cat, "a": list(a), "b": [s, e]})
                self._push_lib(self.cur_text[a[0]:a[1]], self.cur_cat)
                self._push_lib(self.cur_text[s:e], self.cur_cat)
                self._redraw_all()
                self._rebuild_report()
            self.pair_mode = None
            self.pair_first = None
            self._set_status("пара связана")

    def _mark_line(self):
        off = getattr(self, "last_click", None)
        if off is None or self.cur_name is None:
            self._set_status("кликните по строке в тексте, затем нажмите «Целая строка»")
            return
        lines = self.cur_text.split("\n")
        pos, idx = 0, 0
        for i, l in enumerate(lines):
            if pos + len(l) + 1 > off:
                idx = i
                break
            pos += len(l) + 1
        a = pos
        b = pos + len(lines[idx])
        if b > a:
            self._add_mark(a, b, self.cur_cat, kind="line")
            self._set_status("строка закрашена")

    def _mark_stanza(self):
        off = getattr(self, "last_click", None)
        if off is None or self.cur_name is None:
            self._set_status("кликните по строфе в тексте, затем нажмите «Целая строфа»")
            return
        chunks = []
        start = 0
        for m in re.finditer(r"\n\s*\n", self.cur_text):
            chunks.append((start, m.start()))
            start = m.end()
        chunks.append((start, len(self.cur_text)))
        for a, b in chunks:
            if a <= off <= b:
                seg = self.cur_text[a:b]
                s = a + len(seg) - len(seg.lstrip())
                e = b - len(seg) + len(seg.rstrip())
                if e > s:
                    self._add_mark(s, e, self.cur_cat, kind="stanza")
                    self._set_status("строфа закрашена")
                return

    def _undo_last(self):
        if self.marks:
            self.marks.pop()
            self._redraw_all()
            self._rebuild_report()
            self._set_status("последнее выделение снято")

    def _unlink_last_pair(self):
        if self.pairs:
            self.pairs.pop()
            self._redraw_all()
            self._rebuild_report()
            self._set_status("последняя пара развязана")

    # ---------- отчёт ----------

    def _rebuild_report(self):
        rep = self.report
        rep.config(state="normal")
        rep.delete("1.0", "end")
        self.report_items = []
        by_cat = {}
        for k, mk in enumerate(self.marks):
            by_cat.setdefault(mk["cat"], []).append(("frag", k, self.cur_text[mk["a"]:mk["b"]]))
        for k, pr in enumerate(self.pairs):
            by_cat.setdefault(pr["cat"], []).append(
                ("pair", k, f"{self.cur_text[pr['a'][0]:pr['a'][1]]} ↔ {self.cur_text[pr['b'][0]:pr['b'][1]]}"))
        if not by_cat:
            rep.insert("end", "меток пока нет\n")
        for c in self.cats:
            items = by_cat.get(c["slug"])
            if not items:
                continue
            rep.insert("end", f"\n{c['name']} — {len(items)}\n", "hdr")
            rep.tag_configure("hdr", font=("Segoe UI", 9, "bold"), foreground="#37474f")
            for kind, k, label in items:
                tag = f"ri_{len(self.report_items)}"
                if kind == "pair":
                    mk = self.pairs[k]
                    off = mk["a"][0]
                else:
                    off = self.marks[k]["a"]
                rep.tag_configure(tag)
                rep.tag_bind(tag, "<Button-1>", lambda e, o=off: self._jump_to(o))
                rep.tag_bind(tag, "<Double-Button-1>",
                             lambda e, kind=kind, k=k: self._report_double(kind, k))
                rep.insert("end", f"  • {label}\n", tag)
                self.report_items.append(off)
        rep.config(state="disabled")

    def _report_double(self, kind, k):
        if kind == "pair" and k < len(self.pairs):
            self.pairs.pop(k)
            self._redraw_all()
            self._rebuild_report()
            self._set_status("пара развязана")

    def _jump_to(self, off):
        idx = self._offset_to_index(off)
        self.text.mark_set("insert", idx)
        self.text.see(idx)
        line, col = idx.split(".")
        ln = self.cur_text.split("\n")[int(line) - 1] if self.cur_text else ""
        a = self._offset_to_index(off)
        b = self._offset_to_index(min(off + max(len(ln), 1), len(self.cur_text)))
        self.text.tag_add("flash", a, b)
        self.text.tag_configure("flash", background="#ffe082")
        self.root.after(450, lambda: self.text.tag_delete("flash"))

    # ---------- сохранение и вердикты ----------

    def _save_markup(self):
        if not self.cur_name:
            return
        save_json(self._saved_path(), {
            "file": self.cur_name,
            "marks": self.marks,
            "pairs": self.pairs,
        })
        self._set_status("разметка сохранена — можно вернуться позже")

    def _export_report(self):
        if not self.cur_name:
            return
        base = re.sub(r"\.txt$", "", self.cur_name)
        out = os.path.join(REPORTS_DIR, base + ".csv")
        with open(out, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f, delimiter=";")
            w.writerow(["тип", "категория", "фрагмент", "позиция"])
            for mk in self.marks:
                w.writerow([mk.get("kind", "frag"), self._cat_by_slug(mk["cat"]),
                            self.cur_text[mk["a"]:mk["b"]], mk["a"]])
            for pr in self.pairs:
                w.writerow(["pair", self._cat_by_slug(pr["cat"]),
                            f"{self.cur_text[pr['a'][0]:pr['a'][1]]} ↔ {self.cur_text[pr['b'][0]:pr['b'][1]]}",
                            pr["a"][0]])
        self._set_status(f"отчёт сохранён: {out}")

    def _verdict(self, slug):
        if not self.cur_name:
            return
        self._save_markup()
        header = not os.path.exists(LABELS_CSV)
        with open(LABELS_CSV, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["file", "verdict", "ts"])
            w.writerow([self.cur_name, slug, datetime.datetime.now().isoformat(timespec="seconds")])
        folder = VERDICT_FOLDERS.get(slug)
        if folder:
            dst = os.path.join(LABELED_DIR, folder, self.cur_name)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                shutil.copy2(os.path.join(CORPUS_DIR, self.cur_name), dst)
            except Exception:
                pass
        self.done.add(self.cur_name)
        self.queue = [f for f in self.files if f not in self.done]
        self._load_file(min(self.pos, len(self.queue) - 1)) if self.queue else self._load_file(0)
        self._set_status(f"вердикт: {slug} — следующий текст")

    # ---------- библиотека ----------

    def _push_lib(self, text, cat):
        t = norm(text)
        if not t or len(t) < 2:
            return
        for e in self.lib:
            if norm(e.get("text", "")) == t:
                return
        self.lib.append({"cat": cat, "text": text.strip()})
        save_json(LIB_FILE, self.lib)

    def _paste_phrase(self):
        win = tk.Toplevel(self.root)
        win.title("Фраза → в библиотеку")
        win.geometry("460x150")
        win.attributes("-topmost", True)
        entry = tk.Entry(win, font=("Consolas", 11))
        entry.pack(fill="x", padx=8, pady=(10, 4))
        try:
            entry.insert(0, self.root.clipboard_get())
        except Exception:
            pass
        cb = ttk.Combobox(win, values=[c["name"] for c in self.cats], state="readonly")
        if self.cur_cat:
            names = [c["name"] for c in self.cats]
            if self._cat_by_slug(self.cur_cat) in names:
                cb.current(names.index(self._cat_by_slug(self.cur_cat)))
        cb.pack(fill="x", padx=8, pady=4)

        def submit(_e=None):
            val = entry.get().strip()
            if not val:
                return
            slug = self.cats[cb.current()]["slug"] if cb.current() is not None and self.cats else None
            if slug:
                self._push_lib(val, slug)
                self._redraw_all()
                self._set_status(f"в библиотеку: {val[:40]}…")
            win.destroy()

        entry.bind("<Return>", submit)
        entry.bind("<Control-Return>", submit)
        tk.Button(win, text="Добавить (Ctrl+Enter)", command=submit).pack(pady=6)
        entry.focus_set()

    def _open_library(self):
        win = tk.Toplevel(self.root)
        win.title("Библиотека маркеров")
        win.geometry("640x480")
        lst = tk.Listbox(win, font=("Consolas", 10))
        lst.pack(fill="both", expand=True, padx=6, pady=6)
        idx_map = []
        for i, e in enumerate(self.lib):
            lst.insert("end", f"{self._cat_by_slug(e.get('cat',''))} | {e.get('text','')}")
            idx_map.append(i)

        def delete(_e=None):
            sel = lst.curselection()
            if not sel:
                return
            for i in reversed(sel):
                real = idx_map[i]
                del self.lib[real]
            save_json(LIB_FILE, self.lib)
            lst.delete(0, "end")
            idx_map.clear()
            for i, e in enumerate(self.lib):
                lst.insert("end", f"{self._cat_by_slug(e.get('cat',''))} | {e.get('text','')}")
                idx_map.append(i)
            self._redraw_all()

        lst.bind("<Delete>", delete)
        tk.Button(win, text="Удалить выбранное (Del)", command=delete).pack(pady=4)

    def _open_any(self):
        path = filedialog.askopenfilename(
            initialdir=DATA_DIR, filetypes=[("Тексты", "*.txt"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                self.cur_text = f.read()
        except Exception:
            messagebox.showerror("Ошибка", "Не удалось прочитать файл")
            return
        self.cur_name = os.path.basename(path)
        self.marks = []
        self.pairs = []
        t = self.text
        t.config(state="normal")
        t.delete("1.0", "end")
        t.insert("1.0", self.cur_text)
        t.config(state="disabled")
        saved = self._load_saved(path)
        if saved:
            self.marks = saved.get("marks", [])
            self.pairs = saved.get("pairs", [])
        self._redraw_all()
        self._rebuild_report()
        self.counter_lbl.config(text=f"файл вне очереди — {self.cur_name}")

    # ---------- сервис ----------

    def _offset_to_index(self, off):
        off = max(0, min(off, max(len(self.cur_text) - 1, 0)))
        pos = 0
        for i, l in enumerate(self.cur_text.split("\n")):
            if pos + len(l) >= off:
                return f"{i + 1}.{off - pos}"
            pos += len(l) + 1
        return f"{len(self.cur_text.split(chr(10)))}.0"

    def _index_to_offset(self, idx):
        line, col = idx.split(".")
        line, col = int(line), int(col)
        lines = self.cur_text.split("\n")
        if line - 1 >= len(lines):
            return len(self.cur_text)
        return sum(len(l) + 1 for l in lines[:line - 1]) + col

    def _set_status(self, s):
        c = load_counts()
        msg = (f"{s}   |   добыча — человек: {c['human']} · ИИ: {c['ai']} · "
               f"спорно: {c['sporno']} · пропуск: {c['skip']} · "
               f"библиотека: {len(self.lib)} записей")
        self.status.set(msg)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
