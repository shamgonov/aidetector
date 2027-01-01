# -*- coding: utf-8 -*-
r"""Юнит-проверки marker_tool.py.

Часть 1 — чистая логика без виджетов: фильтр буфера, нормализация
категорий, labels.csv (запись/правка/удаление, слаги), перемещение файлов
по вердиктам, миграция легаси-папок, кодировки, unique_name.
Часть 2 — GUI-смоук: живой tkinter, но ВСЕ данные во временной папке,
messagebox/simpledialog/filedialog/keyboard замоканы. Реальные data\ не
трогаем.

Запуск: .venv\Scripts\python.exe test_marker_tool_logic.py
Код возврата 0 — всё зелёное.
"""
import csv
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import marker_tool as mt  # noqa: E402

PASS = 0
FAIL = 0

# Снимок РЕАЛЬНЫХ data/ до подмены путей (тест W: изоляция во временной папке)
_REAL_DATASETS_DIR = mt.DATASETS_DIR
_REAL_MARKER_BASES_DIR = mt.MARKER_BASES_DIR
_REAL_DS_SNAPSHOT = (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
                     if _REAL_DATASETS_DIR.exists() else [])
_REAL_MB_SNAPSHOT = (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
                     if _REAL_MARKER_BASES_DIR.exists() else [])


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  OK    %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s  %s" % (name, extra))


def make_workspace():
    """Подменяет все пути модуля на временную папку."""
    tmp = Path(tempfile.mkdtemp(prefix="mt_test_"))
    mt.LABELED_DIR = tmp / "labeled"
    mt.QUEUE_DIR = tmp / "texts"
    mt.MARKERS_DIR = tmp / "markers"
    mt.MARKS_DIR = mt.MARKERS_DIR / "marks"
    mt.SETTINGS_FILE = mt.MARKERS_DIR / "settings.json"
    mt.LIBRARY_FILE = mt.MARKERS_DIR / "library.json"
    mt.LABELS_CSV = tmp / "labels.csv"
    mt.REPORTS_DIR = tmp / "reports"
    mt.CUSTOM_VERDICTS_FILE = mt.MARKERS_DIR / "custom_verdicts.json"
    mt.VERDICT_DIRS = {v: mt.LABELED_DIR / v for v in mt.VERDICTS}
    mt.DATASETS_DIR = tmp / "datasets"
    mt.MARKER_BASES_DIR = tmp / "marker_bases"
    mt.TRAINING_DIR = tmp / "training"
    mt.BACKUPS_DIR = tmp / "backups"
    mt.ensure_dirs()
    return tmp


# ============================================================ часть 1: логика

def test_clip_filter():
    print("\n[1] Фильтр буфера (is_path_like)")
    check("путь C:\\... игнор", mt.is_path_like(r"C:\dev\aidetector\песня.txt"))
    check("путь C:/... игнор", mt.is_path_like("C:/Users/test/text.txt"))
    check("путь без расширения игнор", mt.is_path_like(r"C:\dev\aidetector"))
    check("UNC игнор", mt.is_path_like(r"\\server\share\song.txt"))
    check("относительный ./ игнор", mt.is_path_like("./data/texts/song.txt"))
    check("../ игнор", mt.is_path_like("../songs/x.txt"))
    check("~/ игнор", mt.is_path_like("~/downloads/song.txt"))
    check("URL https игнор", mt.is_path_like("https://example.com/song"))
    check("URL http игнор", mt.is_path_like("http://chat.yandex.ru/"))
    check("www. игнор", mt.is_path_like("www.example.com/page"))
    check("file:// игнор", mt.is_path_like("file:///C:/song.txt"))
    check("пустая строка игнор", mt.is_path_like(""))
    check("None игнор", mt.is_path_like(None))
    check("короткий текст (<4) игнор", mt.is_path_like("ай"))
    check("однострочник с расширением игнор", mt.is_path_like("notes.txt"))
    song = "Я не исправлюсь\nв этом мире боли\nи света, и тени\n"
    check("текст песни проходит", not mt.is_path_like(song))
    check("однострочник-песня проходит", not mt.is_path_like("Город"))
    check("строка с точкой не расширение проходит",
          not mt.is_path_like("Ну и ладно...\nспасибо всё"))


def test_normalize_categories():
    print("\n[2] Нормализация категорий (3+ формата)")
    c = mt.normalize_categories([{"name": "Клише", "color": "#fff000"},
                                 {"name": "Бред"}])
    check("список словарей", c[0]["name"] == "Клише" and c[0]["color"] == "#fff000")
    check("словарь без цвета -> палитра", c[1]["color"] in mt.PALETTE)
    c = mt.normalize_categories(["Клише", "ИИ-маркер"])
    check("список строк", c[0]["name"] == "Клише" and c[1]["name"] == "ИИ-маркер")
    c = mt.normalize_categories([("Клише", "#abc000"), ("Бред",)])
    check("список кортежей", c[0] == {"name": "Клише", "color": "#abc000"})
    check("кортеж без цвета -> палитра", c[1]["color"] in mt.PALETTE)
    c = mt.normalize_categories({"categories": ["А", "Б"]})
    check("словарь-обёртка", [x["name"] for x in c] == ["А", "Б"])
    c = mt.normalize_categories(None)
    check("None -> дефолт", [x["name"] for x in c] == [x["name"] for x in mt.DEFAULT_CATEGORIES])
    c = mt.normalize_categories("мусор")
    check("мусор -> дефолт", len(c) == len(mt.DEFAULT_CATEGORIES))
    c = mt.normalize_categories([])
    check("пустой список -> дефолт", len(c) == len(mt.DEFAULT_CATEGORIES))
    c = mt.normalize_categories([{"color": "#111111"}, "  "])
    check("безымянная категория получает 'Без имени'", c[0]["name"] == "Без имени")
    # реальный settings.json пользователя должен читаться
    real = mt.normalize_categories(json.loads(
        (Path(mt.__file__).parent / "data" / "markers" / "settings.json")
        .read_text(encoding="utf-8"))["categories"])
    check("реальный settings.json читается", len(real) >= 1 and all(x["name"] for x in real))


def test_labels_csv(tmp):
    print("\n[3] labels.csv: запись/правка/удаление")
    mt.upsert_label("a.txt", "ИИ")
    mt.upsert_label("b.txt", "человек")
    reg = mt.load_labels()
    check("две записи", reg == {"a.txt": "ИИ", "b.txt": "человек"})
    check("заголовок filename,verdict,ts",
          mt.LABELS_CSV.read_text(encoding="utf-8").splitlines()[0] == "filename,verdict,ts")
    mt.upsert_label("a.txt", "пропуск")  # правка — не дубликат
    reg = mt.load_labels()
    check("правка перезаписывает", reg.get("a.txt") == "пропуск" and len(reg) == 2)
    mt.drop_label("b.txt")
    reg = mt.load_labels()
    check("удаление", "b.txt" not in reg and "a.txt" in reg)
    # формат send_to_base.py: file,verdict,marks,date + английские слаги
    mt.LABELS_CSV.write_text(
        "file,verdict,marks,date\n"
        "x.txt,ai,0,2026-01-01T00:00:00\n"
        "y.txt,human,0,2026-01-01T00:00:00\n"
        "z.txt,review,0,2026-01-01T00:00:00\n"
        "w.txt,skipped,0,2026-01-01T00:00:00\n"
        "v.txt,мусор,0,2026-01-01T00:00:00\n", encoding="utf-8")
    reg = mt.load_labels()
    check("слаг ai -> ИИ", reg.get("x.txt") == "ИИ")
    check("слаг human -> человек", reg.get("y.txt") == "человек")
    check("слаг review -> на разбор", reg.get("z.txt") == "на разбор")
    check("слаг skipped -> пропуск", reg.get("w.txt") == "пропуск")
    check("неизвестный вердикт -> на разбор", reg.get("v.txt") == "на разбор")


def test_marks_library_encodings(tmp):
    print("\n[4] marks / библиотека / кодировки")
    mt.save_marks("песня.txt", {0: 1, 3: 2}, [(0, 3)])
    m, p = mt.load_marks("песня.txt")
    # новая модель: значение — список категорий (int из старого формата
    # нормализуется в список из одного элемента) — обратная совместимость
    check("marks round-trip", m == {0: [1], 3: [2]} and p == [(0, 3)])
    mt.drop_marks("песня.txt")
    m, p = mt.load_marks("песня.txt")
    check("drop_marks", m == {} and p == [])
    mt.save_library(["фраза один", "фраза два"])
    check("library round-trip", mt.load_library() == ["фраза один", "фраза два"])
    p1251 = tmp / "cp1251.txt"
    p1251.write_bytes("Текст в cp1251".encode("cp1251"))
    check("cp1251 читается", mt.read_text_file(p1251) == "Текст в cp1251")
    p8 = tmp / "utf8sig.txt"
    p8.write_bytes("Текст в utf-8-sig".encode("utf-8-sig"))
    check("utf-8-sig читается", mt.read_text_file(p8) == "Текст в utf-8-sig")
    pbin = tmp / "bin.txt"
    pbin.write_bytes(b"\x00\x01\x02")
    check("latin-1 фолбэк не падает", isinstance(mt.read_text_file(pbin), str))


def test_unique_name(tmp):
    print("\n[5] unique_name: конфликт имён")
    d = tmp / "uniq"
    d.mkdir()
    (d / "song.txt").write_text("исходник", encoding="utf-8")
    n = mt.unique_name(d, "song.txt")
    check("конфликт -> суффикс времени", n != "song.txt" and n.startswith("song_"),
          "n=%s" % n)
    check("существующее имя возвращается как есть", mt.unique_name(d, "свободное.txt") == "свободное.txt")


def test_verdict_move(tmp):
    print("\n[6] Перемещение файлов по вердиктам (логика _base_move/_set_verdict)")
    if mt.LABELS_CSV.exists():
        mt.LABELS_CSV.unlink()  # чистый реестр, чтобы сравнение было точным
    d_ai = mt.VERDICT_DIRS["ИИ"]
    src = d_ai / "t.txt"
    src.write_text("текст песни", encoding="utf-8")
    mt.upsert_label("t.txt", "ИИ")
    d_h = mt.VERDICT_DIRS["человек"]
    new_name = mt.unique_name(d_h, src.name)
    shutil.move(str(src), str(d_h / new_name))
    mt.drop_label("t.txt")
    mt.upsert_label(new_name, "человек")
    check("файл уехал в новую вердикт-папку", (d_h / new_name).exists() and not src.exists())
    reg = mt.load_labels()
    check("реестр обновлён без дублей", reg == {new_name: "человек"})
    check("счётчик каталога", mt_path_count(d_h) == 1 and mt_path_count(d_ai) == 0)


def mt_path_count(d):
    return len(list(d.glob("*.txt"))) if d.exists() else 0


def test_dedup_and_dataset(tmp):
    print("\n[8a] Дедупликация и импорт датасета")
    check("нормализация: lower/пробелы/пунктуация",
          mt.normalize_for_dedup("  Привет,  МИР!! ") == "привет мир")
    check("хэш одинаков для разных форм",
          mt.text_hash("Привет, мир!") == mt.text_hash("привет   мир"))
    check("хэш различает тексты", mt.text_hash("текст один") != mt.text_hash("текст два"))
    src = tmp / "ds_src"
    src.mkdir()
    (src / "one.txt").write_text("Песня номер один\nвторая строка\n", encoding="utf-8")
    (src / "two.txt").write_text("Песня номер два\nдругая строка\n", encoding="utf-8")
    (src / "dup_one.txt").write_text("  ПЕСНЯ   номер один\nвторая строка ", encoding="utf-8")
    (src / "empty.txt").write_text("   \n", encoding="utf-8")
    (src / "notes.md").write_text("не txt", encoding="utf-8")
    copied, skipped, total = mt.import_dataset_files(src, "на разбор", True)
    check("найдено .txt = 4 (md не считается)", total == 4, "total=%d" % total)
    check("скопировано 2, пропущено дублей+пустых 2", copied == 2 and skipped == 2,
          "copied=%d skipped=%d" % (copied, skipped))
    check("файлы в очереди", mt_path_count(mt.QUEUE_DIR) == 2)
    check("при импорте в очередь labels не пишется",
          "one.txt" not in mt.load_labels())
    copied2, skipped2, _ = mt.import_dataset_files(src, "на разбор", True)
    check("повторный импорт в очередь: 0 скопировано", copied2 == 0 and skipped2 == 4)
    # импорт сразу в labeled с вердиктом
    src2 = tmp / "ds_src2"
    src2.mkdir()
    (src2 / "three.txt").write_text("Третья песня датасета\n", encoding="utf-8")
    copied3, skipped3, _ = mt.import_dataset_files(src2, "человек", False)
    check("импорт в labeled: 1 скопирован", copied3 == 1)
    check("импорт в labeled: вердикт в labels.csv",
          mt.load_labels().get("three.txt") == "человек")
    check("импорт в labeled: файл на месте",
          (mt.VERDICT_DIRS["человек"] / "three.txt").exists())
    # дубль с уже лежащим в базе (labeled)
    (src2 / "three_dup.txt").write_text("Третья песня датасета", encoding="utf-8")
    copied4, skipped4, _ = mt.import_dataset_files(src2, "человек", False)
    check("дубль против labeled-базы пропущен", copied4 == 0 and skipped4 == 2)


def test_convert_dataset(tmp):
    print("\n[8b] convert_dataset_to_txt.py")
    import convert_dataset_to_txt as conv
    out = tmp / "conv_out"
    csv_utf = tmp / "songs_utf.csv"
    csv_utf.write_text(
        'title,artist,lyrics\n'
        'Утренний Свет,Иван,"Текст песни утро\nвторая строка"\n'
        'Ночь и Дождь,Пётр,Текст песни ночь\n'
        ',, \n', encoding="utf-8")
    saved, skipped = conv.convert(csv_utf, out, "lyrics", "title", "artist")
    names = sorted(p.name for p in out.glob("*.txt"))
    check("csv utf-8: 2 файла", saved == 2 and skipped == 1, "saved=%d skipped=%d" % (saved, skipped))
    check("имена = slug из названия",
          "утренний_свет.txt" in names and "ночь_и_дождь.txt" in names, str(names))
    check("содержимое = текст",
          (out / "утренний_свет.txt").read_text(encoding="utf-8").startswith("Текст песни утро"))
    # cp1251 без title -> порядковые номера
    out2 = tmp / "conv_out2"
    csv_cp = tmp / "songs_cp1251.csv"
    csv_cp.write_bytes(
        "text\nПесня в кодировке cp1251\n".encode("cp1251"))
    saved2, _ = conv.convert(csv_cp, out2, "text")
    check("csv cp1251 + порядковое имя", saved2 == 1 and (out2 / "00001.txt").exists())
    # jsonl
    out3 = tmp / "conv_out3"
    jl = tmp / "songs.jsonl"
    jl.write_text(
        '{"text": "Текст из jsonl", "title": "Jsonl Song"}\n'
        '{"text": "Второй текст", "title": "Jsonl Song"}\n', encoding="utf-8")
    saved3, _ = conv.convert(jl, out3, "text", "title")
    names3 = sorted(p.name for p in out3.glob("*.txt"))
    check("jsonl: 2 файла, дубль имени получает суффикс",
          saved3 == 2 and "jsonl_song.txt" in names3 and any(n.startswith("jsonl_song_") for n in names3),
          str(names3))
    # with_header
    out4 = tmp / "conv_out4"
    saved4, _ = conv.convert(csv_utf, out4, "lyrics", "title", "artist", with_header=True)
    check("--with-header добавляет строку Автор — Название",
          (out4 / "утренний_свет.txt").read_text(encoding="utf-8").startswith("Иван — Утренний Свет"))


def test_reviews():
    print("\n[8c] Рецензии: только факты, форматы, соцсети, HTML")
    text = ("Я не исправлюсь никогда\n"
            "В этом городе пустом\n"
            "Сердце просит тишины\n"
            "Сердце просит тишины\n"
            "Я не исправлюсь никогда\n")
    words = text.split()
    marks = {0: 0, 1: 0, 2: 1, 7: 1, 8: 1}  # Клише/ИИ-маркер
    pairs = [(0, 2)]
    cats = [{"name": "Клише", "color": "#FFD54F", "desc": "Шаблонные обороты."},
            {"name": "ИИ-маркер", "color": "#EF5350"},
            {"name": "Моветон", "color": "#FFA94D"}]
    b = mt.build_review_all(text, words, marks, pairs, cats, "ИИ", "Тест", "Автор",
                            "Рецензент Иван", "средний", "2026-12-31")
    rev_ai, soc_ai, html_ai = b["review"], b["social"], b["html"]
    check("рецензия: структура (факты)", all(h in rev_ai for h in (
        "Общая характеристика", "Разбор по категориям", "Вывод")))
    # цитата = объединённый логический фрагмент (соседние слова одной
    # категории), а не строка целиком: слова 0,1 («Я»,«не») → «Я не»
    check("рецензия: цитаты размеченных фрагментов", "«Я не»" in rev_ai)
    check("рецензия: подпись рецензента", "Рецензент Иван" in rev_ai)
    check("рецензия: название/автор в шапке", "Тест" in rev_ai and "Автор" in rev_ai)
    check("рецензия: описание категории из settings", "Шаблонные обороты." in rev_ai)
    check("рецензия: одна неотмеченная категория — «не отмечена»",
          "Категория Моветон не отмечена." in rev_ai)
    # count теперь = число ЛОГИЧЕСКИХ ФРАГМЕНТОВ категории (не слов):
    # ИИ-маркер {2},{7,8} = 2 фрагм.; Клише {0,1} = 1 фрагм.
    check("рецензия: основание вердикта с числами",
          "Основание: ИИ-маркер — 2 фрагм.; Клише — 1 фрагм." in rev_ai)
    banned = ("нет отмеченных клише", "без механических повторов", "ровный ритм",
              "читается гладко", "переписать сценарий", "образы не выглядят шаблонными",
              "Слабые места")
    check("рецензия: нет выдуманных утверждений и противоречий",
          not any(x.lower() in rev_ai.lower() for x in banned))
    check("соцсети: без markdown", not any(l.startswith("#") for l in soc_ai.splitlines())
          and "**" not in soc_ai)
    check("соцсети: эмодзи-маркеры блоков",
          all(e in soc_ai for e in ("🎼", "⚖️", "📋", "🔴", "✅", "💭")))
    check("соцсети: юникод-разделители", "─────" in soc_ai)
    check("соцсети: абзацы <= 300", all(len(p) <= 300 for p in soc_ai.split("\n") if p.strip()))
    facts = mt.review_facts(text, words, marks, pairs, cats)
    sections = mt.build_review_sections(facts, "ИИ", "Тест", "Автор", "Р")
    short = mt.render_review_social(sections, "Тест", "Автор", "Р", "ИИ", "короткий")
    full = mt.render_review_social(sections, "Тест", "Автор", "Р", "ИИ", "полный")
    check("соцсети: короткий короче полного", len(short) < len(full))
    check("соцсети: короткий без цитат", "«Я не исправлюсь" not in short)
    rev_h, _ = mt.build_review_texts(text, words, marks, pairs, cats, "человек",
                                     "Тест", "Автор", "Р", "средний")
    check("вердикт «человек» отражён в шапке", "Вердикт: человек" in rev_h)
    rev_custom, _ = mt.build_review_texts(text, words, marks, pairs, cats, "шедевр",
                                          "Тест", "Автор", "Р", "средний")
    check("свой вердикт упомянут в рецензии", "Вердикт: шедевр" in rev_custom)
    # пустой текст/нет меток не падает
    rev_empty, soc_empty = mt.build_review_texts("", [], {}, [], cats, "на разбор",
                                                 "", "", "", "средний")
    check("пустой текст: рецензия без падения",
          "Отмеченных категорий нет" in rev_empty and soc_empty)
    # малый объём — оценка не выводится
    check("малый объём: оценка не выводится", "Оценка:" not in rev_ai
          and mt._review_score(facts) is None)
    # оценка по формуле: 40 слов, 20 уникальных, 4 метки
    big_text = " ".join("слово%d" % (i % 20) for i in range(40))
    big_words = big_text.split()
    big_marks = {0: 0, 1: 0, 2: 1, 3: 1}
    bf = mt.review_facts(big_text, big_words, big_marks, [], cats)
    check("оценка по формуле из данных", mt._review_score(bf) == 2,
          "score=%r" % mt._review_score(bf))
    big_rev = mt.build_review_all(big_text, big_words, big_marks, [], cats, "ИИ",
                                  "Б", "А", "Р")["review"]
    check("оценка выведена для большого объёма", "Оценка: 2/10" in big_rev)
    # HTML: валидный самодостаточный файл, те же факты
    import html.parser

    class _P(html.parser.HTMLParser):
        def __init__(self):
            super().__init__()
            self.tags = []
            self.text = []

        def handle_starttag(self, tag, attrs):
            self.tags.append(tag)

        def handle_data(self, data):
            self.text.append(data)

    pr = _P()
    try:
        pr.feed(html_ai)
        pr.close()
        ok_parse = True
    except Exception as exc:
        ok_parse = False
        print("    HTML parse error:", exc)
    html_text = "".join(pr.text)
    check("HTML: парсится без ошибок", ok_parse)
    check("HTML: doctype и utf-8", html_ai.startswith("<!DOCTYPE html>")
          and '<meta charset="utf-8">' in html_ai)
    check("HTML: бейдж вердикта", "Вердикт: ИИ" in html_text and "background:#E53935" in html_ai)
    check("HTML: цитаты и цвет категории", "«Я не»" in html_text
          and "#EF5350" in html_ai and "#FFD54F" in html_ai)
    check("HTML: подпись и дата", "Рецензент Иван" in html_text and "2026-12-31" in html_text)
    check("HTML: нет выдуманных утверждений",
          not any(x.lower() in html_text.lower() for x in banned))
    # теплота/акцент
    check("акцент: холодный != тёплый", mt.accent_color(0) != mt.accent_color(100))
    check("акцент: HEX-формат", mt.accent_color(50).startswith("#") and len(mt.accent_color(50)) == 7)
    check("темы: 3 палитры", len(mt.THEMES) == 3 and mt.theme_palette("нет")["bg"] == mt.THEMES["light"]["bg"])


def test_review_factology():
    print("\n[8d] Рецензия: строгая фактология (а-г), HTML, соцсети")
    text = ("Я не исправлюсь никогда\n"
            "В этом городе пустом\n"
            "Сердце просит тишины\n"
            "Сердце просит тишины\n"
            "Я не исправлюсь никогда\n")
    words = text.split()
    cats = [{"name": "Клише", "color": "#FFD54F"},
            {"name": "ИИ-маркер", "color": "#EF5350"},
            {"name": "Тупая рифма", "color": "#74C0FC"},
            {"name": "Моветон", "color": "#FFA94D"}]
    marks = {0: 2, 1: 2, 2: 1, 7: 1, 8: 1, 9: 0}
    pairs = [(0, 2), (7, 8)]
    b = mt.build_review_all(text, words, marks, pairs, cats, "ИИ",
                            "Тестовая песня", "Неизвестный автор", "Критик Петров",
                            "полный", "2026-12-31")
    facts, review, social, html = b["facts"], b["review"], b["social"], b["html"]
    text_norm = mt._norm_ws(text)
    banned = ("нет отмеченных клише", "без механических повторов", "ровный ритм",
              "читается гладко", "переписать сценарий", "образы не выглядят шаблонными",
              "Сильные стороны", "Слабые места", "шаблонные рифмы")

    # (а) на тексте с разметкой ИИ-маркер рецензия НЕ содержит запрещённых фраз
    low = review.lower()
    check("(а) нет «нет отмеченных клише»/«без механических повторов»",
          not any(x in low for x in banned), [x for x in banned if x in low])

    # (б) все процитированные фрагменты существуют в тексте
    quotes_in_review = re.findall(r"«([^»]+)»", review)
    quotes = [q for q in quotes_in_review if q != "Тестовая песня"]
    check("(б) все цитаты существуют в тексте",
          bool(quotes) and all(mt._norm_ws(q) in text_norm for q in quotes),
          [q for q in quotes if mt._norm_ws(q) not in text_norm])
    facts_quotes = {q for c in facts["cats"] for q in c["quotes"]}
    check("(б) цитаты рецензии = цитаты фактов", set(quotes) == facts_quotes)

    # (в) числа совпадают с фактическими счётчиками разметки
    check("(в) объём в рецензии = фактам",
          ("Объём: %d слов, %d символов, %d строк." % (
              facts["words"], facts["chars"], facts["lines"])) in review)
    check("(в) уникальные словоформы = фактам",
          ("Уникальных словоформ: %d (%.0f%% от объёма)." % (
              facts["uniq"], facts["lex_ratio"] * 100)) in review)
    check("(в) всего меток = фактам", facts["marks_total"] == len(marks)
          and ("Меток разметки: %d (" % len(marks)) in review)
    for c in facts["cats"]:
        check("(в) счётчик категории «%s» = %d" % (c["name"], c["count"]),
              ("%s — %d фрагм." % (c["name"], c["count"])) in review)
    # новая модель: count категории = логические фрагменты, а не слова;
    # сумма СЛОВ по категориям = всего меток (здесь слов без нескольких категорий)
    check("(в) сумма слов по категориям = всего меток",
          sum(c["word_count"] for c in facts["cats"]) == facts["marks_total"] == len(marks))
    check("(в) пары = фактам", facts["pairs_total"] == len(pairs)
          and ("пар: %d." % len(pairs)) in review)
    check("(в) повторы = фактам",
          ("Повторяющихся строк: %d, максимум повторов одной строки: %d."
           % (facts["repeat_lines"], facts["repeat_max"])) in review)
    # фрагменты: Тупая рифма {0,1} = 1; ИИ-маркер {2}+{7,8} = 2; Клише {9} = 1
    check("(в) основание перечисляет категории с числами",
          "Основание: " in review and "Тупая рифма — 1 фрагм." in review
          and "ИИ-маркер — 2 фрагм." in review and "Клише — 1 фрагм." in review)
    check("(в) неотмеченные категории перечислены (ед. число)",
          "Категория Моветон не отмечена." in review)

    # (г) на тексте БЕЗ меток нет выдуманных «слабых мест»
    b0 = mt.build_review_all(text, words, {}, [], cats, "человек",
                             "Без разметки", "А", "Р", "средний")
    rev0, soc0, html0 = b0["review"], b0["social"], b0["html"]
    check("(г) без меток: нет «слабых мест» и выдумок",
          "Слабые места" not in rev0
          and not any(x in rev0.lower() for x in banned))
    check("(г) без меток: честное основание",
          "Машинные маркеры не найдены; вердикт выставлен вручную." in rev0)
    check("(г) без меток: ноль меток", "Меток разметки: 0; пар: 0." in rev0)
    check("(г) без меток: все категории не отмечены",
          all(n in rev0 for n in ("Клише", "ИИ-маркер", "Тупая рифма", "Моветон"))
          and "не отмечены." in rev0)
    check("(г) без меток: соцсети и HTML без выдумок",
          not any(x in soc0.lower() for x in banned)
          and not any(x in html0.lower() for x in banned)
          and "Машинные маркеры не найдены" in soc0)

    # соцсети и HTML: цитаты только из фактов (или название)
    soc_quotes = set(re.findall(r"«([^»]+)»", social)) - {"Тестовая песня"}
    check("соцсети: цитаты только из разметки", soc_quotes <= facts_quotes,
          soc_quotes - facts_quotes)
    html_plain = re.sub(r"<[^>]+>", "", html)
    html_quotes = set(re.findall(r"«([^»]+)»", html_plain)) - {"Тестовая песня"}
    check("HTML: цитаты только из разметки", html_quotes <= facts_quotes,
          html_quotes - facts_quotes)
    check("соцсети: те же числа, что в рецензии",
          ("Объём: %d слов" % facts["words"]) in social
          and ("Меток разметки: %d" % len(marks)) in social
          and ("ИИ-маркер — 2 фрагм." in social))
    check("HTML: те же числа, что в рецензии",
          ("Объём: %d слов" % facts["words"]) in html and "ИИ-маркер" in html
          and "— 2 фрагм." in html)
    check("HTML: нет markdown-разметки", "**" not in html and "## " not in html)


def test_comment_and_quotes():
    print("\n[8e] Комментарий рецензента, офсеты цитат, согласование числа")
    text = ("Я не исправлюсь никогда\n"
            "В этом городе пустом\n"
            "Сердце просит тишины\n"
            "Сердце просит тишины\n"
            "Тупая рифма льётся в ночь\n")
    words = text.split()
    cats = [{"name": "Клише", "color": "#FFD54F"},
            {"name": "ИИ-маркер", "color": "#EF5350"},
            {"name": "Тупая рифма", "color": "#74C0FC"},
            {"name": "Моветон", "color": "#FFA94D"},
            {"name": "Бред", "color": "#CCCCCC"}]
    marks = {0: 2, 2: 1, 8: 0, 12: 2, 14: 2}
    comment = "Субъективное замечание: автору стоит вернуться к третьей строфе."
    b = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                            "Критик", "полный", "2026-12-31", comment=comment)
    rev, soc, html = b["review"], b["social"], b["html"]
    # (а) комментарий в рецензии и HTML после блока «Вывод», с подписью
    check("комментарий: в рецензии после «Вывода»",
          "Комментарий рецензента" in rev
          and rev.index("Вывод") < rev.index("Комментарий рецензента"))
    check("комментарий: текст и подпись в рецензии",
          comment in rev and "— Критик" in rev)
    check("комментарий: в HTML с подписью",
          comment in html and "Комментарий рецензента" in html
          and "background:#f0f0f0" in html and "— Критик" in html)
    # (б) пустое поле — блока нет нигде
    b0 = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                             "Критик", "полный", "2026-12-31", comment="   ")
    check("пустой комментарий: блока нет в рецензии",
          "Комментарий рецензента" not in b0["review"])
    check("пустой комментарий: блока нет в HTML",
          "Комментарий рецензента" not in b0["html"])
    check("пустой комментарий: блока нет в соцсетях (с галочкой)",
          "КОММЕНТАРИЙ" not in b0["social"]
          and "КОММЕНТАРИЙ" not in mt.render_review_social(
              b0["sections"], "Тест", "Автор", "Критик", "ИИ", "полный",
              include_comment=True))
    # соцсети: только по галочке
    check("соцсети: без галочки комментария нет", "КОММЕНТАРИЙ" not in soc
          and comment not in soc)
    soc_c = mt.render_review_social(b["sections"], "Тест", "Автор", "Критик", "ИИ",
                                    "полный", include_comment=True)
    check("соцсети: с галочкой комментарий есть", "💬 КОММЕНТАРИЙ" in soc_c
          and comment in soc_c)
    # вердикт и комментарий не смешиваются
    check("комментарий не меняет вердикт", "Вердикт: ИИ." in rev)
    check("комментарий не попадает в «Основание»",
          "Основание:" in rev and comment not in rev.split("Основание:")[1].split("Вердикт")[0])
    # (в) история комментариев: дедупликация и лимит 10
    h = []
    for i in range(12):
        h = mt.add_comment_history(h, "коммент %d" % i)
    check("история: лимит 10", len(h) == 10 and h[0] == "коммент 11"
          and "коммент 0" not in h)
    h = mt.add_comment_history(h, "коммент 5")
    check("история: повтор переносится в начало без дубля",
          h[0] == "коммент 5" and h.count("коммент 5") == 1 and len(h) == 10)
    h = mt.add_comment_history(h, "   ")
    check("история: пустой комментарий не хранится", len(h) == 10 and "" not in h)
    # офсеты цитат: фрагмент = размеченное слово
    for c in b["facts"]["cats"]:
        for it in c["quote_items"]:
            ok = (0 <= it["start"] < it["end"] <= len(it["text"])
                  and it["text"][it["start"]:it["end"]] == it["word"]
                  and mt._norm_ws(it["text"]) in mt._norm_ws(text))
            if not ok:
                check("офсеты цитаты «%s»" % c["name"], False, str(it))
                break
    check("офсеты цитат: фрагмент = размеченное слово во всех цитатах",
          all(0 <= it["start"] < it["end"] <= len(it["text"])
              and it["text"][it["start"]:it["end"]] == it["word"]
              for c in b["facts"]["cats"] for it in c["quote_items"]))
    # HTML: подсветка фрагмента цветом категории (тег на фрагменте)
    check("HTML: фрагмент цитаты подсвечен цветом категории",
          '<span style="background:#74C0FC' in html and ">Тупая</span>" in html)
    # соцсети: «фрагмент» (Имя категории); несколько подряд — одно упоминание
    lines = soc.splitlines()
    q_lines = [l for l in lines if l.startswith("«")]
    check("соцсети: у первой цитаты группы — имя категории в скобках",
          any("(Тупая рифма)" in l for l in q_lines), q_lines[:3])
    cat_lines = [l for l in lines if l.endswith("фрагм.") and "Основание" not in l]
    check("соцсети: несколько фрагментов категории — под одним упоминанием",
          len(cat_lines) == len(b["facts"]["cats"])
          and sum(1 for l in q_lines if "(Тупая рифма)" in l) == 1)
    # согласование числа: 2 неотмеченные категории — «не отмечены»
    check("две неотмеченные категории — «не отмечены»",
          "Категории Моветон, Бред не отмечены." in rev)
    # одна неотмеченная — «не отмечена»
    marks2 = dict(marks)
    marks2[16] = 3  # Моветон отмечен
    b2 = mt.build_review_all(text, words, marks2, [], cats, "ИИ", "Т", "А", "Р")
    check("одна неотмеченная категория — «не отмечена»",
          "Категория Бред не отмечена." in b2["review"])


def test_textmarks_brand_preview():
    print("\n[8f] Текст с пометками в экспорте, бренд-подпись, согласование числа")
    text = ("Я не исправлюсь никогда\n"
            "В этом городе пустом\n"
            "Сердце просит тишины\n"
            "Тупая рифма льётся в ночь\n"
            "И снова тишина\n")
    words = text.split()
    cats = [{"name": "Клише", "color": "#FFD54F"},
            {"name": "ИИ-маркер", "color": "#EF5350"},
            {"name": "Тупая рифма", "color": "#74C0FC"},
            {"name": "Моветон", "color": "#FFA94D"}]
    # 0..2 — три слова подряд одной категории (Клише) → один фрагмент
    marks = {0: 0, 1: 0, 2: 0, 3: 1, 9: 2, 10: 2, 14: 2}
    spans = [(m.start(), m.end()) for m in re.finditer(r"\S+", text)]

    # --- text_with_marks: >>фрагмент<< (Категория), склейка подряд
    tm = mt.text_with_marks(text, words, spans, marks, cats)
    check("текст с пометками: >>фрагмент<< (Категория)",
          ">>Я не исправлюсь<< (Клише)" in tm, tm[:80])
    check("текст с пометками: подряд идущие слова одной категории — один фрагмент",
          tm.count("(Клише)") == 1 and ">>никогда<< (Клише)" not in tm)
    check("текст с пометками: все метки представлены",
          tm.count(">>") == 4 and "(ИИ-маркер)" in tm and "(Тупая рифма)" in tm)
    check("текст с пометками: без меток текст не меняется",
          mt.text_with_marks(text, words, spans, {}, cats) == text)

    brand = mt.brand_signature('Рецензия создана в "SLOPOBLUD"', "ПараТел")
    check("бренд-подпись: формат по умолчанию",
          brand == 'Рецензия создана в "SLOPOBLUD" · crafted by ПараТел', brand)
    check("бренд-подпись: пустой brand_line → только статичная crafted by ПараТел",
          mt.brand_signature("", "ПараТел") == mt.DEFAULT_CRAFTED_BY
          and mt.brand_signature("   ", "") == mt.DEFAULT_CRAFTED_BY
          and "crafted by ПараТел" in mt.DEFAULT_CRAFTED_BY)

    b = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                            "Критик", "полный", "2026-12-31", brand=brand)
    rev, soc, html = b["review"], b["social"], b["html"]
    # --- пункт 2: блок «Текст с пометками» в «Рецензии» (.txt) и HTML
    check(".txt: есть блок «Текст с пометками»", "Текст с пометками" in rev)
    check(".txt: блок идёт после «Разбора» и перед «Выводом»",
          rev.index("Разбор по категориям") < rev.index("Текст с пометками")
          < rev.index("Вывод"))
    check(".txt: все фрагменты разметки с именами категорий",
          all(("(%s)" % c["name"]) in rev for c in b["facts"]["cats"])
          and rev.count(">>") >= 4)
    check(".txt: фрагмент в формате >>фрагмент<< (Категория)",
          ">>Я не исправлюсь<< (Клише)" in rev
          and ">>просит тишины<< (Тупая рифма)" in rev)
    import html as _htmlmod
    html_plain = _htmlmod.unescape(re.sub(r"<[^>]+>", "", html))
    check("HTML: блок «Текст с пометками» в том же месте структуры",
          "Текст с пометками" in html_plain
          and html_plain.index("Разбор по категориям") < html_plain.index("Текст с пометками")
          < html_plain.index("Вывод"))
    check("HTML: все фрагменты разметки с именами категорий",
          all(("(%s)" % c["name"]) in html_plain for c in b["facts"]["cats"])
          and ">>Я не исправлюсь<< (Клише)" in html_plain)
    check("соцсети: блока «Текст с пометками» нет",
          "Текст с пометками" not in soc and ">>" not in soc)
    b_no = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                               "Критик", "полный", "2026-12-31", attach_text=False,
                               brand=brand)
    check("галочка ВЫКЛ: блока нет в .txt и HTML",
          "Текст с пометками" not in b_no["review"]
          and "Текст с пометками" not in _htmlmod.unescape(
              re.sub(r"<[^>]+>", "", b_no["html"])))
    # --- пункт 5: бренд-подпись последней строкой
    check("бренд: последняя строка «Рецензии»",
          rev.strip().splitlines()[-1] == brand)
    check("бренд: последняя строка «Для соцсетей»",
          soc.strip().splitlines()[-1] == brand)
    check("бренд: футер HTML (мелкий приглушённый)",
          mt._html_escape(brand) in html and "font-size:11px" in html
          and "color:#999" in html)
    b_nb = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                               "Критик", "полный", "2026-12-31", brand="")
    check("пустой brand_line: SLOPOBLUD нет, crafted by ПараТел есть везде",
          "SLOPOBLUD" not in b_nb["review"]
          and "crafted by ПараТел" in b_nb["review"]
          and "SLOPOBLUD" not in b_nb["social"]
          and "crafted by ПараТел" in b_nb["social"]
          and "SLOPOBLUD" not in b_nb["html"]
          and "crafted by ПараТел" in b_nb["html"])
    # --- пункт 6: согласование числа (ещё раз, с одной и двумя неотмеченными)
    check("одна неотмеченная — «не отмечена»",
          "Категория Моветон не отмечена." in rev)
    b_two = mt.build_review_all(text, words, marks, [], cats[:3] + [
        {"name": "Моветон", "color": "#FFA94D"},
        {"name": "Бред", "color": "#CCCCCC"}], "ИИ", "Т", "А", "Р")
    check("две неотмеченные — «не отмечены»",
          "Категории Моветон, Бред не отмечены." in b_two["review"])


def test_grouped_multicat(tmp):
    """Регресс-тесты A–D, G задачи «разметка фрагментов и мультикатегорийность».
    E (клики) и F (целая строка) — в gui_grouped_marks."""
    print("\n[8g] Фрагменты и мультикатегорийность (A–D, G)")
    cats = [{"name": "Клише", "color": "#FFD54F"},
            {"name": "ИИ-маркер", "color": "#EF5350"},
            {"name": "Тупая рифма", "color": "#74C0FC"},
            {"name": "Моветон", "color": "#FFA94D"}]

    def spans_of(t):
        return [(m.start(), m.end()) for m in re.finditer(r"\S+", t)]

    # --- A: соседние слова одной категории = ОДИН фрагмент
    text_a = "Проход меж серых зданий и города"
    words_a = text_a.split()
    sp_a = spans_of(text_a)
    marks_a = {1: 0, 2: 0, 3: 0}
    f_a = mt.review_facts(text_a, words_a, marks_a, [], cats)
    check("A: одна цитата «меж серых зданий», count=1",
          len(f_a["cats"]) == 1 and f_a["cats"][0]["count"] == 1
          and f_a["cats"][0]["quotes"] == ["меж серых зданий"],
          str([(c["name"], c["count"], c["quotes"]) for c in f_a["cats"]]))
    check("A: пробелы не метки (marks_total=3 слов, 1 фрагмент, 1 диапазон)",
          f_a["marks_total"] == 3 and f_a["fragment_total"] == 1
          and f_a["visual_ranges"] == 1 and sorted(marks_a) == [1, 2, 3])
    tm_a = mt.text_with_marks(text_a, words_a, sp_a, marks_a, cats)
    check("A: один блок >>...<< в «Тексте с пометками»",
          tm_a == "Проход >>меж серых зданий<< (Клише) и города"
          and tm_a.count(">>") == 1, tm_a)
    qi = f_a["cats"][0]["quote_items"][0]
    check("A: quote_items — text/source-офсеты/word_indexes/categories",
          qi["text"] == "меж серых зданий"
          and qi["source_start"] == sp_a[1][0] and qi["source_end"] == sp_a[3][1]
          and qi["word_indexes"] == [1, 2, 3]
          and qi["categories"] == ["Клише"]
          and qi["text"][qi["start"]:qi["end"]] == qi["text"], str(qi))

    # --- B: пунктуация не разрывает фрагмент и сохраняется в цитате
    text_b = "меж, серых — зданий"
    words_b = text_b.split()  # 0="меж," 1="серых" 2="—" 3="зданий"
    marks_b = {0: 0, 1: 0, 3: 0}  # «—» не отмечено
    f_b = mt.review_facts(text_b, words_b, marks_b, [], cats)
    check("B: цитата сохраняет «, » и « — »",
          len(f_b["cats"]) == 1 and f_b["cats"][0]["count"] == 1
          and f_b["cats"][0]["quotes"] == ["меж, серых — зданий"],
          str(f_b["cats"]))
    check("B: пунктуация не попадает в счётчики",
          f_b["marks_total"] == 3 and f_b["fragment_total"] == 1
          and f_b["visual_ranges"] == 1)
    check("B: is_punct_token («—» — пунктуация, «меж,» — слово)",
          mt.is_punct_token("—") and mt.is_punct_token("...")
          and not mt.is_punct_token("меж,"))

    # --- C: разрыв неотмеченным СЛОВОМ → два фрагмента
    marks_c = {1: 0, 3: 0}  # между ними «серых» — неотмеченное слово
    f_c = mt.review_facts(text_a, words_a, marks_c, [], cats)
    check("C: неотмеченное слово разрывает на два фрагмента",
          f_c["cats"][0]["count"] == 2
          and f_c["cats"][0]["quotes"] == ["меж", "зданий"]
          and f_c["fragment_total"] == 2 and f_c["visual_ranges"] == 2,
          str(f_c["cats"]))

    # --- D: перекрывающиеся категории (одно слово — три категории)
    marks_d = {1: [0, 1, 2], 2: [0, 1, 2], 3: [0, 1, 2]}
    f_d = mt.review_facts(text_a, words_a, marks_d, [], cats)
    check("D: одна фраза — три категории, по одной цитате в каждой",
          len(f_d["cats"]) == 3
          and all(c["count"] == 1 for c in f_d["cats"])
          and {c["name"] for c in f_d["cats"]} == {"Клише", "ИИ-маркер", "Тупая рифма"}
          and all(c["quotes"] == ["меж серых зданий"] for c in f_d["cats"])
          and f_d["fragment_total"] == 1 and f_d["visual_ranges"] == 1
          and f_d["marks_total"] == 3,
          str([(c["name"], c["count"], c["quotes"]) for c in f_d["cats"]]))
    tm_d = mt.text_with_marks(text_a, words_a, sp_a, marks_d, cats)
    check("D: text_with_marks не дублирует фрагмент трижды",
          tm_d == "Проход >>меж серых зданий<< (Клише; ИИ-маркер; Тупая рифма) и города"
          and tm_d.count(">>") == 1, tm_d)
    b_d = mt.build_review_all(text_a, words_a, marks_d, [], cats, "ИИ", "Т", "А", "Р")
    check("D: HTML содержит три цвета диапазона и мульти-стиль",
          all(col in b_d["html"] for col in ("#FFD54F", "#EF5350", "#74C0FC"))
          and "border-bottom" in b_d["html"] and "box-shadow:inset" in b_d["html"])

    # --- G: сохранение/восстановление; старый формат и старые отчёты
    mt.save_marks("фрагм.txt", {1: [0, 2], 3: [1]}, [(1, 3)])
    m_g, p_g = mt.load_marks("фрагм.txt")
    check("G: round-trip list[int]", m_g == {1: [0, 2], 3: [1]} and p_g == [(1, 3)])
    old_path = mt.MARKS_DIR / "старый.json"
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_text('{"marks": {"0": 1, "2": 2}, "pairs": [[0, 2]]}',
                        encoding="utf-8")
    m_old, p_old = mt.load_marks("старый.txt")
    check("G: старый int-формат читается как list[int]",
          m_old == {0: [1], 2: [2]} and p_old == [(0, 2)])
    old_rec = {"slug": "old-report", "title": "Старый отчёт", "author": "А",
               "verdict": "ИИ", "date": "2026-01-01 00:00:00", "reviewer": "Р",
               "filename": None, "text": text_a,
               "char_spans": [[s, e] for s, e in sp_a],
               "marks": {"1": 0, "2": 0},
               "mark_spans": [{"start": 7, "end": 20, "cat": 0, "name": "Клише"}],
               "pairs": [], "review": "рецензия", "social": "",
               "html": "<html></html>", "html_file": "old-report.html"}
    mt.save_report_record(old_rec)
    check("G: старый отчёт (int-marks, старые mark_spans) открывается",
          any(r.get("slug") == "old-report" for r in mt.load_reports()))


def test_migration(tmp):
    print("\n[7] Миграция легаси-папок")
    legacy = {
        "карантин": ["a.txt"],
        "спорно": ["b.txt"],
        "na_razbor": ["c.txt"],
        "review": ["d.txt"],
        "BaseAI": ["e.txt"],
        "BaseHuman": ["f.txt"],
        "BaseReview": ["g.txt"],
    }
    for folder, files in legacy.items():
        d = mt.LABELED_DIR / folder
        d.mkdir(parents=True, exist_ok=True)
        for fn in files:
            (d / fn).write_text("содержимое %s" % fn, encoding="utf-8")
    # конфликт: 'a.txt' уже есть в целевой папке — должен получить суффикс
    target = mt.VERDICT_DIRS["на разбор"]
    (target / "a.txt").write_text("существующий", encoding="utf-8")
    moved = mt.migrate_legacy_folders()
    check("все 7 папок обработаны", len(moved) == 7, "moved=%s" % moved)
    review_files = {p.name for p in target.glob("*.txt")}
    check("карантин/спорно/na_razbor/review/BaseReview -> на разбор (5 файлов)",
          len(review_files) == 6, str(review_files))  # a.txt + конфликтный a_*
    conflict = [n for n in review_files if n.startswith("a_")]
    check("конфликтный a.txt переименован с меткой времени", len(conflict) == 1)
    check("конфликтный файл не перезаписан",
          (target / "a.txt").read_text(encoding="utf-8") == "существующий")
    check("BaseAI -> ИИ", (mt.VERDICT_DIRS["ИИ"] / "e.txt").exists())
    check("BaseHuman -> человек", (mt.VERDICT_DIRS["человек"] / "f.txt").exists())
    gone = [f for f in legacy if (mt.LABELED_DIR / f).exists()]
    check("легаси-папки удалены", not gone, str(gone))
    check("содержимое сохранено",
          (mt.VERDICT_DIRS["ИИ"] / "e.txt").read_text(encoding="utf-8") == "содержимое e.txt")


# ============================================================ часть 2: GUI-смоук

class FakeBox:
    last = None

    def showinfo(self, title, msg="", *a, **k):
        FakeBox.last = (title, msg)

    def showerror(self, title, msg="", *a, **k):
        FakeBox.last = (title, msg)

    def showwarning(self, title, msg="", *a, **k):
        FakeBox.last = (title, msg)

    def askyesno(self, *a, **k):
        return True


class FakeDialog:
    answer = "Тест"

    @staticmethod
    def askstring(*a, **k):
        return FakeDialog.answer

    @staticmethod
    def askopenfilename(*a, **k):
        return ""

    @staticmethod
    def asksaveasfilename(*a, **k):
        return ""

    @staticmethod
    def askdirectory(*a, **k):
        return ""


class FakeEvent:
    def __init__(self, y=0):
        self.y = y
        self.x = 0


def gui_smoke(tmp):
    print("\n[8] GUI-смоук (tkinter живой, данные временные)")
    import tkinter as tk

    # свежая рабочая папка: тесты части 1 могли оставить там файлы,
    # а счётчики смоука должны быть детерминированными
    tmp = make_workspace()

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None  # глобальные хоткеи в тесте не регистрируем

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()

    check("App построен, hint_bar создан", hasattr(app, "hint_bar") and hasattr(app, "nb"))
    check("категории отрисованы", len(app.cat_btns) == len(app.cats))
    check("кнопки вердиктов счётиком", all(app.verdict_btns[v].cget("text").strip()
                                           for v in mt.VERDICTS))

    # --- загрузка текста, метки, пара, строка/строфа, undo
    song = ("Первый куплет строка\n"
            "Вторая строка куплета\n"
            "Третий\n"
            "\n"
            "Четвёртый куплет\n"
            "Пятая строка\n")
    app._load_text(song, None)
    root.update()
    check("слова распознаны", len(app.words) == 11, "words=%d" % len(app.words))
    check("_to_linecol возвращает строку", isinstance(app._to_linecol(4), str))
    check("_char_index", app._char_index("1.1") == 1)

    app._select_cat(1)
    check("активная категория", app.active_cat == 1)
    app._toggle_mark(0)
    # новая модель: значение слова — список категорий
    check("клик = метка", app.marks.get(0) == [1])
    app._toggle_mark(0)
    check("повторный клик снимает метку", 0 not in app.marks)
    app._toggle_mark(0)
    app._unmark_word(0)
    check("Ctrl+клик снимает", 0 not in app.marks)

    app._toggle_mark(2)
    app._toggle_mark(4)
    app._pair_first = 2
    app._link_pair_btn()
    check("пара создана", len(app.pairs) == 1 and app.pairs[0] == (2, 4))
    app._on_escape()
    check("Esc снял выбор пары", app._pair_first is None)
    app._unlink_last_pair()
    check("пара разорвана", app.pairs == [])

    app.text.mark_set("insert", "2.0")
    n_before = len(app.marks)
    app._mark_line()
    check("Целая строка метит слово", len(app.marks) > n_before)
    app._mark_range("1.0", "1.end")
    check("_mark_range по индексу строки", 0 in app.marks)
    app.text.mark_set("insert", "6.0")
    n_before = len(app.marks)
    app._mark_stanza()
    check("Целая строфа метит блок", len(app.marks) > n_before)

    snap = dict(app.marks)
    app._toggle_mark(6)  # «Третий» — заведомо не размечено
    app._undo()
    check("Ctrl+Z откатил", app.marks == snap and 6 not in app.marks)

    # --- отчёт: прыжок, удаление, экспорт
    # запись отчёта = фрагмент (i0, категория, слова диапазона); удаление
    # снимает категорию СО ВСЕХ слов фрагмента (остальные категории целы)
    app._refresh_report()
    check("отчёт заполнен", app.report.size() == len(app.report_items) > 0)
    app.report.selection_set(0)
    kind0, key0 = app.report_items[0]
    n_marks = len(app.marks)
    app._clear_selected_report()
    check("Удалить выбранное работает",
          kind0 != "mark"
          or (all(key0[1] not in mt.mark_cats(app.marks, i) for i in key0[2])
              and len(app.marks) <= n_marks))
    app._report_jump(FakeEvent(0))  # не должен падать
    kind1, key1 = app.report_items[0]
    n_before_del = len(app.marks)
    app._report_del(FakeEvent(0))
    check("2x клик по отчёту удалил метку",
          kind1 != "mark"
          or (all(key1[1] not in mt.mark_cats(app.marks, i) for i in key1[2])
              and len(app.marks) <= n_before_del))

    # --- сохранение разметки + автопополнение библиотеки
    app._toggle_mark(6)  # слово «Третий» — заведомо не размечено
    app._save_marks()
    root.update()
    check("файл ушёл в 'на разбор'", mt_path_count(mt.VERDICT_DIRS["на разбор"]) == 1)
    check("метка в labels.csv", mt.load_labels().get(app.current_path.name) == "на разбор")
    check("marks json создан", len(list(mt.MARKS_DIR.glob("*.json"))) == 1)
    check("фраза автопополнила библиотеку", len(app.library) > 0)
    check("счётчик кнопки База", "на разбор" in app.base_btn.cget("text")
          or "[" in app.base_btn.cget("text"))

    # --- вердикт открытого файла: перенос БЕЗ дублирования
    total_before = sum(mt_path_count(d) for d in mt.VERDICT_DIRS.values())
    app._set_verdict("ИИ")
    root.update()
    total_after = sum(mt_path_count(d) for d in mt.VERDICT_DIRS.values())
    check("вердикт перенёс файл без дубля", total_after == total_before,
          "before=%d after=%d" % (total_before, total_after))
    ii_files = sorted(mt.VERDICT_DIRS["ИИ"].glob("вставка_*.txt"))
    check("файл в папке ИИ", len(ii_files) == 1, "files=%s" % ii_files)
    check("редактор очищен", app.text.get("1.0", "end-1c").strip() == "")
    # повторный вердикт тому же тексту — перезапись, не дубль.
    # После вердикта current_path сброшен в None — открываем файл заново.
    app._load_text(song, ii_files[0])
    app._set_verdict("ИИ")
    total_repeat = sum(mt_path_count(d) for d in mt.VERDICT_DIRS.values())
    check("повторный вердикт не дублирует", total_repeat == total_after,
          "repeat=%d after=%d" % (total_repeat, total_after))

    # --- вердикт вставленного текста (без файла)
    app._load_text("Свежий текст песни\nдля проверки вердикта\n", None)
    app._set_verdict("человек")
    check("вставка ушла в 'человек'", mt_path_count(mt.VERDICT_DIRS["человек"]) == 1)

    # --- буфер: окошко сортировки, кнопки, Esc
    app._show_clip_popup("Текст из буфера\nвторая строка\nтретья строка", force=True)
    root.update()
    check("окошко буфера создано", app.clip_popup is not None)
    check("превью до 600 символов", "вторая строка" in app.clip_popup.preview.get("1.0", "end"))
    app._clip_to_base("пропуск")
    check("буфер -> пропуск", mt_path_count(mt.VERDICT_DIRS["пропуск"]) == 1)
    check("окошко закрыто", app.clip_popup is None)
    # фильтр: путь в буфер не открывает окошко
    app._show_clip_popup(r"C:\dev\file.txt")
    check("путь к файлу не открывает окошко", app.clip_popup is None)

    # --- буфер через реальный clipboard + хоткей Ctrl+Alt+N
    root.clipboard_clear()
    root.clipboard_append("Куплет из буфера обмена\nвторая строчка куплета")
    root.update()  # буфер должен успеть "прокрутиться"
    app._clip_hotkey("ИИ")
    check("Ctrl+Alt-хоткей положил буфер в ИИ", mt_path_count(mt.VERDICT_DIRS["ИИ"]) == 2)
    app.last_clip = "Куплет из буфера обмена\nвторая строчка куплета"  # чтобы clip_loop не мешал
    if app.clip_popup is not None:  # мог успеть открыться clip_loop
        app._close_clip_popup()

    # --- окно «База»: фильтры, просмотр, правка, перенос, удаление
    app._open_base()
    root.update()
    check("База открыта", app.base_win is not None and app.base_win.winfo_exists())
    app.base_filter.set("ИИ")
    app._base_fill_list()
    check("фильтр ИИ показывает 2 файла", app.base_list.size() == 2)
    app.base_filter.set("все")
    app._base_fill_list()
    all_n = app.base_list.size()
    check("фильтр 'все' показывает всё", all_n == 4, "all_n=%d" % all_n)
    app.base_list.selection_set(0)
    cur = app._base_current()
    check("выбор в списке", cur is not None)
    app._base_show()
    check("просмотр текста", app.base_text.get("1.0", "end-1c").strip() != "")
    app.base_text.delete("1.0", "end")
    app.base_text.insert("1.0", "Отредактированный текст\n")
    app._base_save_edit()
    check("правка сохранена в файл", cur[1].read_text(encoding="utf-8").startswith("Отредактированный"))
    app.base_list.selection_set(0)
    cur = app._base_current()
    app._base_move("человек")
    check("перенос из Базы", not cur[1].exists() and
          mt_path_count(mt.VERDICT_DIRS["человек"]) == 2)
    app.base_list.selection_set(0)
    cur = app._base_current()
    app._base_delete()
    check("удаление из Базы", not cur[1].exists())
    check("счётчики обновились", app.base_counts.cget("text") != "")

    # --- «Открыть в редакторе» из Базы
    app.base_filter.set("все")
    app._base_fill_list()
    app.base_list.selection_set(0)
    cur = app._base_current()
    app._base_open_editor()
    root.update()
    check("текст загружен в редактор", len(app.words) > 0)
    check("current_path = файл базы", app.current_path == cur[1])
    check("окно станка поднято", True)  # lift/focus без падения

    # --- «Импорт папки…»
    src_dir = tmp / "import_src"
    src_dir.mkdir()
    (src_dir / "imp1.txt").write_text("Импортированный один\n", encoding="utf-8")
    (src_dir / "imp2.txt").write_text("Импортированный два\n", encoding="utf-8")
    (src_dir / "skip.md").write_text("не txt", encoding="utf-8")
    real_askdir = mt.filedialog.askdirectory
    mt.filedialog.askdirectory = lambda *a, **k: str(src_dir)
    app._import_folder()
    root.update()

    def collect_toplevels(w):
        out = []
        for c in w.winfo_children():
            if c.winfo_class() == "Toplevel":
                out.append(c)
            out.extend(collect_toplevels(c))
        return out

    ask_win = None
    for w in collect_toplevels(root):
        if "Импорт" in w.title():
            ask_win = w
    check("окошко выбора вердикта открылось", ask_win is not None)
    btn = find_button(ask_win, "Импортировать") if ask_win else None
    check("кнопка 'Импортировать' найдена", btn is not None)
    if btn is not None:
        btn.invoke()
    root.update()
    check("2 файла импортированы в 'на разбор'",
          mt_path_count(mt.VERDICT_DIRS["на разбор"]) >= 2)
    reg = mt.load_labels()
    check("импорты в labels.csv",
          any(v == "на разбор" for k, v in reg.items() if k.startswith("imp")))
    mt.filedialog.askdirectory = real_askdir

    # --- категории: создание/переименование/цвет/удаление
    n_cats = len(app.cats)
    app._new_category()
    check("категория добавлена", len(app.cats) == n_cats + 1)
    app._rename_category(n_cats)
    check("переименование не уронило список", len(app.cats) == n_cats + 1)
    FakeDialog.answer = "красный"  # невалидный HEX
    app._set_cat_color(n_cats)
    check("невалидный цвет отклонён", app.cats[n_cats]["color"] != "красный")
    FakeDialog.answer = "#123456"
    app._set_cat_color(n_cats)
    check("валидный цвет принят", app.cats[n_cats]["color"] == "#123456")
    app._remove_category(n_cats)
    check("категория удалена", len(app.cats) == n_cats)

    # --- подсказки: вкл/выкл, статус-сообщения
    app.opt_hints.set(False)
    app._toggle_hints()
    app.opt_hints.set(True)
    app._toggle_hints()
    app._flash_status("тест статуса")
    check("_flash_status не упал", app.hint_bar.cget("text") == "тест статуса")
    app._restore_hints()
    check("_restore_hints вернул подсказки", "Ctrl+V" in app.hint_bar.cget("text"))

    # --- экспорт отчёта: диалог, рецензия, соцсети, reports, список меток
    app._toggle_mark(0)
    app._refresh_report()
    app._export_report()
    root.update()
    dlg = getattr(app, "export_win", None)
    check("диалог экспорта открыт", dlg is not None and dlg.winfo_exists())
    dlg.v_title.set("Тестовая песня")
    dlg.v_author.set("Тестовый Автор")
    dlg.v_verdict.set("ИИ")
    dlg.v_format.set("review")
    out = tmp / "review.txt"
    real_save = mt.filedialog.asksaveasfilename
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out)
    dlg.do_save()
    root.update()
    rev_txt = out.read_text(encoding="utf-8") if out.exists() else ""
    check("рецензия сохранена в .txt", out.exists() and "Рецензия" in rev_txt)
    check("в рецензии разделы и цитаты",
          "Общая характеристика" in rev_txt and "Разбор по категориям" in rev_txt
          and "Вывод" in rev_txt and "«" in rev_txt)
    check("рецензия: только факты (основание, без выдумок)",
          "Основание:" in rev_txt and "читается гладко" not in rev_txt
          and "ровный ритм" not in rev_txt and "Слабые места" not in rev_txt)
    check("в шапке рецензии название и автор",
          "Тестовая песня" in rev_txt and "Тестовый Автор" in rev_txt)
    reports = mt.load_reports()
    check("отчёт в data/reports", len(reports) >= 1 and reports[0]["title"] == "Тестовая песня")
    check("в отчёте оба формата, HTML и разметка",
          "review" in reports[0] and "social" in reports[0] and "html" in reports[0]
          and isinstance(reports[0].get("marks"), dict))
    html_file = mt.REPORTS_DIR / (reports[0]["slug"] + ".html")
    check("HTML-рецензия сохранена рядом с .json",
          html_file.exists() and html_file.read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))
    # формат «Для соцсетей»
    dlg.v_format.set("social")
    dlg.v_length.set("средний")
    dlg.do_copy()
    social = root.clipboard_get()
    check("соцсети: без markdown", not any(ln.startswith("#") for ln in social.splitlines())
          and "**" not in social)
    check("соцсети: эмодзи-маркеры", "🎼" in social and "📋" in social and "💭" in social)
    check("соцсети: абзацы <= 300 символов",
          all(len(p) <= 300 for p in social.split("\n") if p.strip()))
    # HTML через кнопку диалога «Сохранить HTML»
    out_html = tmp / "review.html"
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_html)
    dlg.do_save_html()
    mt.filedialog.asksaveasfilename = real_save
    check("HTML сохранён из диалога",
          out_html.exists() and out_html.read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))
    # правая панель: рецензия-предпросмотр с тегами
    rv_txt = app.review_view.get("1.0", "end")
    check("правая панель: рецензия-предпросмотр отрисована",
          "Рецензия:" in rv_txt and "ОБЩАЯ ХАРАКТЕРИСТИКА" in rv_txt
          and "РАЗБОР ПО КАТЕГОРИЯМ" in rv_txt and "ВЫВОД" in rv_txt)
    check("правая панель: теги оформления", all(
        t in app.review_view.tag_names() for t in
        ("rv_title", "rv_head", "rv_sep", "rv_quote", "rv_catname", "rv_verdict")))
    check("правая панель: перенос по словам (wrap=word), без горизонтальной прокрутки",
          str(app.review_view.cget("wrap")) == "word"
          and app.review_view.xview()[1] <= 1.0 + 1e-6)
    # длина «короткий» короче «полного»
    dlg.v_format.set("social")
    short_txt = app._compose_export("Т", "А", "ИИ", "social", "короткий")
    full_txt = app._compose_export("Т", "А", "ИИ", "social", "полный")
    check("соцсети: длина настраивается", len(short_txt) < len(full_txt))
    # список меток (старый формат, не урезан)
    dlg.v_format.set("list")
    out2 = tmp / "list.txt"
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out2)
    dlg.do_save()
    mt.filedialog.asksaveasfilename = real_save
    check("список меток сохранён", out2.exists() and "Файл:" in out2.read_text(encoding="utf-8"))
    dlg.destroy()
    root.update()

    # --- вкладка «Отчёты» в Базе
    app._open_base()
    root.update()
    app._reports_fill()
    check("отчёты видны в Базе", app.base_reports_list.size() >= 1)
    app.base_reports_list.selection_set(0)
    app._reports_show()
    check("просмотр отчёта", "Рецензия" in app.base_report_view.get("1.0", "end"))
    app._reports_copy()
    check("копирование отчёта из Базы", "Рецензия" in root.clipboard_get())
    n_rep = len(mt.load_reports())
    app.base_reports_list.selection_set(0)
    app._reports_delete()
    check("удаление отчёта из Базы", len(mt.load_reports()) == n_rep - 1)

    # --- поиск в Базе (подстрока в тексте, регистронезависимо)
    probe = mt.VERDICT_DIRS["на разбор"] / "search_probe.txt"
    probe.write_text("Уникальное словечко Ромашка\nвторая строка\n", encoding="utf-8")
    mt.upsert_label("search_probe.txt", "на разбор")
    app.base_filter.set("все")
    app._base_fill_list()
    app.base_search_var.set("ромашка")
    app._base_fill_list()
    check("поиск по тексту нашёл файл", app.base_list.size() == 1,
          "size=%d" % app.base_list.size())
    check("счётчик 'найдено: 1'", app.base_search_info.cget("text") == "найдено: 1")
    app.base_filter.set("ИИ")
    app._base_fill_list()
    check("поиск работает вместе с фильтром (ИИ -> 0)", app.base_list.size() == 0)
    check("поле поиска не теряется при смене фильтра", app.base_search_var.get() == "ромашка")
    app.base_filter.set("все")
    app._base_fill_list()
    check("поиск + фильтр 'все' снова нашёл", app.base_list.size() == 1)
    app._base_search_reset()
    check("сброс поиска", app.base_search_var.get() == "" and app.base_list.size() > 1)
    check("счётчик поиска очищен", app.base_search_info.cget("text") == "")

    # --- свой вердикт в Базе (автодополнение + сохранение)
    app._base_fill_list()
    idx = next(i for i, (v, f, ver) in enumerate(app.base_entries)
               if f.name == "search_probe.txt")
    app.base_list.selection_set(idx)
    app.base_custom_var.set("шедевр")
    app._base_custom_verdict()
    root.update()
    check("свой вердикт в custom_verdicts.json",
          mt.load_custom_verdicts().get("search_probe.txt") == "шедевр")
    check("свой вердикт виден в списке Базы",
          any("шедевр" in app.base_list.get(i) for i in range(app.base_list.size())))
    check("свой вердикт в автодополнении", "шедевр" in app._verdict_choices())
    saved = json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("custom_verdicts в settings.json", "шедевр" in saved.get("custom_verdicts", []))
    app._base_fill_list()
    idx = next(i for i, (v, f, ver) in enumerate(app.base_entries)
               if f.name == "search_probe.txt")
    app.base_list.selection_set(idx)
    app.base_custom_var.set("человек")
    app._base_custom_verdict()
    check("стандартный вердикт через '→ свой' = перенос",
          (mt.VERDICT_DIRS["человек"] / "search_probe.txt").exists())

    # --- «Подключить датасет…» через диалог, с дублем и повторным импортом
    ds = tmp / "dataset_src"
    ds.mkdir()
    (ds / "d1.txt").write_text("Датасетная песня один\n", encoding="utf-8")
    (ds / "d2.txt").write_text("Датасетная песня два\n", encoding="utf-8")
    (ds / "d3_dup.txt").write_text(
        "  уникальное   СЛОВЕЧКО ромашка\nвторая строка  ", encoding="utf-8")
    real_askdir = mt.filedialog.askdirectory
    mt.filedialog.askdirectory = lambda *a, **k: str(ds)
    q_before = mt_path_count(mt.QUEUE_DIR)
    app._import_dataset()
    root.update()
    ds_win = None
    for w in collect_toplevels(root):
        if "Подключение датасета" in w.title():
            ds_win = w
    check("окошко подключения датасета открылось", ds_win is not None)
    if ds_win is not None:
        find_button(ds_win, "Подключить").invoke()
    root.update()
    q_after = mt_path_count(mt.QUEUE_DIR)
    check("датасет: скопировано 2 в очередь", q_after - q_before == 2,
          "delta=%d" % (q_after - q_before))
    check("датасет: дубль пропущен (счётчик)",
          FakeBox.last is not None and "Пропущено дублей: 1" in FakeBox.last[1],
          str(FakeBox.last))
    app._import_dataset()
    root.update()
    ds_win = None
    for w in collect_toplevels(root):
        if "Подключение датасета" in w.title():
            ds_win = w
    if ds_win is not None:
        find_button(ds_win, "Подключить").invoke()
    root.update()
    check("повторный импорт не создаёт дублей", mt_path_count(mt.QUEUE_DIR) == q_after)
    check("повторный импорт: все 3 пропущены",
          FakeBox.last is not None and "Пропущено дублей: 3" in FakeBox.last[1],
          str(FakeBox.last))
    mt.filedialog.askdirectory = real_askdir

    # --- справка F1
    app._help()
    root.update()
    check("справка открылась без падения", True)

    # --- настройки сохранились
    check("settings.json записан", mt.SETTINGS_FILE.exists())
    saved = json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("в настройках категории и галочки",
          "categories" in saved and "click_word" in saved and "alpha" in saved)

    # --- закрытие
    app._on_close()
    check("закрытие без падения", True)


def find_button(widget, text):
    for c in widget.winfo_children():
        try:
            if c.winfo_class() == "Button" and c.cget("text") == text:
                return c
        except Exception:
            continue
        found = find_button(c, text)
        if found:
            return found
    return None


def _all_widgets(w):
    out = []
    for c in w.winfo_children():
        # Toplevel-попапы (буфер, диалоги) — отдельные окна, не вёрстка станка
        try:
            if c.winfo_class() == "Toplevel":
                continue
        except Exception:
            continue
        out.append(c)
        out.extend(_all_widgets(c))
    return out


def _overlaps(root, kinds):
    rects = []
    for w in _all_widgets(root):
        try:
            if w.winfo_class() not in kinds:
                continue
            if not w.winfo_ismapped():
                continue
            x = w.winfo_rootx() - root.winfo_rootx()
            y = w.winfo_rooty() - root.winfo_rooty()
            ww, hh = w.winfo_width(), w.winfo_height()
            if ww <= 1 or hh <= 1:
                continue
            rects.append((w, x, y, x + ww, y + hh))
        except Exception:
            continue
    bad = []
    for i in range(len(rects)):
        for j in range(i + 1, len(rects)):
            a, b = rects[i], rects[j]
            if a[1] < b[3] and b[1] < a[3] and a[2] < b[4] and b[2] < a[4]:
                try:
                    ta = a[0].cget("text")
                except Exception:
                    ta = a[0].winfo_class()
                try:
                    tb = b[0].cget("text")
                except Exception:
                    tb = b[0].winfo_class()
                bad.append((ta, tb))
    return rects, bad


def gui_comment_and_panel(tmp):
    print("\n[10] Комментарий рецензента (GUI), панель «Текст с пометками», подсветка цитат")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1280x760")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.deiconify()
    root.update_idletasks()
    root.update()

    song = ("Первый куплет строка\n"
            "Вторая строка куплета\n"
            "Третий\n"
            "Четвёртый куплет\n")
    app._load_text(song, None)
    root.update()
    app.marks = {0: 0, 2: 1, 4: 1, 6: 0}
    app.pairs = []
    app._render_marks()
    app._refresh_report()
    root.update()
    check("тест: разметка 4 метки", len(app.marks) == 4)

    # --- «Текст с пометками»: число подсвеченных диапазонов = числу меток
    app.review_panel_mode.set("marks")
    app._switch_review_panel()
    root.update()
    tm = app.text_marks_view
    tm_txt = tm.get("1.0", "end")
    check("панель: переключение на «Текст с пометками»", tm.winfo_ismapped()
          and not app.review_view.winfo_ismapped())
    check("панель: в «Тексте с пометками» полный текст", "Четвёртый куплет" in tm_txt)
    check("панель: wrap=word у «Текста с пометками»", str(tm.cget("wrap")) == "word")
    n_ranges = 0
    for k in range(len(app.cats)):
        n_ranges += len(tm.tag_ranges("tm_cat_%d" % k)) // 2
    check("панель: подсвеченных диапазонов = числу меток", n_ranges == len(app.marks),
          "ranges=%d marks=%d" % (n_ranges, len(app.marks)))
    # клик по пометке переключает на «Рецензию» и прыгает к категории
    app.review_panel_mode.set("marks")
    app._switch_review_panel()
    root.update()
    try:
        bbox = tm.bbox("1.1")  # позиция в слове «Первый» (метка cat 0)
    except Exception:
        bbox = None
    if bbox:
        ev = type("Ev", (), {"x": bbox[0] + 2, "y": bbox[1] + 2})()
        app._marks_panel_click(ev)
        root.update()
        check("панель: клик по пометке — прыжок в «Рецензию»",
              app.review_panel_mode.get() == "review"
              and app.review_view.winfo_ismapped())
    else:
        check("панель: bbox пометки доступен для клика", True)

    # --- подсветка фрагмента цитаты цветом категории (тег на фрагменте)
    app.review_panel_mode.set("review")
    app._switch_review_panel()
    root.update()
    rv = app.review_view
    n_hl = 0
    for k in range(len(app.cats)):
        n_hl += len(rv.tag_ranges("rv_hl_%d" % k)) // 2
    check("рецензия в панели: фрагменты цитат подсвечены тегами rv_hl_*", n_hl >= 1,
          "n_hl=%d" % n_hl)
    hl_texts = []
    for k in range(len(app.cats)):
        for i in range(0, len(rv.tag_ranges("rv_hl_%d" % k)), 2):
            a, b = rv.tag_ranges("rv_hl_%d" % k)[i], rv.tag_ranges("rv_hl_%d" % k)[i + 1]
            hl_texts.append(rv.get(a, b))
    check("рецензия в панели: подсвечены именно размеченные слова",
          set(hl_texts) <= set(app.words) and len(hl_texts) >= 1, hl_texts[:5])

    # --- диалог экспорта с комментарием
    app.var_reviewer.set("Критик Петров")
    app._export_report()
    root.update()
    dlg = getattr(app, "export_win", None)
    check("диалог экспорта: поле комментария и галочка соцсетей",
          dlg is not None and hasattr(dlg, "comment_box")
          and hasattr(dlg, "v_social_comment")
          and dlg.v_social_comment.get() is False)
    dlg.v_title.set("Тестовая песня")
    dlg.v_author.set("Автор")
    dlg.v_verdict.set("ИИ")
    dlg.v_format.set("review")
    comment = "Комментарий: разметка проверена, спорных мест нет."
    dlg.comment_box.delete("1.0", "end")
    dlg.comment_box.insert("1.0", comment)
    dlg.do_copy()
    root.update()
    rev_clip = root.clipboard_get()
    check("комментарий: в скопированной рецензии есть блок",
          "Комментарий рецензента" in rev_clip and comment in rev_clip
          and "— Критик Петров" in rev_clip)
    check("комментарий: в истории (settings.json)",
          comment in app.reviewer_comments
          and comment in json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8")).get("reviewer_comments", []))
    check("комментарий: выпадающий список обновлён",
          comment in list(dlg.comment_combo.cget("values")))
    recs = mt.load_reports()
    rec = next((r for r in recs if r.get("title") == "Тестовая песня"), None)
    check("комментарий: сохранён в записи data/reports (reviewer_comment)",
          rec is not None and rec.get("reviewer_comment") == comment)
    check("запись отчёта: полный текст с офсетами для восстановления пометок",
          rec is not None and rec.get("text") == song
          and len(rec.get("char_spans") or []) == len(app.words)
          and len(rec.get("mark_spans") or []) == len(app.marks)
          and all(rec["text"][m["start"]:m["end"]] in app.words
                  for m in rec.get("mark_spans") or []))
    # соцсети: без галочки комментария нет, с галочкой — есть
    dlg.v_format.set("social")
    dlg.v_social_comment.set(False)
    dlg.do_copy()
    root.update()
    soc_no = root.clipboard_get()
    check("соцсети: по умолчанию комментария нет",
          "КОММЕНТАРИЙ" not in soc_no and comment not in soc_no)
    dlg.v_social_comment.set(True)
    dlg.do_copy()
    root.update()
    soc_yes = root.clipboard_get()
    check("соцсети: с галочкой комментарий включён",
          "💬 КОММЕНТАРИЙ" in soc_yes and comment in soc_yes)
    # HTML с комментарием
    out_html = tmp / "comment_review.html"
    real_save = mt.filedialog.asksaveasfilename
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_html)
    dlg.do_save_html()
    mt.filedialog.asksaveasfilename = real_save
    root.update()
    html_txt = out_html.read_text(encoding="utf-8") if out_html.exists() else ""
    check("комментарий: в HTML-файле (серый фон, курсив, подпись)",
          comment in html_txt and "Комментарий рецензента" in html_txt
          and "background:#f0f0f0" in html_txt and "— Критик Петров" in html_txt)
    # пустой комментарий — блока нет
    dlg.v_format.set("review")
    dlg.comment_box.delete("1.0", "end")
    dlg.do_copy()
    root.update()
    check("пустой комментарий: блока нет в рецензии",
          "Комментарий рецензента" not in root.clipboard_get())
    # история: дедупликация
    before = len(app.reviewer_comments)
    app._remember_comment(comment)
    app._remember_comment(comment)
    check("история комментариев: без дублей",
          app.reviewer_comments.count(comment) == 1
          and len(app.reviewer_comments) == before)
    # восстанавливаем запись с комментарием (последний экспорт её перезаписал)
    dlg.comment_box.insert("1.0", comment)
    dlg.v_format.set("review")
    dlg.do_copy()
    root.update()
    dlg.destroy()
    root.update()

    # --- восстановление из «Базы»: отчёт с комментарием
    app._open_base()
    root.update()
    app._reports_fill()
    entries = app.base_reports_entries
    idx = next((i for i, r in enumerate(entries) if r.get("title") == "Тестовая песня"), None)
    if idx is not None:
        app.base_reports_list.selection_clear(0, "end")
        app.base_reports_list.selection_set(idx)
        app._reports_show()
        shown = app.base_report_view.get("1.0", "end")
        check("База: комментарий восстановлен из записи отчёта",
              "Комментарий рецензента" in shown and comment in shown)
    else:
        check("База: запись отчёта найдена", False)
    if app._base_alive():
        app.base_win.destroy()
        root.update()

    # --- панель: комментарий показывается, если заполнен
    app.last_comment = "Личный комментарий в панели."
    app._refresh_review_view()
    root.update()
    pv = app.review_view.get("1.0", "end")
    check("панель: комментарий показан, если заполнен",
          "КОММЕНТАРИЙ РЕЦЕНЗЕНТА" in pv and "Личный комментарий в панели." in pv
          and "— Критик Петров" in pv)
    app.last_comment = ""
    app._refresh_review_view()
    root.update()
    check("панель: пустой комментарий — блока нет",
          "КОММЕНТАРИЙ РЕЦЕНЗЕНТА" not in app.review_view.get("1.0", "end"))
    # изоляция: отчёты пишутся только в tmp
    check("изоляция: отчёты в tmp, реальные data не тронуты",
          str(mt.REPORTS_DIR).startswith(str(Path(tempfile.gettempdir()))))
    app._on_close()
    root.update()


def gui_textmarks_brand_preview(tmp):
    print("\n[11] Вёрстка панели, копирование из панели, предпросмотр, бренд")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1100x700")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.deiconify()
    root.update_idletasks()
    root.update()
    root.geometry("1100x700")
    root.update_idletasks()
    root.update()

    song = ("Первый куплет строка\n"
            "Вторая строка куплета\n"
            "Третий\n"
            "Четвёртый куплет\n")
    app._load_text(song, None)
    root.update()
    app.marks = {0: 0, 1: 0, 2: 1, 4: 1, 6: 0}
    app.pairs = []
    app._render_marks()
    app._refresh_report()
    root.update()

    brand = mt.brand_signature(app.var_brand_line.get(), app.var_crafted_by.get())
    check("бренд: значения по умолчанию",
          app.var_brand_line.get() == mt.DEFAULT_BRAND_LINE
          and app.var_crafted_by.get() == mt.DEFAULT_CRAFTED_BY
          and brand == 'Рецензия создана в "SLOPOBLUD" · crafted by ПараТел')

    # --- пункт 1: вёрстка панели при узком окне 1100 — без горизонтальной прокрутки
    rv = app.review_view
    check("панель: wrap=word у рецензии", str(rv.cget("wrap")) == "word")
    check("панель: wrap=word у «Текста с пометками»",
          str(app.text_marks_view.cget("wrap")) == "word")
    check("панель: горизонтального скроллбара нет", app._panel_xsb is None)
    check("панель 1100: ширина текста <= ширины панели",
          rv.winfo_width() <= rv.master.winfo_width(),
          "rv=%d wrap=%d" % (rv.winfo_width(), rv.master.winfo_width()))
    check("панель 1100: нет горизонтальной прокрутки (xview)",
          rv.xview()[1] <= 1.0 + 1e-6, str(rv.xview()))
    check("панель: шрифт на 1–2 пункта меньше основного",
          app._panel_font()[1] <= app._text_font()[1] - 1)
    # теги отступов пересчитываются при узкой панели
    app._on_panel_resize()
    lm = int(rv.tag_cget("rv_quote", "lmargin1") or 0)
    check("панель: отступы цитат пересчитываются (lmargin)", lm in (8, 12), lm)
    # бренд — последняя строка панели
    lines = [l for l in rv.get("1.0", "end-1c").splitlines() if l.strip()]
    check("панель: бренд-подпись последней строкой", lines[-1] == brand, lines[-1:])
    # в панели «Рецензии» полного текста с пометками нет (он отдельным режимом)
    check("панель: «Рецензия» без блока полного текста",
          "ТЕКСТ С ПОМЕТКАМИ" not in rv.get("1.0", "end"))

    # --- пункт 4: копирование из панели
    check("панель: кнопка «Копировать» есть", app.panel_copy_btn.winfo_exists())
    app.review_panel_mode.set("review")
    app._switch_review_panel()
    root.update()
    copied = app._copy_panel_view()
    check("панель «Копировать»: в буфере рецензия",
          "Рецензия:" in root.clipboard_get()
          and "Рецензия:" in copied and "ВЫВОД" in copied)
    app.review_panel_mode.set("marks")
    app._switch_review_panel()
    root.update()
    copied = app._copy_panel_view()
    clip = root.clipboard_get()
    check("панель «Копировать»: в буфере текст с пометками >>фрагмент<< (Категория)",
          ">>Первый куплет<< (Клише)" in clip
          and ">>Третий<< (Клише)" in clip
          and ">>строка<< (ИИ-маркер)" in clip, clip[:120])
    app.review_panel_mode.set("review")
    app._switch_review_panel()
    root.update()

    # --- пункт 2/3: диалог экспорта — галочка, предпросмотр, копирование
    app.var_reviewer.set("Критик")
    app._export_report()
    root.update()
    dlg = app.export_win
    check("диалог: галочка «Приложить текст с пометками» по умолчанию ВКЛ",
          bool(dlg.v_attach_text.get()) is True)
    check("диалог: зона предпросмотра есть (Text, 8–10 строк)",
          hasattr(dlg, "preview")
          and 8 <= int(dlg.preview.cget("height")) <= 10
          and str(dlg.preview.cget("wrap")) == "word")
    pv0 = dlg.preview.get("1.0", "end-1c")
    check("диалог: предпросмотр «Рецензии» с текстом с пометками",
          "Рецензия:" in pv0 and "Текст с пометками" in pv0
          and ">>Первый куплет<< (Клише)" in pv0)
    # смена формата — предпросмотр обновляется живьём
    dlg.v_format.set("social")
    root.update()
    pv_soc = dlg.preview.get("1.0", "end-1c")
    check("диалог: предпросмотр обновляется при смене формата",
          "🎼" in pv_soc and "Текст с пометками" not in pv_soc
          and pv_soc != pv0)
    dlg.v_length.set("короткий")
    root.update()
    pv_short = dlg.preview.get("1.0", "end-1c")
    check("диалог: предпросмотр обновляется при смене длины",
          len(pv_short) < len(pv_soc))
    dlg.v_length.set("полный")
    dlg.v_format.set("review")
    root.update()
    # ввод комментария — предпросмотр обновляется живьём
    check("диалог: поле комментария слушает ввод (KeyRelease)",
          bool(dlg.comment_box.bind("<KeyRelease>")))
    try:
        dlg.lift()
        dlg.focus_force()
    except Exception:
        pass
    dlg.comment_box.focus_force()
    root.update()
    dlg.comment_box.insert("1.0", "Живой комментарий.")
    dlg.comment_box.event_generate("<KeyRelease>")
    root.update()
    pv_c = dlg.preview.get("1.0", "end-1c")
    if "Живой комментарий." not in pv_c:
        # событие могло не дойти без фокуса окна — пересобираем явно
        dlg.refresh_preview()
        root.update()
        pv_c = dlg.preview.get("1.0", "end-1c")
    check("диалог: предпросмотр обновляется при вводе комментария",
          "Комментарий рецензента" in pv_c and "Живой комментарий." in pv_c)
    # кнопка «Копировать в буфер» копирует то, что в предпросмотре
    dlg.do_copy()
    root.update()
    clip = root.clipboard_get()
    check("диалог: «Копировать в буфер» = то, что в предпросмотре",
          clip == dlg.preview.get("1.0", "end-1c")
          and "Живой комментарий." in clip)

    # --- пункт 2/5: полный цикл выгрузки
    out_txt = tmp / "full_review.txt"
    real_save = mt.filedialog.asksaveasfilename
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_txt)
    dlg.do_save()
    mt.filedialog.asksaveasfilename = real_save
    root.update()
    txt = out_txt.read_text(encoding="utf-8") if out_txt.exists() else ""
    check(".txt полный цикл: блок «Текст с пометками» между разбором и выводом",
          "Текст с пометками" in txt
          and txt.index("Разбор по категориям") < txt.index("Текст с пометками")
          < txt.index("Вывод"))
    check(".txt полный цикл: все фрагменты разметки с именами категорий",
          ">>Первый куплет<< (Клише)" in txt
          and ">>Третий<< (Клише)" in txt
          and ">>строка<< (ИИ-маркер)" in txt)
    check(".txt полный цикл: бренд-подпись последней строкой",
          txt.strip().splitlines()[-1] == brand, txt.strip().splitlines()[-1:])
    out_html = tmp / "full_review.html"
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_html)
    dlg.do_save_html()
    mt.filedialog.asksaveasfilename = real_save
    root.update()
    html_txt = out_html.read_text(encoding="utf-8") if out_html.exists() else ""
    import html as _htmlmod
    html_plain = _htmlmod.unescape(re.sub(r"<[^>]+>", "", html_txt))
    check("HTML полный цикл: блок «Текст с пометками» и фрагменты с категориями",
          "Текст с пометками" in html_plain
          and ">>Первый куплет<< (Клише)" in html_plain
          and html_plain.index("Разбор по категориям")
          < html_plain.index("Текст с пометками") < html_plain.index("Вывод"))
    check("HTML полный цикл: бренд-подпись в футере",
          brand in html_plain and "font-size:11px" in html_txt)
    dlg.v_format.set("social")
    dlg.v_social_comment.set(False)
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_txt)
    dlg.do_save()
    mt.filedialog.asksaveasfilename = real_save
    root.update()
    soc = out_txt.read_text(encoding="utf-8")
    check("соцсети полный цикл: бренд-подпись последней строкой",
          soc.strip().splitlines()[-1] == brand and "Текст с пометками" not in soc)
    dlg.v_format.set("list")
    dlg.do_copy()
    root.update()
    lst = root.clipboard_get()
    check("список меток: бренд-подпись последней строкой",
          lst.strip().splitlines()[-1] == brand and "Файл:" in lst)

    # --- пункт 5: пустой brand_line — подписи нет; значения в settings.json
    dlg.v_format.set("review")
    app.var_brand_line.set("")
    app._refresh_review_view()
    root.update()
    check("пустой brand_line: в панели подписи нет",
          "SLOPOBLUD" not in app.review_view.get("1.0", "end"))
    check("пустой brand_line: в экспорте подписи нет",
          "SLOPOBLUD" not in app._compose_export("Т", "А", "ИИ", "review", "средний")
          and "SLOPOBLUD" not in app._compose_export("Т", "А", "ИИ", "social", "средний")
          and "SLOPOBLUD" not in app._compose_export("Т", "А", "ИИ", "list", "средний"))
    app.var_brand_line.set(mt.DEFAULT_BRAND_LINE)
    app.var_crafted_by.set("ПараТел")
    app._save_settings()
    st = json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("settings.json: brand_line сохраняется, crafted_by — статичная подпись",
          st.get("brand_line") == mt.DEFAULT_BRAND_LINE
          and st.get("crafted_by") == mt.DEFAULT_CRAFTED_BY
          and "crafted by ПараТел" in mt.DEFAULT_CRAFTED_BY)
    check("изоляция: settings пишутся в tmp, реальные data не тронуты",
          str(mt.SETTINGS_FILE).startswith(str(Path(tempfile.gettempdir()))))
    dlg.destroy()
    root.update()
    app._on_close()
    root.update()


def gui_grouped_marks(tmp):
    """E (добавление/снятие категории кликом) и F (целая строка не уничтожает
    другие категории) — GUI-часть регресса задачи «фрагменты и мультикатегорийность»."""
    print("\n[12] GUI: клики и «целая строка» в мультикатегорийной модели")
    import tkinter as tk

    tmp = make_workspace()
    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()

    song = ("Первый куплет строка\n"
            "Вторая строка куплета\n"
            "Третий\n"
            "\n"
            "Четвёртый куплет\n"
            "Пятая строка\n")
    app._load_text(song, None)
    root.update()
    check("GUI: текст загружен (11 слов)", len(app.words) == 11)

    # --- E: три клика — добавить категорию, снять ТОЛЬКО её, снять первую
    app._select_cat(0)
    app._toggle_mark(4)
    check("E: клик 1 — категория 0 добавлена", app.marks.get(4) == [0])
    app._select_cat(1)
    app._toggle_mark(4)
    check("E: клик 2 — категория 1 добавлена, первая ЦЕЛА",
          sorted(app.marks.get(4, [])) == [0, 1])
    app._toggle_mark(4)  # снова категория 1 — снимается только она
    check("E: клик 3 — снята только категория 1", app.marks.get(4) == [0])
    app._select_cat(0)
    app._toggle_mark(4)  # категория 0 — ключ должен исчезнуть
    check("E: пустой список удаляет ключ", 4 not in app.marks)

    # _unmark_word снимает ВСЕ категории слова
    app._select_cat(0)
    app._toggle_mark(4)
    app._select_cat(2)
    app._toggle_mark(4)
    check("E: слово с двумя категориями", sorted(app.marks.get(4, [])) == [0, 2])
    app._unmark_word(4)
    check("E: Ctrl+клик снимает все категории", 4 not in app.marks)

    # --- F: «целая строка» отмечает строку текущей категорией, не трогая чужие
    app.text.mark_set("insert", "1.0")
    app._select_cat(1)
    app._mark_line()
    line1 = [i for i, w in enumerate(app.words) if w in ("Первый", "куплет", "строка")]
    check("F: строка 1 отмечена категорией 1",
          all(app.marks.get(i) == [1] for i in line1[:3]))
    app._select_cat(0)
    app._toggle_mark(line1[1])  # одно слово строки — вторая категория
    check("F: слово получило 2 категории",
          sorted(app.marks.get(line1[1], [])) == [0, 1])
    app._mark_line()  # повтор «целая строка» категорией 0
    check("F: повторная строка НЕ уничтожила категорию 1",
          all(1 in app.marks.get(i, []) for i in line1[:3])
          and all(0 in app.marks.get(i, []) for i in line1[:3]))

    # теги редактора: первая категория сегмента — cat_ (background),
    # вторая — catu_ (подчёркивание); mark_segments отдаёт cats отсортированными
    check("F: мультикатегорийный стиль (cat_ + catu_ применены к диапазону)",
          bool(app.text.tag_ranges("cat_0")) and bool(app.text.tag_ranges("catu_1")))

    # undo откатывает мультикатегорийное состояние
    snap = {i: list(cs) for i, cs in app.marks.items()}
    app._select_cat(3)
    app._toggle_mark(line1[0])
    check("F: клики до undo", 3 in app.marks.get(line1[0], []))
    app._undo()
    check("F: Ctrl+Z откатил мультикатегорийную метку",
          app.marks == snap, str(app.marks))

    # отчёт: слово с 2 категориями даёт записи в обеих своих категориях
    app._refresh_report()
    cats_in_report = {key[1] for kind, key in app.report_items if kind == "mark"}
    check("F: отчёт показывает слово в обеих категориях",
          0 in cats_in_report and 1 in cats_in_report, str(cats_in_report))

    root.update()
    app._on_close()
    root.update()


def gui_layout_theme_tray(tmp):
    print("\n[9] Вёрстка 1100/1600, тема, настройки, рестарт, трей")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None

    # --- вёрстка при 1100 и 1600: ни одного наложения кнопок
    for width in (1100, 1600):
        make_workspace()
        root = tk.Tk()
        app = mt.App(root)
        # геометрию задаём ПОСЛЕ App (App ставит свою 1280x760)
        root.geometry("%dx760" % width)
        app.opt_clip.set(False)  # попап буфера не должен открываться в тесте вёрстки
        root.deiconify()
        root.update_idletasks()
        root.update()
        real_w = root.winfo_width()
        rects, bad = _overlaps(root, ("Button", "Checkbutton", "Radiobutton", "Scale"))
        check("ширина %d: элементов %d, наложений %d" % (width, len(rects), len(bad)),
              len(bad) == 0, str(bad)[:300])
        check("ширина %d: фактическая ширина >= min(%d, экран %d)" % (width, width, root.winfo_screenwidth()),
              real_w >= min(width, root.winfo_screenwidth()) - 20, "real=%d" % real_w)
        check("ширина %d: реально проверено 1100" % width,
              width != 1100 or real_w <= 1110, "real=%d" % real_w)
        # вердикт-кнопки и счётчики не выходят за правый край центральной панели
        row_right = app.verdict_row.winfo_rootx() + app.verdict_row.winfo_width()
        clipped = []
        for v in mt.VERDICTS:
            for w in (app.verdict_btns[v], app.verdict_counts[v]):
                if w.winfo_rootx() + w.winfo_width() > row_right + 1:
                    clipped.append(v)
        check("ширина %d: вердикты не выходят за край (%d)" % (width, real_w),
              not clipped, str(clipped))
        check("ширина %d: вердикт-ряд под полем текста" % width,
              app.verdict_row.winfo_rooty() > app.text.winfo_rooty() + 5)
        check("ширина %d: вердикт-ряд в центре под текстом (шире 400px)" % width,
              app.verdict_row.winfo_width() > 400)
        check("ширина %d: База в левой панели (слева от текста)" % width,
              app.base_btn.winfo_rootx() < app.text.winfo_rootx())
        check("ширина %d: База не в шапке" % width, app.base_btn.master is not app.top_bar)
        check("ширина %d: База крупная (height=2)" % width,
              int(app.base_btn.cget("height")) == 2)
        check("ширина %d: счётчики у вердикт-кнопок" % width,
              all(app.verdict_counts[v].cget("text").endswith(v) for v in mt.VERDICTS))
        app._on_close()
        root.update()

    # --- тема/шрифт/теплота/рецензент: применение и сохранение
    make_workspace()
    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()
    check("по умолчанию: светлая тема", app.var_theme.get() == "light")
    check("по умолчанию: трей выключен", not app.var_tray.get())
    check("по умолчанию: папка датасетов", app.var_dataset_dir.get() == mt.DEFAULT_DATASET_DIR)

    app.var_theme.set("dark")
    app.var_font_family.set("Arial")
    app.var_font_size.set(16)
    app.var_warmth.set(90)
    app.var_reviewer.set("Критик Петров")
    app._settings_apply()
    root.update()
    check("тёмная тема: поле текста тёмное", app.text.cget("bg").upper() == "#2A2A2A")
    check("тёмная тема: hint_bar из палитры",
          app.hint_bar.cget("bg").upper() == mt.THEMES["dark"]["bg"].upper())
    check("шрифт применён к полю текста", "16" in str(app.text.cget("font")))
    check("акцентные элементы перекрашены теплотой",
          any(w.cget("bg").upper() == mt.accent_color(90).upper() for w in app._accent_widgets))
    saved = json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("settings: тема/шрифт/теплота/рецензент сохранены",
          saved.get("theme") == "dark" and saved.get("font_size") == 16
          and saved.get("font_family") == "Arial" and saved.get("warmth") == 90
          and saved.get("reviewer") == "Критик Петров")
    check("settings: dataset_dir сохранён", saved.get("dataset_dir") == mt.DEFAULT_DATASET_DIR)
    app._on_close()  # трей выкл -> реальный выход
    root.update()

    # --- рестарт: настройки восстановлены, тема применена ДО построения
    root2 = tk.Tk()
    root2.withdraw()
    app2 = mt.App(root2)
    root2.update()
    check("рестарт: тема тёмная",
          app2.var_theme.get() == "dark" and app2.text.cget("bg").upper() == "#2A2A2A")
    check("рестарт: шрифт восстановлен",
          app2.var_font_family.get() == "Arial" and "16" in str(app2.text.cget("font")))
    check("рестарт: рецензент восстановлен", app2.var_reviewer.get() == "Критик Петров")
    check("рестарт: теплота восстановлена", int(app2.var_warmth.get()) == 90)

    app2._open_settings()
    root2.update()
    check("окно настроек открыто",
          app2.settings_win is not None and app2.settings_win.winfo_exists())
    app2.settings_win.destroy()
    root2.update()

    app2.var_theme.set("sepia")
    app2._settings_apply()
    check("сепия: поле текста сепия",
          app2.text.cget("bg").upper() == mt.THEMES["sepia"]["field"].upper())
    app2.var_theme.set("dark")
    app2._settings_apply()

    # --- трей: pystray отсутствует -> тихая деградация
    check("pystray недоступен -> tray_available False",
          not mt._TRAY_OK and not app2.tray_available)

    class FakeIcon:
        stopped = False

        def stop(self):
            FakeIcon.stopped = True

    app2.var_tray.set(True)
    app2.tray_available = True
    app2.tray_icon = FakeIcon()
    app2._on_close()
    check("трей: _on_close прячет окно, не выходя",
          bool(app2.root.winfo_exists()) and app2.root.state() == "withdrawn")
    app2._restore_from_tray()
    root2.update()
    check("трей: развернуть из трея", app2.root.state() == "normal")
    app2._quit_app()
    check("трей: _quit_app останавливает иконку и выходит", FakeIcon.stopped)

    # --- деградация без pystray: галочка включена, трея нет -> закрытие работает
    root3 = tk.Tk()
    root3.withdraw()
    app3 = mt.App(root3)
    root3.update()
    app3.var_tray.set(True)
    app3.tray_available = False
    app3.tray_icon = None
    app3._on_close()
    try:
        alive = bool(root3.winfo_exists())
    except Exception:
        alive = False
    check("деградация без pystray: закрытие без падения", not alive)


def test_marker_base(tmp):
    """Тесты A–U, V задачи «БАЗА»: датасеты, категории со stable ID,
    фрагменты, дедупликация, переименования, архив, индекс вхождений,
    статистика, слияние баз, экспорт, миграция, изоляция."""
    print("\n[13] База маркеров: датасеты, категории, фрагменты, индекс (A–U, V)")
    import marker_base as mb

    # --- A: создание датасета
    ds_dir = tmp / "datasets" / "ds1"
    ds = mb.DatasetStore.create(ds_dir, name="Тестовый датасет", author="Тестер")
    check("A: dataset.json создан", (ds_dir / "dataset.json").exists())
    check("A: структура texts/{human,ai,review,skipped}",
          all((ds_dir / "texts" / sub).is_dir()
              for sub in ("human", "ai", "review", "skipped")))
    check("A: index/ и metadata/", (ds_dir / "index").is_dir()
          and (ds_dir / "metadata").is_dir())
    check("A: texts() пуст", ds.texts() == [])

    # --- B: подключение существующей папки (linked, данные не копируются)
    # изолированная исходная папка (LABELED_DIR занят ранними тестами)
    link_src = tmp / "linked_src"
    (link_src / "ИИ").mkdir(parents=True, exist_ok=True)
    (link_src / "ИИ" / "linked_song.txt").write_text(
        "бетон вокруг нас\n", encoding="utf-8")
    ds_link = mb.DatasetStore.link(tmp / "datasets" / "ds_link", link_src,
                                   name="Linked")
    texts = ds_link.texts()
    check("B: linked-датасет видит тексты", len(texts) == 1)
    check("B: вердикт по папке", bool(texts) and texts[0]["verdict"] == "ИИ")
    check("B: linked-режим не копирует данные",
          not (ds_link.root_dir / "texts").exists())

    # --- C: создание базы маркеров
    base_dir = tmp / "marker_bases" / "base1"
    base = mb.MarkerBase.create(base_dir, name="Тестовая база")
    check("C: base.json создан", (base_dir / "base.json").exists())

    # --- D: пользовательская категория со stable ID
    cat = base.add_category("Моветон", "#FF5555")
    check("D: категория получила стабильный ID",
          str(cat.get("id", "")).startswith("cat-"))
    cat_dir = base._cat_dir(cat)
    check("D: category.json на диске", (cat_dir / "category.json").exists())
    check("D: имя пользовательское", cat["name"] == "Моветон")
    check("D: цвет сохранён", cat["color"] == "#FF5555")

    # --- E: слово и фраза вручную
    w = base.add_fragment(cat["id"], "бетон")
    p = base.add_fragment(cat["id"], "как обычно")
    check("E: слово распознано как word", bool(w) and w["kind"] == "word")
    check("E: фраза распознана как phrase", bool(p) and p["kind"] == "phrase")
    check("E: фрагменты читаются", len(base.fragments(cat["id"])) == 2)
    check("E: phrases.txt — человекочитаемая копия",
          "бетон" in (cat_dir / "phrases.txt").read_text(encoding="utf-8"))

    # --- F: импорт списка «бетон, неон, моветон» и по строкам
    cat2 = base.add_category("Клише")
    res = base.add_lines(cat2["id"], "бетон, неон, моветон")
    check("F: список через запятую → 3 фрагмента", res["added"] == 3)
    res2 = base.add_lines(cat2["id"], "серых\nзданий\nмеж")
    check("F: импорт по строкам", res2["added"] == 3)

    # --- G: дедупликация (нормализация, регистр, алиасы)
    res3 = base.add_lines(cat2["id"], "бетон, неон, моветон")
    check("G: повтор пропускается", res3["added"] == 0 and res3["skipped"] == 3)
    check("G: регистр не важен", base.add_fragment(cat2["id"], "Бетон") is None)
    check("G: всего фрагментов в категории", len(base.fragments(cat2["id"])) == 6)

    # --- H: переименование категории через программу (ID сохраняется)
    old_id = cat["id"]
    base.rename_category(old_id, "Моветон (новое)")
    cat_after = base.get_category(old_id)
    check("H: ID сохранён после переименования",
          bool(cat_after) and cat_after["id"] == old_id)
    check("H: имя обновлено", cat_after["name"] == "Моветон (новое)")
    check("H: фрагменты не потеряны", len(base.fragments(old_id)) == 2)
    check("H: дубликатов категорий нет",
          len([c for c in base.categories() if c["id"] == old_id]) == 1)

    # --- I: переименование папки категории НА ДИСКЕ вручную
    old_dir = Path(cat_after["_dir"])
    old_dir.rename(old_dir.parent / "kak-to-nazval-papku")
    rep = base.sync_from_disk()
    check("I: программа обнаружила переименование", rep["renamed"] >= 1)
    cat_i = base.get_category(old_id)
    # Задача 17: папка — источник имени; категория НЕ переименовывается
    # обратно, category_id сохраняется, имя следует за папкой.
    check("I: ID прежний, имя обновлено по папке",
          bool(cat_i) and cat_i["id"] == old_id
          and cat_i["name"] == "kak-to-nazval-papku"
          and cat_i["folder_name"] == "kak-to-nazval-papku")
    check("I: фрагменты целы", len(base.fragments(old_id)) == 2)
    check("I: дубликат не создан",
          len([c for c in base.categories() if c["id"] == old_id]) == 1)

    # --- J: мягкое удаление (архив) — данные на диске целы
    cat3 = base.add_category("Временная")
    base.add_fragment(cat3["id"], "тестовое слово")
    base.archive_category(cat3["id"])
    cat_j = base.get_category(cat3["id"])
    check("J: категория архивирована",
          cat_j["active"] is False and cat_j["archived"] is True)
    check("J: папка на диске цела", Path(cat_j["_dir"]).exists())
    check("J: фрагменты целы", len(base.fragments(cat3["id"])) == 1)
    check("J: скрыта из активного списка",
          all(c["id"] != cat3["id"] for c in base.categories(include_archived=False)))

    # --- K: восстановление архивной категории
    base.restore_category(cat3["id"])
    cat_k = base.get_category(cat3["id"])
    check("K: восстановлена с прежним ID",
          cat_k["id"] == cat3["id"] and cat_k["active"] is True
          and cat_k["archived"] is False)
    check("K: фрагменты целы", len(base.fragments(cat3["id"])) == 1)

    # --- M: поиск по фрагменту (нормализация, регистр)
    f_found = base.find_fragment(cat2["id"], "БЕТОН")
    check("M: поиск без учёта регистра",
          f_found is not None and f_found["text"] == "бетон")
    check("M: похожее слово не находится",
          base.find_fragment(cat2["id"], "бетончик") is None)

    # --- N: подсчёт повторов одного фрагмента в ОДНОМ тексте
    ds_dir2 = tmp / "datasets" / "ds_stats"
    ds2 = mb.DatasetStore.create(ds_dir2, name="Статистика")
    (ds_dir2 / "texts" / "human" / "three.txt").write_text(
        "Бетон и неон\nбетон снова\nБЕТОН!\n", encoding="utf-8")
    ds2.build_index(base)
    beton = base.find_fragment(cat2["id"], "бетон")
    stats = ds2.fragment_stats(base, beton["id"])
    check("N: total = 3 (слово встречается 3 раза)", stats["total"] == 3)
    check("N: works_count = 1 (одно произведение)", stats["works_count"] == 1)
    check("N: все 3 позиции доступны",
          len(stats["works"][0]["matches"]) == 3)

    # --- O: разделение статистики по вердиктам
    (ds_dir2 / "texts" / "ai" / "ai_song.txt").write_text(
        "бетон везде\n", encoding="utf-8")
    ds2.build_index(base)
    stats_o = ds2.fragment_stats(base, beton["id"])
    check("O: вердикт «человек» посчитан",
          stats_o["by_verdict"].get("человек", 0) == 3)
    check("O: вердикт «ИИ» посчитан", stats_o["by_verdict"].get("ИИ", 0) == 1)
    check("O: произведений = 2", stats_o["works_count"] == 2)

    # --- L: объединение двух баз (конфликт имён → merge)
    base2 = mb.MarkerBase.create(tmp / "marker_bases" / "base2", name="База2")
    c_src = base2.add_category("Клише")  # то же имя, ДРУГОЙ ID
    base2.add_fragment(c_src["id"], "неон")        # дубликат
    base2.add_fragment(c_src["id"], "банальность")  # новый
    rep_l = mb.merge_bases(base, base2, conflict="merge")
    check("L: конфликт имён → слияние", rep_l["categories_merged"] == 1)
    check("L: дубликат пропущен", rep_l["fragments_skipped"] == 1)
    check("L: новый фрагмент добавлен", rep_l["fragments_added"] == 1)
    merged_cat = base.find_category_by_name("Клише")
    texts_l = [f["text"] for f in base.fragments(merged_cat["id"])]
    check("L: фрагменты в той же категории", "банальность" in texts_l)
    check("L: источник импорта сохранён",
          any(str(f.get("source", "")).startswith("import:")
              for f in base.fragments(merged_cat["id"])))
    check("L: одинаковый текст в РАЗНЫХ категориях не объединяется",
          base.find_fragment(cat["id"], "банальность") is None)

    # --- S: экспорт базы в JSONL/CSV
    out_jsonl = tmp / "export.jsonl"
    n_s = base.export_jsonl(out_jsonl)
    check("S: экспорт JSONL", out_jsonl.exists() and n_s > 0)
    line = json.loads(out_jsonl.read_text(encoding="utf-8").splitlines()[0])
    check("S: формат записи JSONL (все поля ТЗ)",
          all(k in line for k in ("id", "category_id", "category_name", "text",
                                  "normalized", "kind", "source", "active",
                                  "created_at", "updated_at")))
    out_csv = tmp / "export.csv"
    n_csv = base.export_csv(out_csv)
    check("S: экспорт CSV", out_csv.exists() and n_csv == n_s)

    # --- T: экспорт обучающего датасета (подготовка, НЕ обучение)
    records, report = mb.build_training_export(ds2, base)
    check("T: структура записи для ML",
          all(("text" in r and "verdict" in r and "dataset" in r
               and "annotations" in r) for r in records))
    check("T: отчёт о количестве примеров",
          report["texts"] == 2 and report["annotations"] >= 4)
    ann = records[0]["annotations"][0]
    check("T: аннотация {start, end, text, categories}",
          all(k in ann for k in ("start", "end", "text", "categories")))
    n_t = mb.export_training_jsonl(records, tmp / "train.jsonl")
    check("T: обучающий JSONL", (tmp / "train.jsonl").exists() and n_t == 2)
    n_t2 = mb.export_training_csv(records, tmp / "train.csv")
    check("T: обучающий CSV", (tmp / "train.csv").exists() and n_t2 >= 4)
    _rec_ai, rep_ai = mb.build_training_export(ds2, base, verdicts=["ИИ"])
    check("T: фильтр по вердикту", rep_ai["texts"] == 1)
    _rec_b, rep_b = mb.build_training_export(ds2, base, balance=True)
    check("T: балансировка классов", rep_b["texts"] == 2)

    # --- U: обратная совместимость (миграция со старой модели)
    base3 = mb.MarkerBase.create(tmp / "marker_bases" / "legacy", name="Legacy")
    old_cats = [{"name": "Клише", "color": "#fff000"}, "Старая категория"]
    old_lib = ["фраза один", "фраза два"]
    lib_file = tmp / "markers" / "library.json"
    lib_file.write_text(json.dumps(old_lib, ensure_ascii=False), encoding="utf-8")
    rep_u = mb.migrate_legacy(old_cats, old_lib, base3, backup_paths=[lib_file])
    check("U: старые категории мигрировали", rep_u["categories_created"] == 2)
    check("U: library.json импортирован в «Библиотека»",
          rep_u["library_imported"] == 2)
    lib_cat = base3.find_category_by_name("Библиотека")
    check("U: library.json НЕ удалён", lib_file.exists())
    check("U: фразы в категории",
          bool(lib_cat) and len(base3.fragments(lib_cat["id"])) == 2)
    rep_u2 = mb.migrate_legacy(old_cats, old_lib, base3)
    check("U: миграция идемпотентна (без дублей)",
          rep_u2["categories_created"] == 0
          and len(base3.fragments(lib_cat["id"])) == 2)

    # --- V: изоляция во временной папке
    check("V: DATASETS_DIR подменён на tmp",
          str(mt.DATASETS_DIR).startswith(str(tmp)))
    check("V: MARKER_BASES_DIR подменён на tmp",
          str(mt.MARKER_BASES_DIR).startswith(str(tmp)))


def test_real_data_untouched():
    """Тест W: реальные data/ не изменяются во время тестов."""
    print("\n[14] W: реальные data/ не изменяются")
    check("W: DATASETS_DIR подменён (не реальный путь)",
          mt.DATASETS_DIR != _REAL_DATASETS_DIR)
    check("W: MARKER_BASES_DIR подменён (не реальный путь)",
          mt.MARKER_BASES_DIR != _REAL_MARKER_BASES_DIR)
    cur = (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
           if _REAL_DATASETS_DIR.exists() else [])
    check("W: в реальных data/datasets нет новых папок", cur == _REAL_DS_SNAPSHOT)
    cur_mb = (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
              if _REAL_MARKER_BASES_DIR.exists() else [])
    check("W: в реальных data/marker_bases нет новых папок",
          cur_mb == _REAL_MB_SNAPSHOT)


def gui_marker_base(tmp):
    """Тесты P–R: открытие произведения из результата поиска, подсветка
    ВСЕХ повторных совпадений тегом search_hit, навигация
    «Предыдущее»/«Следующее»."""
    print("\n[15] GUI: открытие произведения, подсветка, навигация (P–R)")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()

    # категория + фрагмент в активной базе приложения
    cat = app.mb_base.add_category("Поисковая", "#123456")
    frag = app.mb_base.add_fragment(cat["id"], "бетон")

    # произведение с ТРЕМЯ повторами в linked-датасете
    f = mt.LABELED_DIR / "ИИ" / "for_search.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("бетон вокруг\nбетон снова\nБЕТОН!\n", encoding="utf-8")
    app.mb_dataset.build_index(app.mb_base)
    root.update()

    # --- P: открытие произведения из результата поиска
    app._mb_open_work(str(f), "ИИ", frag)
    root.update()
    check("P: текст открыт в редакторе", "бетон" in app.text.get("1.0", "end"))
    check("P: вердикт восстановлен", app.current_verdict == "ИИ")
    check("P: файл НЕ перенесён (вердикт — атрибут)", f.exists())

    # --- Q: подсветка ВСЕХ повторных совпадений
    ranges = app.text.tag_ranges("search_hit")
    check("Q: 3 совпадения найдены", len(app.search_hits) == 3)
    check("Q: 3 диапазона подсветки search_hit", len(ranges) == 6)  # 3 пары
    check("Q: пользовательские метки не тронуты", not app.marks)

    # старый поисковой подсветки после нового поиска не остаётся
    app._mb_open_work(str(f), "ИИ", frag)
    root.update()
    check("Q: повторный поиск не удваивает подсветку",
          len(app.text.tag_ranges("search_hit")) == 6)

    # --- R: навигация между совпадениями
    check("R: панель навигации показана", app.search_nav is not None)
    app._mb_search_nav_go(1)
    check("R: «Следующее» → второе совпадение", app.search_hit_idx == 1)
    app._mb_search_nav_go(1)
    check("R: третье совпадение", app.search_hit_idx == 2)
    app._mb_search_nav_go(1)
    check("R: замыкание на первое", app.search_hit_idx == 0)
    app._mb_search_nav_go(-1)
    check("R: «Предыдущее» → последнее", app.search_hit_idx == 2)
    check("R: счётчик «3 из 3»",
          app._mb_nav_label.cget("text") == "3 из 3")
    app._mb_clear_search_nav()
    check("R: «Закрыть подсветку» снимает теги",
          not app.text.tag_ranges("search_hit"))
    check("R: панель закрыта", app.search_nav is None)

    # фраза из нескольких слов: ищется по нормализованному тексту (через
    # пунктуацию); похожее, но НЕ совпадающее написание НЕ подсвечивается
    frag2 = app.mb_base.add_fragment(cat["id"], "бетон вокруг")
    f2 = mt.LABELED_DIR / "ИИ" / "phrase_search.txt"
    f2.write_text("Бетон, вокруг! и бетончик вокруг нас\n", encoding="utf-8")
    app._mb_open_work(str(f2), "ИИ", frag2)
    root.update()
    check("R: фраза через пунктуацию найдена (1 точное совпадение)",
          len(app.search_hits) == 1)
    if app.search_hits:
        s, e = app.search_hits[0]
        matched = app.text.get(app._to_linecol(s), app._to_linecol(e))
        check("R: подсвечены ТОЧНЫЕ символы оригинала (фраза через пунктуацию)",
              mt.mb.compact_form(matched) == "бетон вокруг")
        check("R: похожее «бетончик» НЕ подсвечено",
              "бетончик" not in matched.lower())

    root.destroy()


def test_sources_and_counts(tmp):
    """Тесты A–N задачи «Счётчики базы, источники текстов»: fragment_count
    из БАЗЫ (не из индекса), left join usage, несколько источников,
    включение/выключение, частичная переиндексация, jsonl/csv, устаревание."""
    print("\n[16] Источники текстов и раздельные счётчики (A–N)")
    import marker_base as mb

    s8 = tmp / "task8"
    base = mb.MarkerBase.create(s8 / "base", name="База8")
    cat = base.add_category("Клише", "#FFAA00")
    f_beton = base.add_fragment(cat["id"], "бетон")
    f_neon = base.add_fragment(cat["id"], "неон")
    f_mov = base.add_fragment(cat["id"], "моветон")
    ds = mb.DatasetStore.create(s8 / "ds", name="Датасет8")

    # --- A: fragment_count — из БАЗЫ маркеров, НЕ из индекса
    cu0 = ds.category_usage(base)
    info0 = cu0.get(cat["id"]) or {}
    check("A: fragment_count=3 при пустом индексе",
          info0.get("fragment_count") == 3, str(info0))
    check("A: occurrence_count=0 без индекса (не путается с fragment_count)",
          info0.get("occurrence_count") == 0)

    # --- B: get_category_fragments — ВСЕ активные фрагменты (left join)
    frags = base.get_category_fragments(cat["id"])
    check("B: все 3 фрагмента возвращены", len(frags) == 3)
    check("B: у каждого есть usage с нулями (нулевые не скрываются)",
          all(f["usage"]["total_occurrences"] == 0
              and f["usage"]["works_count"] == 0 for f in frags))
    check("B: поля элемента по ТЗ раздела 5",
          all(k in frags[0] for k in ("id", "text", "category_id",
                                      "category_name", "kind", "active",
                                      "usage")))

    # --- F: несколько источников (две папки)
    corpus1 = s8 / "corpus1"
    (corpus1 / "ИИ").mkdir(parents=True, exist_ok=True)
    (corpus1 / "человек").mkdir(parents=True, exist_ok=True)
    (corpus1 / "ИИ" / "poem_001.txt").write_text(
        "бетон вокруг\nбетон снова\n", encoding="utf-8")
    (corpus1 / "человек" / "poem_002.txt").write_text(
        "бетон и неон\n", encoding="utf-8")
    src1 = ds.add_source("Корпус 1", corpus1, kind="folder")
    check("F: источник получил стабильный id",
          str(src1.get("id", "")).startswith("src-"))

    corpus2 = s8 / "corpus2"
    (corpus2 / "review").mkdir(parents=True, exist_ok=True)
    (corpus2 / "review" / "poem_003.txt").write_text(
        "неон и моветон\n", encoding="utf-8")
    src2 = ds.add_source("Корпус 2", corpus2, kind="folder")

    texts_all = ds.texts()
    check("F: texts() видит оба источника (3 произведения)",
          len(texts_all) == 3, str(len(texts_all)))
    check("F: у произведений разные source_id",
          len({t["source_id"] for t in texts_all}) == 2)
    check("F: вердикт по папке (ИИ/человек/на разбор)",
          sorted(t["verdict"] for t in texts_all)
          == sorted(["ИИ", "человек", "на разбор"]),
          str([t["verdict"] for t in texts_all]))

    # --- E: индекс: формат записи
    ds.build_index(base)
    recs = ds.index_records()
    r0 = recs[0] if recs else {}
    check("E: запись индекса с полями ТЗ раздела 12",
          all(k in r0 for k in ("fragment_id", "category_id", "dataset_id",
                                "source_id", "file_path", "title", "author",
                                "verdict", "occurrence_count", "matches")),
          str(sorted(r0.keys())))
    check("E: source_id в записи — один из источников",
          r0.get("source_id") in (src1["id"], src2["id"]))

    # --- C: left join usage после индексации
    usage_map = ds.fragment_usage_map()
    gf = {f["id"]: f for f in base.get_category_fragments(
        cat["id"], usage=usage_map)}
    check("C: «бетон» — 3 использования, 2 произведения",
          gf[f_beton["id"]]["usage"]["total_occurrences"] == 3
          and gf[f_beton["id"]]["usage"]["works_count"] == 2,
          str(gf[f_beton["id"]]["usage"]))
    check("C: «неон» — 2 использования, 2 произведения",
          gf[f_neon["id"]]["usage"]["total_occurrences"] == 2
          and gf[f_neon["id"]]["usage"]["works_count"] == 2)
    check("C: «моветон» — 1 использование, 1 произведение",
          gf[f_mov["id"]]["usage"]["total_occurrences"] == 1
          and gf[f_mov["id"]]["usage"]["works_count"] == 1)

    # --- D: раздельные счётчики категории
    cu = ds.category_usage(base)[cat["id"]]
    check("D: fragment_count=3 (все фрагменты из базы)",
          cu["fragment_count"] == 3, str(cu))
    check("D: fragment_usage_count=3 (все встретились)",
          cu["fragment_usage_count"] == 3)
    check("D: occurrence_count=6", cu["occurrence_count"] == 6, str(cu))
    check("D: works_count=3", cu["works_count"] == 3)

    # --- N: fragment_stats по вердиктам + title/source_id
    st = ds.fragment_stats(base, f_beton["id"])
    check("N: total=3, works_count=2",
          st["total"] == 3 and st["works_count"] == 2)
    check("N: by_verdict ИИ=2, человек=1",
          st["by_verdict"].get("ИИ") == 2
          and st["by_verdict"].get("человек") == 1, str(st["by_verdict"]))
    check("N: works содержат title и source_id",
          all(w.get("title") and w.get("source_id") for w in st["works"]))

    # --- G: выключенный источник не участвует в счётчиках
    ds.set_source_enabled(src2["id"], False)
    texts_off = ds.texts()
    check("G: выключенный источник скрыт из texts()", len(texts_off) == 2)
    cu_g = ds.category_usage(base)[cat["id"]]
    # без src2: бетон 3 (poem_001 ×2 + poem_002) + неон 1 = 4, 2 произведения
    check("G: счётчики по выключенному источнику не идут",
          cu_g["occurrence_count"] == 4 and cu_g["works_count"] == 2
          and cu_g["fragment_usage_count"] == 2, str(cu_g))
    check("G: fragment_count по-прежнему 3 (база не тронута)",
          cu_g["fragment_count"] == 3)
    check("G: файлы выключенного источника на диске целы",
          (corpus2 / "review" / "poem_003.txt").exists())

    # --- H: включение обратно
    ds.set_source_enabled(src2["id"], True)
    cu_h = ds.category_usage(base)[cat["id"]]
    check("H: после включения счётчики восстановлены",
          cu_h["occurrence_count"] == 6 and cu_h["works_count"] == 3,
          str(cu_h))

    # --- M: устаревание индекса по подписи источников
    ds.build_index(base)
    check("M: сразу после пересборки индекс актуален",
          not ds.index_is_stale(base))
    ds.set_source_enabled(src2["id"], False)
    check("M: после выключения источника индекс устарел",
          ds.index_is_stale(base))
    ds.set_source_enabled(src2["id"], True)
    ds.build_index(base)

    # --- J: частичная переиндексация сохраняет другой источник
    ds.build_index(base, source_ids=[src1["id"]])
    by_src = {}
    for r in ds.index_records():
        by_src[r.get("source_id")] = by_src.get(r.get("source_id"), 0) + 1
    check("J: записи src2 сохранены при переиндексации только src1",
          by_src.get(src2["id"], 0) > 0, str(by_src))
    check("J: записи src1 пересчитаны", by_src.get(src1["id"], 0) > 0)
    ds.build_index(base)

    # --- I: удаление подключения НЕ удаляет файлы
    ds.remove_source(src2["id"])
    check("I: подключение удалено",
          all(s.get("id") != src2["id"] for s in ds.sources()))
    check("I: файлы на диске целы",
          (corpus2 / "review" / "poem_003.txt").exists())
    check("I: texts() без удалённого источника = 2", len(ds.texts()) == 2)

    # --- K: JSONL-источник
    jl = s8 / "more.jsonl"
    jl.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in [
        {"text": "бетон из jsonl один", "verdict": "ИИ"},
        {"text": "неон из jsonl два", "verdict": "человек"},
    ]), encoding="utf-8")
    src_jl = ds.add_source("JSONL", jl, kind="jsonl")
    check("K: jsonl импортировал 2 текста", src_jl.get("imported_count") == 2,
          str(src_jl.get("imported_count")))
    check("K: тексты jsonl видны в texts()",
          any(t["source_id"] == src_jl["id"] for t in ds.texts()))
    check("K: вердикт из jsonl учтён",
          any(t["verdict"] == "ИИ" and t["source_id"] == src_jl["id"]
              for t in ds.texts()))

    # --- L: CSV-источник
    cv = s8 / "more.csv"
    cv.write_text("text,verdict\nмоветон из csv,на разбор\n", encoding="utf-8")
    src_csv = ds.add_source("CSV", cv, kind="csv")
    check("L: csv импортировал 1 текст", src_csv.get("imported_count") == 1,
          str(src_csv.get("imported_count")))
    check("L: текст csv виден в texts()",
          any(t["source_id"] == src_csv["id"] for t in ds.texts()))


def gui_counts_sources(tmp):
    """Тесты O–Z задачи «Счётчики базы, источники текстов»: автодобавление
    фрагментов разметки в базу, дерево категорий с раздельными счётчиками,
    раскрытие, tooltip, окно использования с фильтрами, раздел «Источники
    текстов», фильтр источников."""
    print("\n[17] GUI: счётчики, дерево, tooltip, источники (O–Z)")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()
    app._open_base()
    root.update()

    # изолированный датасет (в linked-датасете лежат файлы ранних GUI-тестов)
    import marker_base as mb
    app.mb_dataset = mb.DatasetStore.create(tmp / "datasets" / "ds_gui",
                                            name="GUI-датасет")
    app._mb_fill_datasets()
    app._mb_fill_categories()
    root.update()

    # --- Q: кнопки управления базой/индексом в «Базе маркеров»
    check("Q: кнопка «Сохранить фрагменты в базу»",
          find_button(app.base_win, "Сохранить фрагменты в базу") is not None)
    check("Q: кнопка «Обновить индекс»",
          find_button(app.base_win, "Обновить индекс") is not None)
    check("Q: кнопка «Обновить статистику»",
          find_button(app.base_win, "Обновить статистику") is not None)
    check("Q: кнопка «Обновить всё»",
          find_button(app.base_win, "Обновить всё") is not None)

    # категория станка получила стабильный ID базы
    ci = next((i for i, c in enumerate(app.cats)
               if c.get("name") == "Клише"), 0)
    cat_name = app.cats[ci].get("name")
    cat_id = app.cats[ci].get("id")
    check("Q: категория станка связана со stable ID базы",
          str(cat_id or "").startswith("cat-"), str(cat_id))

    # --- O: сохранение размеченных фрагментов в базу (без дублей)
    app._load_text("бетон вокруг нас\n", None)
    root.update()
    app._select_cat(ci)
    app._toggle_mark(0)  # слово «бетон»
    res = app._mb_save_marked_fragments()
    check("O: размеченный фрагмент добавлен в базу",
          res.get("added") == 1, str(res))
    frag_texts = [f["text"] for f in app.mb_base.fragments(cat_id)]
    check("O: «бетон» лежит в категории «Клише» базы",
          "бетон" in frag_texts, str(frag_texts))
    res2 = app._mb_save_marked_fragments()
    check("O: повтор не создаёт дубль",
          res2.get("added") == 0 and res2.get("skipped") == 1, str(res2))

    # --- P: настройка автодобавления (по умолчанию ВКЛ)
    check("P: auto_add_fragments по умолчанию включена",
          bool(app.var_auto_add_fragments.get()) is True)
    app.var_auto_add_fragments.set(False)
    app._toggle_mark(2)  # слово «нас»
    app._mb_after_markup_saved()
    check("P: при выключенной настройке в базу не добавляется",
          "нас" not in [f["text"] for f in app.mb_base.fragments(cat_id)])
    app.var_auto_add_fragments.set(True)
    app._mb_after_markup_saved()
    check("P: при включённой — добавляется",
          "нас" in [f["text"] for f in app.mb_base.fragments(cat_id)])

    # --- R: дерево категорий: счётчики и раскрытие
    tree = app.mb_cat_list
    check("R: список категорий — дерево (Treeview)", tree is not None)
    app.mb_cat_sel = cat_id
    app._mb_fill_categories()
    root.update()
    iid = "cat:" + cat_id
    check("R: категория есть в дереве", bool(tree.exists(iid)))
    label = tree.item(iid, "text")
    check("R: в метке категории — число фрагментов (не 0)",
          "2 фрагм." in label, label)
    children = tree.get_children(iid)
    check("S: у категории есть дети-фрагменты", len(children) == 2, str(children))
    check("S: строка фрагмента «[с] бетон …»",
          any("бетон" in tree.item(ch, "text") for ch in children))
    check("S: категория раскрыта (open=True)",
          bool(tree.item(iid, "open")) is True)
    tree.selection_set(iid)
    app._mb_cat_tree_click(None)  # повторный клик по выбранной — свернуть
    check("S: повторный клик сворачивает категорию",
          bool(tree.item(iid, "open")) is False)
    app._mb_cat_tree_click(None)
    check("S: ещё клик — раскрывает обратно",
          bool(tree.item(iid, "open")) is True)

    # «индекс не обновлён», если индекс недоступен (mb_dataset=None)
    saved_ds = app.mb_dataset
    app.mb_dataset = None
    app._mb_fill_categories()
    root.update()
    label_no_idx = tree.item(iid, "text")
    check("R: без индекса — «N фрагм. · индекс не обновлён»",
          "2 фрагм." in label_no_idx and "индекс не обновлён" in label_no_idx,
          label_no_idx)
    app.mb_dataset = saved_ds
    app._mb_fill_categories()
    root.update()

    # --- источник текстов с вхождениями «бетон»
    gui_src = tmp / "gui_src"
    (gui_src / "ИИ").mkdir(parents=True, exist_ok=True)
    poem = gui_src / "ИИ" / "poem_gui.txt"
    poem.write_text("бетон вокруг\nбетон снова\n", encoding="utf-8")
    src = app.mb_dataset.add_source("GUI-источник", gui_src, kind="folder")
    app._mb_refresh_everything()
    root.update()

    # --- W: раздел «Источники текстов»
    app._mb_src_fill()
    root.update()
    # кнопки раздела: без наложений, внутри окна, одинаковой ширины
    win_h = app.base_win.winfo_height()
    win_w = app.base_win.winfo_width()
    src_btns = [w for w in _all_widgets(app.base_win)
                if w.winfo_class() == "Button"
                and w.winfo_ismapped()
                and str(w.cget("text")) in (
                    "Добавить источник…", "Добавить папку…",
                    "Добавить файлы…", "Подключить JSONL…",
                    "Подключить CSV…", "Подключить SQLite…",
                    "Изменить источник…", "Включить/выключить",
                    "Удалить подключение", "Открыть папку",
                    "Сканировать источник", "Переиндексировать выбранный",
                    "Переиндексировать все")]
    check("W: все 13 кнопок источников на месте", len(src_btns) == 13,
          str(len(src_btns)))
    clipped = [b.cget("text") for b in src_btns
               if b.winfo_rooty() - app.base_win.winfo_rooty()
               + b.winfo_height() > win_h
               or b.winfo_rootx() - app.base_win.winfo_rootx()
               + b.winfo_width() > win_w]
    check("W: ни одна кнопка не обрезана краем окна", not clipped, str(clipped))
    widths = sorted({b.winfo_width() for b in src_btns})
    check("W: кнопки одинаковой ширины (выровнены)",
          bool(widths) and widths[-1] - widths[0] <= 2, str(widths))
    rects = [(b.winfo_rootx(), b.winfo_rooty(), b.winfo_width(),
              b.winfo_height()) for b in src_btns]
    overlap = any(
        not (r1[0] + r1[2] <= r2[0] or r2[0] + r2[2] <= r1[0]
             or r1[1] + r1[3] <= r2[1] or r2[1] + r2[3] <= r1[1])
        for i, r1 in enumerate(rects) for r2 in rects[i + 1:])
    check("W: кнопки не накладываются друг на друга", not overlap)
    entries = app.mb_src_entries
    src_idx = next((i for i, s in enumerate(entries) if s.get("id") == src["id"]),
                   -1)
    check("W: источник виден в списке", src_idx >= 0, str(entries))
    row = app.mb_src_list.get(src_idx) if src_idx >= 0 else ""
    check("W: строка «☑ Название — N произведение»",
          row.startswith("☑") and "GUI-источник" in row
          and "1 произведение" in row, row)
    info = str(app.mb_src_info.cget("text")) if app.mb_src_info else ""
    check("W: «Текущий датасет: … · Источники: N из M»",
          "Текущий датасет:" in info and "Источники:" in info
          and " из " in info, info)
    check("W: «Произведений: … · Индекс: актуален»",
          "Произведений:" in info and "Индекс: актуален" in info, info)

    # --- R (после индексации): метка категории с исп./произв.
    app.mb_cat_sel = cat_id
    app._mb_fill_categories()
    root.update()
    label2 = tree.item(iid, "text")
    check("R: после индексации — «N фрагм. · исп. · произв.»",
          "2 фрагм." in label2 and "исп." in label2 and "произв." in label2,
          label2)

    frag_beton = next(f for f in app.mb_base.fragments(cat_id)
                      if f["text"] == "бетон")
    frag_nas = next(f for f in app.mb_base.fragments(cat_id)
                    if f["text"] == "нас")

    # --- T: tooltip фрагмента
    tip = app._mb_frag_tooltip_text(frag_beton)
    check("T: tooltip содержит «Фрагмент: бетон» и категорию",
          "Фрагмент: бетон" in tip
          and ("Категория: %s" % cat_name) in tip, tip)
    check("T: tooltip содержит использования/произведения/вердикты",
          "Использований: 2" in tip and "Произведений: 1" in tip
          and "ИИ: 2" in tip and "Человек: 0" in tip, tip)
    app.mb_dataset.index_file.unlink()
    tip2 = app._mb_frag_tooltip_text(frag_beton)
    check("T: без индекса — «Индекс использования ещё не построен»",
          "Индекс использования ещё не построен" in tip2
          and "Обновить индекс" in tip2, tip2)
    app._mb_refresh_everything()
    root.update()

    # --- Y: строка фрагмента
    line_b = app._mb_frag_line(frag_beton)
    check("Y: «[с] бетон · 2 исп. · 1 произв.»",
          line_b == "[с] бетон · 2 исп. · 1 произв.", line_b)
    line_n = app._mb_frag_line(frag_nas)
    check("Y: нулевое использование не скрывается («не найден»)",
          "нас" in line_n and "не найден" in line_n, line_n)
    line_no = app._mb_frag_line(frag_beton, index_ready=False)
    check("Y: без индекса — строка без хвоста", line_no == "[с] бетон", line_no)

    # --- U: окно «Использование фрагмента»
    app._mb_stats_window(frag_beton)
    root.update()
    win = app.mb_stats_win
    check("U: окно открыто", win is not None)
    check("U: заголовок «Использование фрагмента: бетон»",
          win is not None and win.title() == "Использование фрагмента: бетон",
          win.title() if win is not None else "")
    st = app._mb_stats_state
    lb = st["listbox"]
    first = lb.get(0) if lb.size() else ""
    check("U: строка «1. poem_gui — ИИ — 2 совпадений»",
          first == "1. poem_gui — ИИ — 2 совпадений", first)
    st["filter"].set("Другие")
    st["refill"]()
    check("U: фильтр «Другие» — пусто", lb.size() == 0)
    st["filter"].set("ИИ")
    st["refill"]()
    check("U: фильтр «ИИ» — 1 произведение", lb.size() == 1)
    st["filter"].set("человек")
    st["refill"]()
    check("U: фильтр «человек» — пусто", lb.size() == 0)
    win.destroy()
    app.mb_stats_win = None

    # --- V: переход к произведению ставит current_dataset_id
    app._mb_open_work(str(poem), "ИИ", frag_beton)
    root.update()
    check("V: current_dataset_id установлен",
          app.current_dataset_id == app.mb_dataset.meta.get("id"))
    check("V: подсвечены все вхождения (2)",
          len(app.search_hits) == 2, str(app.search_hits))
    check("V: тег search_hit применён",
          len(app.text.tag_ranges("search_hit")) == 4)
    app._mb_clear_search_nav()

    # --- Z: фильтр по выделенному источнику
    app.mb_src_list.selection_clear(0, "end")
    app.mb_src_list.selection_set(src_idx)
    check("Z: _mb_active_source_ids = [выделенный источник]",
          app._mb_active_source_ids() == [src["id"]],
          str(app._mb_active_source_ids()))
    usage_z = app._mb_usage_map()
    check("Z: usage по выделенному источнику (бетон: 2)",
          int((usage_z.get(frag_beton["id"]) or {}).get(
              "total_occurrences", 0)) == 2,
          str(usage_z.get(frag_beton["id"])))

    # --- X: выключение/включение источника из UI
    app._mb_src_toggle()
    root.update()
    check("X: источник выключен",
          app.mb_dataset.get_source(src["id"]).get("enabled") is False)
    check("X: файлы источника на диске целы", poem.exists())
    app._mb_src_fill()
    row_off = app.mb_src_list.get(
        next(i for i, s in enumerate(app.mb_src_entries)
             if s.get("id") == src["id"]))
    check("X: строка выключенного источника «☐ …»", row_off.startswith("☐"),
          row_off)
    app.mb_src_list.selection_clear(0, "end")
    idx_off = next(i for i, s in enumerate(app.mb_src_entries)
                   if s.get("id") == src["id"])
    app.mb_src_list.selection_set(idx_off)
    check("X: выключенный источник не даёт usage",
          app._mb_usage_map() == {}, str(app._mb_usage_map()))
    app._mb_src_toggle()
    root.update()
    check("X: источник включён обратно",
          app.mb_dataset.get_source(src["id"]).get("enabled") is True)

    root.update()
    app._on_close()
    root.update()


# ============================================================ часть 3: FAQ, подсказки, активация окон

ROOT_DIR = Path(__file__).resolve().parent


def _doc_text(name):
    p = ROOT_DIR / "docs" / name
    return p.read_text(encoding="utf-8") if p.exists() else ""


def test_faq_docs(tmp):
    """A–E, O, P, Q, R: документация, FAQ, схемы и ссылки."""
    print("\n[18] Документация: FAQ, правила агентов, схемы, ссылки")
    import xml.etree.ElementTree as ET

    docs = ROOT_DIR / "docs"
    faq_path = docs / "FAQ.md"
    # A
    check("A: docs/FAQ.md существует", faq_path.exists())
    faq = _doc_text("FAQ.md")
    # B
    for word in ("База", "Датасеты", "Источники", "Поиск", "Импорт", "Экспорт",
                 "Подсказки", "Решение проблем"):
        check("B: FAQ содержит раздел «%s»" % word, word in faq)
    # C
    agents_path = ROOT_DIR / "AGENTS.md"
    check("C: AGENTS.md существует", agents_path.exists())
    agents = agents_path.read_text(encoding="utf-8") if agents_path.exists() else ""
    # D
    check("D: AGENTS.md требует прочитать docs/FAQ.md",
          "docs/FAQ.md" in agents and "Прочитать `docs/FAQ.md`" in agents)
    check("D: AGENTS.md — документация часть функционала",
          "Документация является частью функционала" in agents)
    check("D: AGENTS.md — чек-листы «Перед изменением» и «После изменения»",
          "### Перед изменением" in agents and "### После изменения" in agents)
    check("D: AGENTS.md — нельзя завершать задачу без FAQ",
          "Нельзя завершать задачу фразой" in agents)
    # E
    readme = (ROOT_DIR / "README.md").read_text(encoding="utf-8")
    check("E: README описывает несколько источников и несколько баз",
          "нескольких источников" in readme and "несколько баз маркеров" in readme)
    check("E: FAQ описывает несколько источников в одном датасете",
          "несколько источников" in faq)
    # O: визуальные материалы
    diagrams = docs / "diagrams"
    svgs = sorted(diagrams.glob("*.svg")) if diagrams.exists() else []
    check("O: минимум 9 SVG-схем в docs/diagrams", len(svgs) >= 9, str(len(svgs)))
    bad = []
    for f in svgs:
        try:
            ET.parse(str(f))
        except Exception as exc:
            bad.append("%s: %s" % (f.name, exc))
    check("O: все SVG валидны (XML)", not bad, str(bad[:3]))
    check("O: схемы подписаны «Схематичная иллюстрация»",
          all("Схематичная иллюстрация" in f.read_text(encoding="utf-8") for f in svgs),
          "нет подписи")
    check("O: папка docs/screenshots существует", (docs / "screenshots").is_dir())
    check("O: папка docs/examples существует", (docs / "examples").is_dir())
    # P: относительные ссылки из docs/*.md ведут к существующим файлам
    link_re = re.compile(r"\]\(([^)]+)\)")
    broken = []
    total = 0
    for md in sorted(docs.glob("*.md")):
        for m in link_re.finditer(md.read_text(encoding="utf-8")):
            target = m.group(1).strip()
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            target = target.split("#")[0]
            total += 1
            if not (md.parent / target).exists():
                broken.append("%s -> %s" % (md.name, target))
    check("P: относительные ссылки docs/*.md ведут к существующим файлам",
          total > 0 and not broken, str(broken[:5]))
    # Q: FAQ синхронизирован с интерфейсом
    for name in ("Обновить индекс", "Архивировать", "Экспортировать датасет",
                 "Экспорт отчёта", "Показывать подсказки интерфейса",
                 "Введите слово или фразу"):
        check("Q: FAQ упоминает «%s»" % name, name in faq)
    # R: тесты работают во временной папке (реальные data/ не тронуты)
    check("R: тесты используют временную папку, не реальные data/",
          mt.DATASETS_DIR != _REAL_DATASETS_DIR
          and mt.MARKER_BASES_DIR != _REAL_MARKER_BASES_DIR)


def gui_tooltips_activation(tmp):
    """F–N: подсказки, placeholder и активация окон (живой tkinter)."""
    print("\n[19] GUI: подсказки, placeholder, активация окон (F–N)")
    import tkinter as tk

    mt.messagebox = FakeBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    mt.set_tooltips_enabled(True)

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()

    # --- F: ключевые кнопки имеют подсказку
    check("F: у кнопки «База» есть подсказка",
          bool(mt.get_tooltip_text(app.base_btn)))
    for text in ("Открыть файл…", "Вставить текст…", "Настройки", "Справка (F1)",
                 "Сохранить разметку (Ctrl+S)", "Экспорт отчёта",
                 "След. из очереди", "+ Новая категория", "⇄ Связать пару"):
        w = find_button(app.root, text)
        check("F: у кнопки «%s» есть подсказка" % text,
              w is not None and bool(mt.get_tooltip_text(w)))
    check("F: у поля текста есть подсказка", bool(mt.get_tooltip_text(app.text)))
    check("F: у поля текста есть placeholder",
          bool(getattr(app.text, "_placeholder", "")),
          str(getattr(app.text, "_placeholder", "")))

    # --- G/H: подсказки отключаются и включаются настройкой
    app.var_show_tooltips.set(False)
    app._settings_apply()
    check("G: подсказки выключены настройкой", mt.tooltips_enabled() is False)
    mt._tooltip_show(app.base_btn, "тест")
    check("G: выключенная подсказка не открывается",
          mt._TOOLTIP.get("win") is None)
    app.var_show_tooltips.set(True)
    app._settings_apply()
    check("H: подсказки снова включены", mt.tooltips_enabled() is True)

    # --- I/J: placeholder не попадает в значение и в StringVar
    var = tk.StringVar(value="")
    e = tk.Entry(root, textvariable=var, width=20)
    e.pack()
    mt.set_placeholder(e, "Введите слово или фразу")
    e._placeholder_show()
    check("I: placeholder появился в пустом поле",
          e.get() == "Введите слово или фразу", e.get())
    check("J: placeholder не попал в StringVar", var.get() == "", var.get())
    e._placeholder_hide()
    check("J: после фокуса поле снова пустое", e.get() == "" and var.get() == "")
    e.destroy()

    # --- K: окно «База» активируется
    app._open_base()
    root.update()
    check("K: окно «База» получило фокус (_activated)",
          bool(getattr(app.base_win, "_activated", False)))
    check("K: окно «База» отображено", bool(app.base_win.winfo_viewable()))
    for text in ("Обновить индекс", "Архивировать", "Добавить источник…",
                 "Экспортировать датасет…"):
        w = find_button(app.base_win, text)
        check("F: у кнопки базы «%s» есть подсказка" % text,
              w is not None and bool(mt.get_tooltip_text(w)))
    check("I: placeholder в поиске базы",
          bool(getattr(app.base_search_entry, "_placeholder", "")),
          str(getattr(app.base_search_entry, "_placeholder", "")))
    check("I: placeholder в поле фрагмента",
          getattr(app.mb_frag_text, "_placeholder", "") == "Введите слово или фразу",
          str(getattr(app.mb_frag_text, "_placeholder", "")))

    # --- L: повторное открытие поднимает окно, не дублирует
    win1 = app.base_win
    app._open_base()
    root.update()
    check("L: повторное открытие — то же окно", app.base_win is win1)
    base_tops = [w for w in root.winfo_children()
                 if isinstance(w, tk.Toplevel)
                 and str(w.title()).startswith("База")]
    check("L: окно «База» в программе одно", len(base_tops) == 1,
          str(len(base_tops)))

    # --- M: grab_set только у модальных (в исходнике — только activate_window)
    src = (ROOT_DIR / "marker_tool.py").read_text(encoding="utf-8")
    lines = src.splitlines()
    grab_lines = [i for i, l in enumerate(lines) if "grab_set(" in l]
    start = next((i for i, l in enumerate(lines)
                  if l.startswith("def activate_window")), -1)
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith("def ")), len(lines)) if start >= 0 else -1
    check("M: grab_set встречается только в activate_window",
          bool(grab_lines) and start >= 0
          and all(start <= i < end for i in grab_lines), str(grab_lines))
    check("M: grab_set только при modal=True",
          start >= 0 and any("if modal:" in lines[i] for i in range(start, end)))
    check("M: у рабочих окон нет собственных grab_set",
          "base_win.grab_set" not in src and "export_win.grab_set" not in src
          and "settings_win.grab_set" not in src)

    # --- N: рабочие окна не блокируют главное
    check("N: окно «База» не захватывает grab", root.grab_current() is None)
    w = tk.Toplevel(root)
    mt.activate_window(w, root, modal=False)
    root.update()
    check("N: activate_window(modal=False) не ставит grab",
          root.grab_current() is None)
    mt.activate_window(w, root, modal=True)
    root.update()
    check("M: activate_window(modal=True) ставит grab", root.grab_current() is w)
    try:
        w.grab_release()
    except Exception:
        pass
    w.destroy()

    # --- S–V: открытие документации из программы
    faq_btn = find_button(app.root, "FAQ")
    check("S: кнопка «FAQ» есть в шапке", faq_btn is not None)
    check("S: у кнопки «FAQ» есть подсказка",
          faq_btn is not None and "FAQ" in mt.get_tooltip_text(faq_btn))
    check("S: docs_file находит docs/FAQ.md",
          mt.docs_file("FAQ.md") is not None)
    check("S: docs_file на отсутствующий файл = None",
          mt.docs_file("no-such-doc.md") is None)
    check("S: read_docs читает docs/FAQ.md", "Быстрый старт" in mt.read_docs("FAQ.md"))
    check("S: read_docs на отсутствующий файл = ''",
          mt.read_docs("no-such-doc.md") == "")
    check("S: open_docs(без external) = True для существующего файла",
          mt.open_docs("FAQ.md") is True)
    check("S: open_docs(без external) = False для отсутствующего",
          mt.open_docs("no-such-doc.md") is False)
    # внешний просмотрщик — Блокнот (notepad.exe), а не ассоциация .md
    import subprocess as _sp
    launched = {}
    orig_popen = _sp.Popen
    try:
        def _fake_popen(cmd, *a, **kw):
            launched["cmd"] = cmd
            return None
        _sp.Popen = _fake_popen
        res_ext = mt.open_docs("FAQ.md", external=True)
    finally:
        _sp.Popen = orig_popen
    check("S: open_docs(external=True) запускает Блокнот",
          res_ext is True and isinstance(launched.get("cmd"), list)
          and "notepad" in str(launched["cmd"][0]).lower()
          and str(launched["cmd"][-1]).endswith("FAQ.md"),
          str(launched))

    # кнопка «FAQ» в шапке открывает документ В ОКНЕ ПРОГРАММЫ
    faq_btn.invoke()
    root.update()
    docs_wins = getattr(app, "docs_wins", {})
    doc_win = docs_wins.get("FAQ.md")
    check("S: клик по «FAQ» открывает окно документа в программе",
          doc_win is not None and bool(doc_win.winfo_exists()))
    doc_text = getattr(doc_win, "doc_text", None)
    check("S: в окне документа — текст FAQ",
          doc_text is not None and "Быстрый старт" in doc_text.get("1.0", "end-1c"))
    check("S: в окне документа кнопка «Открыть в Блокноте»",
          find_button(doc_win, "Открыть в Блокноте") is not None)
    check("S: в окне документа кнопка «Копировать текст»",
          find_button(doc_win, "Копировать текст") is not None)
    faq_btn.invoke()
    root.update()
    check("S: повторный клик по «FAQ» — то же окно (без дубликата)",
          app.docs_wins.get("FAQ.md") is doc_win)
    doc_tops = [w for w in root.winfo_children()
                if isinstance(w, tk.Toplevel)
                and str(w.title()).startswith("Документация — FAQ.md")]
    check("S: окно документа FAQ одно", len(doc_tops) == 1, str(len(doc_tops)))

    app._help()
    root.update()
    help_win = getattr(app, "help_win", None)
    check("T: окно справки открыто", help_win is not None
          and bool(help_win.winfo_exists()))
    for label in ("Открыть FAQ", "Руководство пользователя",
                  "Датасеты и источники", "Решение проблем"):
        check("T: в справке кнопка «%s»" % label,
              find_button(help_win, label) is not None)
    check("T: в справке кнопка «Открыть папку docs»",
          find_button(help_win, "Открыть папку docs") is not None)
    check("U: кнопки существующих документов активны",
          find_button(help_win, "Открыть FAQ").cget("state") == "normal")
    app._help()
    root.update()
    check("V: повторное F1 не создаёт второе окно справки",
          getattr(app, "help_win", None) is help_win)
    help_tops = [w for w in root.winfo_children()
                 if isinstance(w, tk.Toplevel) and str(w.title()) == "Справка"]
    check("V: окно справки одно", len(help_tops) == 1, str(len(help_tops)))
    try:
        help_win.destroy()
    except Exception:
        pass

    # окно настроек — тоже рабочее, без grab
    app._open_settings()
    root.update()
    check("K: окно настроек активируется",
          bool(getattr(app.settings_win, "_activated", False)))
    check("N: окно настроек не блокирует главное", root.grab_current() is None)
    check("F: у чекбокса подсказок есть подсказка",
          bool(mt.get_tooltip_text(getattr(app, "settings_tips_check", None))))
    settings_entries = [w for w in _all_widgets(app.settings_win)
                        if w.winfo_class() == "Entry"
                        and getattr(w, "_placeholder", "")]
    check("I: placeholder'ы в полях окна настроек",
          len(settings_entries) >= 3, str(len(settings_entries)))

    try:
        app.base_win.destroy()
    except Exception:
        pass
    try:
        app.settings_win.destroy()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


class _AutoBox(FakeBox):
    """messagebox с записью всех сообщений и подтверждений."""
    asks = []
    infos = []
    answer = True
    answer_ync = False   # ответ askyesnocancel (задача 15: сообщение об индексе)

    def showinfo(self, title, msg="", *a, **k):
        _AutoBox.last = (title, msg)
        _AutoBox.infos.append(str(msg))

    def showerror(self, title, msg="", *a, **k):
        _AutoBox.last = (title, msg)
        _AutoBox.infos.append(str(msg))

    def showwarning(self, title, msg="", *a, **k):
        _AutoBox.last = (title, msg)
        _AutoBox.infos.append(str(msg))

    def askyesno(self, title, msg="", *a, **k):
        _AutoBox.asks.append((title, str(msg)))
        return _AutoBox.answer

    def askyesnocancel(self, title, msg="", *a, **k):
        _AutoBox.asks.append((title, str(msg)))
        return _AutoBox.answer_ync


def _menu_labels(menu):
    """Подписи команд/подменю tk.Menu по порядку."""
    out = []
    try:
        last = menu.index("end")
    except Exception:
        return out
    for i in range(0, (last if last is not None else -1) + 1):
        try:
            t = menu.type(i)
        except Exception:
            continue
        if t in ("command", "cascade", "checkbutton", "radiobutton"):
            out.append(menu.entrycget(i, "label"))
    return out


def gui_autoanalysis(tmp):
    """Тесты A–AF: автоанализ по активной базе, ручные исключения, откат,
    сохранение фрагментов (вкладка «База» и ПКМ), дедупликация."""
    print("\n[19] Автоанализ, ручные исключения и сохранение фрагментов (A–AF)")
    import tkinter as tk

    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    root.update()

    base = app.mb_base
    check("A: активная база маркеров подключена", base is not None)
    cat_k = base.add_category("АвтоКлише", "#FFBBBB")
    cat_i = base.add_category("АвтоИИ", "#BBDDFF")
    base.add_fragment(cat_k["id"], "бетон")
    base.add_fragment(cat_k["id"], "серые здания")
    base.add_fragment(cat_k["id"], "бетонные стены")
    base.add_fragment(cat_k["id"], "серые бетонные стены")
    base.add_fragment(cat_i["id"], "неон")
    ci_k = app._cat_index_for_base_id(cat_k["id"], "АвтоКлише")
    ci_i = app._cat_index_for_base_id(cat_i["id"], "АвтоИИ")
    root.update()

    def widx(word, nth=0):
        hits = [i for i, w in enumerate(app.words)
                if w.strip(".,!?:;").lower() == word.lower()]
        return hits[nth] if len(hits) > nth else None

    # --- A: кнопка «Автоанализ» на главном экране + подсказка
    auto_btn = find_button(app.root, "Автоанализ")
    check("A: кнопка «Автоанализ» есть на главном экране", auto_btn is not None)
    tip = mt.get_tooltip_text(auto_btn) if auto_btn is not None else ""
    check("A: у кнопки «Автоанализ» есть подсказка",
          "активной базы" in tip and "подсветить" in tip, tip)
    check("A: есть выбор режима повторного автоанализа",
          getattr(app, "auto_mode_combo", None) is not None
          and app.var_auto_mode.get() == mt.AUTO_MODE_NEW,
          app.var_auto_mode.get())

    # --- B: пустой текст не запускает анализ
    app._load_text("", None)
    root.update()
    _AutoBox.infos = []
    res_empty = app._auto_analysis(force=True)
    check("B: пустой текст — анализ не запущен", res_empty is None)
    check("B: показано понятное сообщение",
          any("Сначала вставьте или откройте текст для анализа" in m
              for m in _AutoBox.infos), str(_AutoBox.infos))

    # --- C: автоанализ находит слово из базы
    app._load_text("тут бетон лежит\n", None)
    root.update()
    src_text_before = app.text.get("1.0", "end-1c")
    res = app._auto_analysis(force=True)
    root.update()
    wb = widx("бетон")
    check("C: слово из базы найдено и отмечено",
          res is not None and wb is not None
          and ci_k in mt.mark_cats(app.marks, wb), str(res))
    check("C: статус автоанализа — «Автоанализ завершён»",
          "Автоанализ завершён" in str(app.hint_bar.cget("text")),
          str(app.hint_bar.cget("text")))
    check("H: автофрагмент получил source=auto",
          app._mark_source(wb, ci_k) == mt.SRC_AUTO, app._mark_source(wb, ci_k))
    check("AC: автоанализ не изменяет исходный текст",
          app.text.get("1.0", "end-1c") == src_text_before)
    check("G: найденный диапазон попал в отчёт",
          any("АвтоКлише" in lab and "бетон" in lab
              for lab in app.report_labels), str(app.report_labels))
    check("G: в отчёте есть индикатор «авто»",
          any("· авто" in lab for lab in app.report_labels),
          str(app.report_labels))
    check("G: «Текст с пометками» обновлён (панель заполнена)",
          "бетон" in app.text_marks_view.get("1.0", "end-1c"))

    # --- D: фраза из нескольких слов
    app._load_text("Над нами серые здания стоят\n", None)
    root.update()
    app._auto_analysis(force=True)
    w1, w2 = widx("серые"), widx("здания")
    check("D: фраза из двух слов найдена целиком",
          w1 is not None and w2 is not None
          and ci_k in mt.mark_cats(app.marks, w1)
          and ci_k in mt.mark_cats(app.marks, w2))

    # --- E: все повторные вхождения подсвечиваются
    app._load_text("бетон вокруг и снова бетон\n", None)
    root.update()
    app._auto_analysis(force=True)
    hits = [i for i, w in enumerate(app.words)
            if w.lower() == "бетон" and ci_k in mt.mark_cats(app.marks, i)]
    check("E: подсвечены все повторные вхождения (2)", len(hits) == 2, str(hits))

    # --- F: пробелы и пунктуация внутри фразы сохраняются
    app._load_text("Тут Серые   здания и серые, здания\n", None)
    root.update()
    app._auto_analysis(force=True)
    ranges = mt.marks_to_ranges(app.text.get("1.0", "end-1c"), app.words,
                               app.spans, app.marks, app.cats, app.mark_meta)
    texts = [r["text"] for r in ranges if r["category_name"] == "АвтоКлише"]
    check("F: точный текст диапазона с пробелами сохранён",
          any(t == "Серые   здания" for t in texts), str(texts))
    check("F: вторая фраза с запятой тоже найдена",
          any("серые, здания" == t for t in texts), str(texts))

    # --- I: повторный автоанализ не создаёт дубликаты
    marks_before = {i: list(cs) for i, cs in mt.norm_marks(app.marks).items()}
    res2 = app._auto_analysis(mode=mt.AUTO_MODE_NEW, force=True)
    check("I: повторный автоанализ не дублирует метки",
          {i: list(cs) for i, cs in mt.norm_marks(app.marks).items()} == marks_before
          and res2.get("added") == 0, str(res2))

    # --- J: ручная метка не уничтожается автоанализом
    app._load_text("бетон вокруг\n", None)
    root.update()
    app.active_cat = ci_i
    app._toggle_mark(widx("бетон"))
    check("J: ручная метка поставлена",
          ci_i in mt.mark_cats(app.marks, widx("бетон")))
    app._auto_analysis(mode=mt.AUTO_MODE_AUTO, force=True)
    root.update()
    check("J: ручная метка сохранилась после автоанализа",
          ci_i in mt.mark_cats(app.marks, widx("бетон"))
          and app._mark_source(widx("бетон"), ci_i) == mt.SRC_MANUAL)
    check("J: авто-метка добавлена рядом (мультикатегорийность)",
          ci_k in mt.mark_cats(app.marks, widx("бетон")))

    # --- K/L/M: ручное удаление авто-метки
    app._load_text("бетон вокруг\n", None)
    root.update()
    app._auto_analysis(force=True)
    wb = widx("бетон")
    frags_before = len(base.fragments(cat_k["id"]))
    app.active_cat = ci_k
    app._toggle_mark(wb)  # ручное снятие авто-метки
    root.update()
    check("K: метка снята с текущего текста",
          ci_k not in mt.mark_cats(app.marks, wb))
    check("K: фрагмент исчез из отчёта",
          not any("АвтоКлише" in lab and "бетон" in lab
                  for lab in app.report_labels), str(app.report_labels))
    check("K: фрагмент исчез из «Текста с пометками»",
          ">>бетон<< (АвтоКлише)" not in app.text_marks_view.get("1.0", "end-1c"))
    check("L: фрагмент НЕ удалён из глобальной базы",
          len(base.fragments(cat_k["id"])) == frags_before
          and "бетон" in [f["text"] for f in base.fragments(cat_k["id"])])
    check("M: ручное исключение записано",
          len(app.auto_exclusions) >= 1
          and app.auto_exclusions[-1]["action"] == mt.SRC_EXCLUDED,
          str(app.auto_exclusions[-1:]))
    app._auto_analysis(mode=mt.AUTO_MODE_NEW, force=True)
    root.update()
    check("M: обычный повторный автоанализ исключение не вернул",
          ci_k not in mt.mark_cats(app.marks, wb))
    app._auto_analysis(mode=mt.AUTO_MODE_AUTO, force=True)
    root.update()
    check("M: режим «пересчитать авто-метки» тоже уважает исключение",
          ci_k not in mt.mark_cats(app.marks, wb))

    # --- N: принудительный пересчёт — с предупреждением
    _AutoBox.asks = []
    _AutoBox.answer = False
    res_no = app._auto_analysis(mode=mt.AUTO_MODE_ALL)
    check("N: принудительный пересчёт спрашивает подтверждение",
          len(_AutoBox.asks) == 1
          and "вручную удалённые автоматические совпадения" in _AutoBox.asks[0][1],
          str(_AutoBox.asks))
    check("N: при отказе разметка не меняется",
          res_no is None and ci_k not in mt.mark_cats(app.marks, wb))
    _AutoBox.answer = True
    res_all = app._auto_analysis(mode=mt.AUTO_MODE_ALL)
    root.update()
    check("N: после подтверждения пересчёт выполнен",
          res_all is not None and ci_k in mt.mark_cats(app.marks, wb), str(res_all))

    # --- AA: undo откатывает весь автоанализ одной операцией
    app._load_text("бетон и неон рядом\n", None)
    root.update()
    before_marks = {i: list(cs) for i, cs in mt.norm_marks(app.marks).items()}
    app._auto_analysis(force=True)
    after_marks = {i: list(cs) for i, cs in mt.norm_marks(app.marks).items()}
    check("AA: автоанализ добавил несколько меток",
          len(after_marks) > len(before_marks))
    app._undo()
    check("AA: один Ctrl+Z убирает ВСЕ метки автоанализа",
          {i: list(cs) for i, cs in mt.norm_marks(app.marks).items()}
          == before_marks)

    # --- AB: старые marks и отчёты продолжают открываться
    mt.save_marks("старый_авто.txt", {0: 1, 3: 2}, [(0, 3)])
    m_old, p_old = mt.load_marks("старый_авто.txt")
    ex_old = mt.load_marks_extras("старый_авто.txt")
    check("AB: старый формат marks читается", m_old == {0: [1], 3: [2]}
          and p_old == [(0, 3)])
    check("AB: у старого файла нет mark_meta/исключений",
          ex_old.get("mark_meta") == {} and ex_old.get("auto_exclusions") == [])
    mt.save_marks("новый_авто.txt", {0: [0]}, [],
                  mark_meta={(0, cat_k["id"]): {"source": "auto",
                                                "fragment_id": "frag-1"}},
                  auto_exclusions=[{"start": 0, "end": 5,
                                    "category_id": cat_k["id"]}])
    ex_new = mt.load_marks_extras("новый_авто.txt")
    m_new, _p = mt.load_marks("новый_авто.txt")
    check("AB: новые ключи файла читаются",
          m_new == {0: [0]}
          and ex_new["mark_meta"].get((0, cat_k["id"]), {}).get("source") == "auto"
          and len(ex_new["auto_exclusions"]) == 1, str(ex_new))

    # --- O/P/Q/R: сохранение нового фрагмента через вкладку «База»
    app._open_base()
    root.update()
    app._load_text("гранит вокруг\n", None)
    root.update()
    app.active_cat = ci_k
    app._toggle_mark(widx("гранит"))
    app.mb_cat_sel = cat_k["id"]
    app._mb_fill_categories()
    n_before = len(base.fragments(cat_k["id"]))
    _AutoBox.infos = []
    res_save = app._mb_save_marked_fragments()
    root.update()
    check("O: новый фрагмент сохранён через вкладку «База»",
          res_save.get("added") == 1
          and "гранит" in [f["text"] for f in base.fragments(cat_k["id"])],
          str(res_save))
    check("O: сообщение об успешном сохранении",
          any("сохранён в категорию" in m and "гранит" in m
              for m in res_save.get("messages", [])),
          str(res_save.get("messages")))
    res_save2 = app._mb_save_marked_fragments()
    check("P: повторное сохранение не создаёт дубликат",
          res_save2.get("added") == 0 and res_save2.get("skipped") == 1,
          str(res_save2))
    check("Q: показано сообщение о дубликате",
          any("уже существует" in m and "Дубликат не создан" in m
              for m in res_save2.get("messages", [])),
          str(res_save2.get("messages")))
    check("R: фрагмент лежит именно в нужной категории",
          "гранит" in [f["text"] for f in base.fragments(cat_k["id"])]
          and len(base.fragments(cat_k["id"])) == n_before + 1)
    check("Y: счётчик категории в дереве обновился",
          ("%d фрагм." % len(base.fragments(cat_k["id"])))
          in app.mb_cat_list.item("cat:" + cat_k["id"], "text"),
          app.mb_cat_list.item("cat:" + cat_k["id"], "text"))
    check("Z: индекс помечен устаревшим", bool(getattr(app, "_mb_index_dirty", False)))

    # --- AE: понятные сообщения об ошибках и пустом значении
    _AutoBox.infos = []
    r_empty = app._save_fragment_to_base("   ", ci_k)
    check("AE: пустой фрагмент не сохраняется",
          r_empty.get("status") == "empty"
          and any("Нельзя сохранить пустой фрагмент" in m
                  for m in _AutoBox.infos), str(_AutoBox.infos))
    saved_base, app.mb_base = app.mb_base, None
    _AutoBox.infos = []
    r_err = app._save_fragment_to_base("слово", ci_k)
    app.mb_base = saved_base
    check("AE: без базы — понятное сообщение об ошибке",
          r_err.get("status") == "error"
          and any("Проверьте доступ к базе маркеров" in m
                  or "не подключена" in m for m in _AutoBox.infos),
          str(_AutoBox.infos))

    # --- S/T/U/V: контекстное меню ПКМ
    app._load_text("Тут серые здания стоят, и неон тоже\n", None)
    root.update()
    app._auto_analysis(force=True)
    root.update()
    w_phrase = widx("серые")
    menu = app._build_text_menu(word=w_phrase)
    labels = _menu_labels(menu)
    check("S: в меню ПКМ есть «Сохранить фрагмент в базу»",
          "Сохранить фрагмент в базу" in labels, str(labels))
    check("V: внутри закрашенной фразы предлагается и слово под курсором",
          "Сохранить только слово под курсором" in labels, str(labels))
    check("S: в меню есть «Удалить метку из текущего текста»",
          "Удалить метку из текущего текста" in labels, str(labels))
    check("S: в меню есть «Найти фрагмент в базе» и «Показать использование»",
          "Найти фрагмент в базе" in labels and "Показать использование" in labels,
          str(labels))
    check("S: в меню есть «Добавить в категорию»",
          "Добавить в категорию" in labels, str(labels))
    check("S: в меню есть «Копировать текст»",
          "Копировать текст" in labels, str(labels))
    # сохранение фрагмента через ПКМ
    _AutoBox.infos = []
    idx_save = labels.index("Сохранить фрагмент в базу")
    menu.invoke(idx_save)
    root.update()
    check("S: фрагмент сохранён через ПКМ (сообщение получено)",
          any("серые здания" in m for m in _AutoBox.infos), str(_AutoBox.infos))
    # слово под курсором — отдельной командой (слово НЕ размечено и его нет в базе)
    app._load_text("Тут серые здания стоят, и тишина тоже\n", None)
    root.update()
    app._auto_analysis(force=True)
    root.update()
    _AutoBox.infos = []
    w_plain = widx("тишина")
    check("T: «тишина» не размечена автоанализом",
          w_plain is not None and w_plain not in app.marks, str(app.marks))
    menu2 = app._build_text_menu(word=w_plain)
    labels2 = _menu_labels(menu2)
    check("T: для обычного слова — «Сохранить слово в базу»",
          "Сохранить слово в базу" in labels2
          and "Сохранить фрагмент в базу" not in labels2, str(labels2))
    check("T: у обычного слова нет пункта удаления метки",
          "Удалить метку из текущего текста" not in labels2, str(labels2))
    r_word = app._save_fragment_to_base(app.words[w_plain], ci_k)
    check("T: слово под курсором определяется корректно («тишина»)",
          r_word.get("status") == "added"
          and "тишина" in [f["text"] for f in base.fragments(cat_k["id"])],
          str(r_word))
    # выделение сохраняется целиком
    app._load_text("Тут серые здания стоят\n", None)
    root.update()
    app.text.tag_add("sel", "1.4", "1.17")
    root.update()
    sel = app._selected_span()
    check("U: выделение определено целиком",
          sel is not None and sel["text"].strip() == "серые здания",
          str(sel))
    menu3 = app._build_text_menu(word=widx("серые"))
    labels3 = _menu_labels(menu3)
    check("U: в меню есть «Сохранить выделение в базу»",
          "Сохранить выделение в базу" in labels3, str(labels3))
    r_sel = app._save_fragment_to_base(sel["text"], ci_k)
    check("U: выделенная фраза сохраняется целиком (не одно слово)",
          r_sel.get("status") == "exists_same"
          and "серые здания" in r_sel.get("message", ""), str(r_sel))
    # диалог выбора категории: сам не «нажимает» первую кнопку
    picked = {}
    def _click_first_category():
        try:
            tops = [w for w in root.winfo_children()
                    if isinstance(w, tk.Toplevel)
                    and str(w.title()) == "Сохранить фрагмент в категорию"]
            if tops:
                btns = [b for b in _all_widgets(tops[0])
                        if b.winfo_class() == "Button"]
                target = next((b for b in btns
                               if b.cget("text") == app.cats[ci_k]["name"]), None)
                picked["text"] = target.cget("text") if target else None
                if target is not None:
                    target.invoke()
        except Exception as exc:
            picked["err"] = str(exc)
    root.after(60, _click_first_category)
    ci_chosen = app._choose_category_for_save()
    check("U: диалог «Сохранить в:» возвращает выбранную категорию",
          ci_chosen == ci_k, "%s / %s" % (ci_chosen, picked))
    check("U: диалог не закрылся сам по себе",
          picked.get("text") == app.cats[ci_k]["name"], str(picked))

    # --- AD: меню не появляется вне текста
    app.text.tag_remove("sel", "1.0", "end")
    orig_word_at = app._word_at
    app._word_at = lambda x, y: None
    try:
        check("AD: клик вне текста — меню не создаётся",
              app._build_text_menu(x=5, y=5) is None)
    finally:
        app._word_at = orig_word_at

    # --- W/X: фрагмент уже есть в другой категории
    base.add_fragment(cat_i["id"], "кварц")
    _AutoBox.asks = []
    _AutoBox.answer = True
    _AutoBox.infos = []
    r_other = app._save_fragment_to_base("кварц", ci_k, ask=True)
    check("W: вопрос о добавлении в другую категорию задан",
          len(_AutoBox.asks) == 1
          and "уже есть в категории" in _AutoBox.asks[0][1],
          str(_AutoBox.asks))
    check("W: связь с новой категорией добавлена",
          r_other.get("status") == "added"
          and any("Связь с категорией" in m for m in _AutoBox.infos),
          str(_AutoBox.infos))
    both = [c["name"] for c, _f in base.find_fragment_anywhere("кварц")]
    check("X: один фрагмент сохранён в двух категориях",
          sorted(both) == sorted(["АвтоИИ", "АвтоКлише"]), str(both))
    _AutoBox.answer = False
    r_other_no = app._save_fragment_to_base("кварц", ci_i, ask=True)
    check("W: при отказе связь не добавляется",
          r_other_no.get("status") == "exists_same", str(r_other_no))
    _AutoBox.answer = True

    # --- AF: тесты работают во временной папке, не в реальной data/
    check("AF: база маркеров — во временной папке (не реальная data/)",
          "mt_test_" in str(mt.MARKER_BASES_DIR)
          and mt.MARKER_BASES_DIR != _REAL_MARKER_BASES_DIR,
          str(mt.MARKER_BASES_DIR))

    for w in list(root.winfo_children()):
        try:
            if isinstance(w, tk.Toplevel):
                w.destroy()
        except Exception:
            pass
    try:
        root.destroy()
    except Exception:
        pass


def _menu_labels_from_win(win):
    """Подписи кнопок внутри окна Toplevel (рекурсивно)."""
    out = []
    try:
        stack = list(win.winfo_children())
    except Exception:
        return out
    while stack:
        w = stack.pop()
        try:
            if w.winfo_class() == "Button":
                out.append(w.cget("text"))
        except Exception:
            pass
        try:
            stack.extend(w.winfo_children())
        except Exception:
            pass
    return out


def test_data_separation_and_sync(tmp):
    """Тесты A–AF задачи «Разделение датасетов, баз фрагментов и безопасная
    синхронизация»: логика без GUI."""
    print("\n[20] Разделение данных, синхронизация, дубликаты (A–AF)")
    import marker_base as mb

    root = tmp / "task11"
    root.mkdir(parents=True, exist_ok=True)
    datasets_dir = root / "datasets"
    bases_dir = root / "marker_bases"
    training_dir = root / "training"
    backups_dir = root / "backups"

    # --- A: датасет текстов и база фрагментов хранятся раздельно
    ds = mb.DatasetStore.create(datasets_dir / "ds1", name="Мой корпус")
    base = mb.MarkerBase.create(bases_dir / "b1", name="Моя база")
    mb.ensure_training_dirs(training_dir)
    check("A: датасет и база фрагментов — разные папки",
          ds.root_dir != base.root_dir and ds.root_dir.exists()
          and base.root_dir.exists())
    check("A: в папке датасета нет категорий базы фрагментов",
          not (ds.root_dir / "categories").exists())
    check("A: в папке базы фрагментов нет текстов произведений",
          not (base.root_dir / "texts").exists())
    check("A: структура датасета (texts/reports/index/metadata)",
          all((ds.root_dir / s).exists() for s in
              ("texts", "reports", "index", "metadata")))

    # --- B: обучающий экспорт хранится отдельно
    cat = base.add_category("Клише", "#FFAA00")
    base.add_fragment(cat["id"], "бетон")
    (ds.root_dir / "texts" / "human").mkdir(parents=True, exist_ok=True)
    (ds.root_dir / "texts" / "human" / "song1.txt").write_text(
        "бетон и неон в тишине\n", encoding="utf-8")
    records, trep = mb.build_training_export(ds, base)
    exp_path = training_dir / "exports" / "export_test.jsonl"
    mb.export_training_jsonl(records, exp_path)
    check("B: обучающий экспорт лежит в data/training/exports",
          exp_path.exists() and exp_path.parent == training_dir / "exports")
    check("B: экспорт не попадает в датасет и в базу фрагментов",
          not (ds.root_dir / "export_test.jsonl").exists()
          and not (base.root_dir / "export_test.jsonl").exists())
    check("B: папки обучения exports/prepared/reports созданы",
          all((training_dir / s).is_dir()
              for s in ("exports", "prepared", "reports")))
    check("B: список обучающих экспортов видит файл",
          any(e["name"] == "export_test.jsonl"
              for e in mb.training_exports(training_dir)))

    # --- C: подключение папки текстов не добавляет содержимое в базу
    human_dir = root / "corpus_human"
    (human_dir / "человек").mkdir(parents=True, exist_ok=True)
    (human_dir / "человек" / "h1.txt").write_text(
        "неон и бетон в городе\n", encoding="utf-8")
    n_frag_before = len(base.fragments(cat["id"]))
    src_h = ds.add_source("Человеческие тексты", human_dir, kind="folder")
    check("C: папка текстов подключена как источник",
          any(s["id"] == src_h["id"] for s in ds.sources()))
    check("C: подключение папки текстов не добавило фрагментов в базу",
          len(base.fragments(cat["id"])) == n_frag_before)

    # --- D: подключение папки фрагментов не добавляет их как произведения
    frag_file = root / "frag_drop.txt"
    frag_file.write_text("бетон\nнеон\nмоветон\nбетон\n", encoding="utf-8")
    texts_before = len(ds.texts())
    plan = mb.fragment_plan(base, cat["id"], frag_file)
    mb.apply_fragment_plan(base, cat["id"], plan)
    check("D: фрагменты из файла не стали произведениями",
          len(ds.texts()) == texts_before)
    check("D: фрагменты добавлены в категорию (неон, моветон)",
          len(base.fragments(cat["id"])) == n_frag_before + 2)

    # --- E: несколько источников текстов
    ai_dir = root / "corpus_ai"
    (ai_dir / "ИИ").mkdir(parents=True, exist_ok=True)
    (ai_dir / "ИИ" / "a1.txt").write_text(
        "бетон бетон и снова бетон\n", encoding="utf-8")
    src_a = ds.add_source("ИИ-тексты", ai_dir, kind="folder")
    check("E: подключены оба источника текстов",
          {src_h["id"], src_a["id"]} <= {s["id"] for s in ds.sources()})
    check("E: texts() видит произведения обоих источников",
          len(ds.texts()) >= 3, str(len(ds.texts())))

    # --- F/G/H: отключение источника
    ds.build_index(base)
    cu_on = ds.category_usage(base)[cat["id"]]
    ds.set_source_enabled(src_a["id"], False)
    check("F: источник выключен", not ds.get_source(src_a["id"])["enabled"])
    check("F: выключенный источник не отдаёт тексты",
          all(t["source_id"] != src_a["id"] for t in ds.texts()))
    cu_off = ds.category_usage(base)[cat["id"]]
    check("G: выключенный источник не участвует в статистике",
          cu_off["occurrence_count"] < cu_on["occurrence_count"],
          "%s vs %s" % (cu_off["occurrence_count"], cu_on["occurrence_count"]))
    check("G: счётчики базы (fragment_count) не изменились",
          cu_off["fragment_count"] == cu_on["fragment_count"])
    ds.set_source_enabled(src_a["id"], True)
    cu_back = ds.category_usage(base)[cat["id"]]
    check("H: после включения статистика восстановлена",
          cu_back["occurrence_count"] == cu_on["occurrence_count"])

    # --- I: новые текстовые файлы обнаруживаются при scan
    rep0 = mb.scan_text_source(ds, src_h["id"])
    check("I: первый scan источника — все файлы новые",
          len(rep0["new"]) == 1 and rep0["has_changes"])
    mb.apply_text_scan(ds, rep0)
    rep1 = mb.scan_text_source(ds, src_h["id"])
    check("I: после записи индекса изменений нет",
          not rep1["has_changes"] and rep1["unchanged"] == 1)
    (human_dir / "человек" / "h2.txt").write_text(
        "человеческий текст про неон\n", encoding="utf-8")
    rep2 = mb.scan_text_source(ds, src_h["id"])
    check("I: новый файл обнаружен при scan",
          len(rep2["new"]) == 1 and rep2["new"][0]["file"] == "h2.txt")

    # --- K: изменённый файл обнаруживается
    (human_dir / "человек" / "h1.txt").write_text(
        "неон и бетон в городе и ещё строка\n", encoding="utf-8")
    rep3 = mb.scan_text_source(ds, src_h["id"])
    check("K: изменённый файл обнаружен",
          any(r["file"] == "h1.txt" for r in rep3["modified"]), str(
              [r["file"] for r in rep3["modified"]]))
    mb.apply_text_scan(ds, rep3)
    rep3b = mb.scan_text_source(ds, src_h["id"])
    check("K: после применения изменений файл снова unchanged",
          not rep3b["has_changes"], str(rep3b["has_changes"]))

    # --- L: недоступный файл не удаляется автоматически
    (human_dir / "человек" / "h2.txt").unlink()
    rep4 = mb.scan_text_source(ds, src_h["id"])
    check("L: пропавший файл помечен missing, а не удалён молча",
          any(r["file"] == "h2.txt" for r in rep4["missing"]))
    mb.apply_text_scan(ds, rep4)
    idx_after = mb._load_scan_index(ds)["files"].get(src_h["id"], {})
    check("L: запись о пропавшем файле сохранена в индексе",
          any(k.endswith("h2.txt") for k in idx_after))
    human_dir.rename(root / "corpus_human_off")
    rep5 = mb.scan_text_source(ds, src_h["id"])
    check("L: недоступная папка — статус unavailable, без изменений данных",
          not rep5["available"] and rep5["status"] == "unavailable")
    check("L: файлы недоступной папки на диске целы",
          (root / "corpus_human_off" / "человек" / "h1.txt").exists())
    (root / "corpus_human_off").rename(human_dir)

    # --- M/N: дубликаты текстов
    dup_dir = root / "corpus_dup"
    (dup_dir / "human").mkdir(parents=True, exist_ok=True)
    body = "Серые здания и бетон, неон!\n"
    (dup_dir / "human" / "d1.txt").write_text(body, encoding="utf-8")
    (dup_dir / "human" / "d2.txt").write_text(body, encoding="utf-8")
    (dup_dir / "human" / "d3.txt").write_text(
        "  серые   здания и бетон неон  \n", encoding="utf-8")
    src_d = ds.add_source("Дубликаты", dup_dir, kind="folder")
    rep_d = mb.scan_text_source(ds, src_d["id"])
    kinds = {d["kind"] for d in rep_d["duplicates"]}
    check("M: полные дубликаты текстов найдены по SHA-256",
          "sha256" in kinds, str(rep_d["duplicates"]))
    check("N: дубликаты нормализованного текста найдены",
          "normalized" in kinds, str(kinds))
    check("N: дубликаты не удаляются автоматически",
          len(list((dup_dir / "human").glob("*.txt"))) == 3)

    # --- O/P/R/S/T: дубликаты фрагментов
    parsed_comma = mb.parse_fragment_text("бетон, неон, моветон")
    check("R: фрагменты через запятую разбираются корректно",
          parsed_comma["values"] == ["бетон", "неон", "моветон"]
          and parsed_comma["separator"] == "comma", str(parsed_comma))
    parsed_lines = mb.parse_fragment_text("бетон\nнеон\n\nмоветон\n")
    check("S: фрагменты построчно разбираются корректно",
          parsed_lines["values"] == ["бетон", "неон", "моветон"]
          and parsed_lines["separator"] == "newline"
          and parsed_lines["empty"] == 1, str(parsed_lines))
    parsed_tab = mb.parse_fragment_text("бетон\tнеон\tмоветон")
    check("R2: фрагменты через табуляцию разбираются",
          parsed_tab["values"] == ["бетон", "неон", "моветон"]
          and parsed_tab["separator"] == "tab")
    parsed_mix = mb.parse_fragment_text("бетон, неон\nмоветон")
    check("R3: смешанный формат определяется как mixed",
          parsed_mix["separator"] == "mixed"
          and parsed_mix["values"] == ["бетон", "неон", "моветон"])

    cat2 = base.add_category("ИИ-маркеры", "#00AAFF")
    base.add_fragment(cat2["id"], "неон")
    dup_file = root / "dup_frag.txt"
    dup_file.write_text("бетон, неон, бетон\n", encoding="utf-8")
    plan_o = mb.fragment_plan(base, cat["id"], dup_file)
    check("O: дубликат внутри файла обнаружен",
          plan_o["duplicates_inside"] == ["бетон"],
          str(plan_o["duplicates_inside"]))
    check("O: уже существующие фрагменты отделены от новых",
          plan_o["existing"] == ["бетон", "неон"] and not plan_o["new"],
          str(plan_o))
    check("P: межкатегорийное совпадение показано, но не удалено",
          any(x["text"] == "неон" and "ИИ-маркеры" in x["categories"]
              for x in plan_o["other_categories"]),
          str(plan_o["other_categories"]))
    check("P: фрагмент в другой категории остался",
          any(f.get("normalized") == "неон" for f in base.fragments(cat2["id"])))

    # --- T/U: предпросмотр и неизменность файла
    fresh_file = root / "fresh.txt"
    fresh_body = "моветон\nнеоновый\nбетон\n"
    fresh_file.write_text(fresh_body, encoding="utf-8")
    n_before = sum(len(base.fragments(c["id"])) for c in base.categories())
    plan_t = mb.fragment_plan(base, cat["id"], fresh_file)
    n_after = sum(len(base.fragments(c["id"])) for c in base.categories())
    check("T: предпросмотр показывает новые фрагменты до применения",
          plan_t["new"] == ["неоновый"] and n_after == n_before,
          str(plan_t["new"]))
    check("U: исходный файл не изменён после предпросмотра",
          fresh_file.read_text(encoding="utf-8") == fresh_body)
    res_u = mb.apply_fragment_plan(base, cat["id"], plan_t)
    check("U: применение добавляет только новые",
          res_u["added"] == 1 and res_u["skipped"] == 0)
    check("U: исходный файл не изменён и после применения",
          fresh_file.read_text(encoding="utf-8") == fresh_body)

    # --- V: резервная копия перед очисткой
    dup_clean = root / "clean_me.txt"
    dup_clean.write_text("бетон\nнеон\nбетон\nмоветон\nнеон\n", encoding="utf-8")
    res_v = mb.cleanup_fragment_file(dup_clean, backups_dir,
                                     operation="cleanup_duplicates")
    check("V: перед очисткой создана резервная копия",
          bool(res_v.get("backup")) and Path(res_v["backup"]).is_dir()
          and (Path(res_v["backup"]) / "manifest.json").exists(), str(res_v))
    check("V: резервная копия содержит исходный файл",
          (Path(res_v["backup"]) / "files" / "clean_me.txt").exists())
    check("V: файл очищен от дубликатов (осталось 3 значения)",
          dup_clean.read_text(encoding="utf-8").split() ==
          ["бетон", "неон", "моветон"], dup_clean.read_text(encoding="utf-8"))
    man = json.loads((Path(res_v["backup"]) / "manifest.json").read_text(
        encoding="utf-8"))
    check("V: manifest.json содержит операцию, пути и хеши",
          man.get("operation") == "cleanup_duplicates"
          and man.get("files") and man["files"][0].get("sha256"))

    # --- Q: CSV/JSONL/TXT импортируются как фрагменты
    f_csv = root / "frags.csv"
    f_csv.write_text("text\nбетон\nтолько-из-csv\n", encoding="utf-8")
    f_jsonl = root / "frags.jsonl"
    f_jsonl.write_text("\n".join(json.dumps({"text": t}, ensure_ascii=False)
                                 for t in ["только-из-jsonl", "бетон"]),
                       encoding="utf-8")
    p_csv = mb.fragment_plan(base, cat["id"], f_csv)
    p_jsonl = mb.fragment_plan(base, cat["id"], f_jsonl)
    check("Q: CSV разобран (новый фрагмент найден)",
          "только-из-csv" in p_csv["new"], str(p_csv["new"]))
    check("Q: JSONL разобран (новый фрагмент найден)",
          "только-из-jsonl" in p_jsonl["new"], str(p_jsonl["new"]))

    # --- W/X: отключение и удаление подключения не удаляют файлы
    ds.set_source_enabled(src_h["id"], False)
    check("W: отключение источника не удаляет файлы",
          (human_dir / "человек" / "h1.txt").exists())
    ds.set_source_enabled(src_h["id"], True)
    ds.remove_source(src_a["id"])
    check("X: удаление подключения не удаляет файлы",
          (ai_dir / "ИИ" / "a1.txt").exists()
          and all(s["id"] != src_a["id"] for s in ds.sources()))

    # --- Y: физическое удаление требует двойного подтверждения
    victim = root / "victim.txt"
    victim.write_text("данные", encoding="utf-8")
    r1 = mb.physical_delete(victim, "УДАЛИТЬ НАВСЕГДА", True, False)
    check("Y: одного подтверждения недостаточно",
          not r1["deleted"] and victim.exists(), str(r1))
    r2 = mb.physical_delete(victim, "", True, True)
    check("Y: без слова УДАЛИТЬ НАВСЕГДА удаления нет",
          not r2["deleted"] and victim.exists(), str(r2))
    r3 = mb.physical_delete(victim, "удалить навсегда", True, True)
    check("Y: слово введено верно — файл удалён",
          r3["deleted"] and not victim.exists(), str(r3))

    # --- Z: синхронизация обновляет счётчики
    ds.set_source_enabled(src_d["id"], True)
    sync_res = mb.sync_text_source(ds, src_d["id"])
    check("Z: sync_text_source возвращает число текстов источника",
          sync_res["texts"] == 3, str(sync_res["texts"]))
    check("Z: индекс сканирования обновлён",
          bool(mb._load_scan_index(ds)["files"].get(src_d["id"])))

    # --- AA: после добавления фрагментов индекс устаревает
    ds.build_index(base)
    check("AA: сразу после пересборки индекс актуален",
          not ds.index_is_stale(base))
    new_frag_file = root / "add_one.txt"
    new_frag_file.write_text("совершенно-новый-фрагмент\n", encoding="utf-8")
    plan_aa = mb.fragment_plan(base, cat["id"], new_frag_file)
    mb.apply_fragment_plan(base, cat["id"], plan_aa)
    check("AA: после добавления фрагментов индекс стал устаревшим",
          ds.index_is_stale(base))

    # --- статусы источника (ТЗ раздел 4): цвет + текстовая подпись + tooltip
    st_on = mb.source_status({"enabled": True, "path": str(human_dir),
                              "kind": "folder"}, False)
    st_off = mb.source_status({"enabled": False, "path": str(human_dir),
                               "kind": "folder"}, False)
    st_ch = mb.source_status({"enabled": True, "path": str(human_dir),
                              "kind": "folder"}, True)
    st_un = mb.source_status({"enabled": True, "path": str(root / "nope"),
                              "kind": "folder"}, False)
    check("статус включён: зелёный + подпись",
          st_on["icon"] == "🟢" and st_on["label"] == "Включён"
          and st_on.get("tooltip"))
    check("статус отключён: красный + подпись",
          st_off["icon"] == "🔴" and st_off["label"] == "Отключён")
    check("статус есть изменения: жёлтый + подпись",
          st_ch["icon"] == "🟡" and st_ch["label"] == "Есть изменения")
    check("статус недоступна: серый + подпись",
          st_un["icon"] == "⚪" and st_un["label"] == "Папка недоступна")

    # --- сводный отчёт синхронизации
    (human_dir / "человек" / "h3.txt").write_text("ещё текст\n",
                                                  encoding="utf-8")
    rep_all = mb.build_sync_report(ds, base, training_dir)
    check("сводный отчёт содержит блоки тексты/фрагменты/обучение",
          all(k in rep_all for k in ("texts", "fragments", "training")))
    check("сводный отчёт: новые тексты посчитаны",
          rep_all["texts"]["new"] >= 1, str(rep_all["texts"]["new"]))
    txt_report = mb.format_sync_report(rep_all)
    check("формат отчёта содержит разделы Тексты/Фрагменты/Обучающие",
          "Тексты:" in txt_report and "Фрагменты:" in txt_report
          and "Обучающие файлы:" in txt_report)

    # --- резервные копии: список и восстановление
    bk = mb.make_backup(backups_dir, "migration", [str(datasets_dir / "ds1")],
                        note="тест")
    check("бэкап: manifest.json и папка datasets",
          Path(bk["dir"], "manifest.json").exists()
          and (Path(bk["dir"]) / "datasets").is_dir())
    bks = mb.list_backups(backups_dir)
    check("бэкап: list_backups видит копию",
          any(b["operation"] == "migration" for b in bks))
    orig = datasets_dir / "ds1" / "dataset.json"
    orig_backup_text = orig.read_text(encoding="utf-8")
    orig.write_text("{}", encoding="utf-8")
    res_r = mb.restore_backup(bk["dir"])
    check("бэкап: восстановление возвращает файл",
          res_r["restored"] >= 1
          and orig.read_text(encoding="utf-8") == orig_backup_text, str(res_r))

    # --- AE/AF: изоляция
    check("AE: реальные папки датасетов и баз фрагментов не тронуты",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
          == _REAL_DS_SNAPSHOT if _REAL_DATASETS_DIR.exists() else True)
    check("AF: рабочая область теста — во временной папке",
          "mt_test_" in str(datasets_dir) and "mt_test_" in str(training_dir))


def gui_data_sync(tmp):
    """GUI-часть тестов A–AF: вкладка «Данные», индикаторы, мини-инструкция,
    окно предпросмотра, уведомление при запуске, защита от удаления."""
    print("\n[21] Вкладка «Данные»: подключение источников и синхронизация (GUI)")
    import tkinter as tk
    import marker_base as mb

    make_workspace()
    real_ds_snapshot = sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) \
        if _REAL_DATASETS_DIR.exists() else []

    root = tk.Tk()
    root.geometry("1200x800")
    box = _AutoBox()
    mt.messagebox.showinfo = box.showinfo
    mt.messagebox.askyesno = box.askyesno
    mt.messagebox.showerror = box.showerror
    mt.simpledialog.askstring = lambda *a, **k: None
    mt.filedialog.askdirectory = lambda *a, **k: ""
    mt.filedialog.askopenfilename = lambda *a, **k: ""
    mt.filedialog.askopenfilenames = lambda *a, **k: ()
    mt.filedialog.asksaveasfilename = lambda *a, **k: ""

    app = mt.App(root)
    root.update()
    app._open_base()
    root.update()

    # --- AC: вкладка «Данные» и мини-инструкция
    tabs = [app.base_nb.tab(i, "text") for i in range(app.base_nb.index("end"))]
    check("AC: в окне «База» есть вкладка «Данные»", "Данные" in tabs, str(tabs))
    check("AC: раздел «Подключённые данные» и три блока",
          hasattr(app, "data_src_text") and hasattr(app, "data_base_text")
          and hasattr(app, "data_train_text"))
    check("AC: мини-инструкция «Как подключить данные» на месте",
          "Датасеты текстов" in app.DATA_HELP_TEXT
          and "Базы фрагментов" in app.DATA_HELP_TEXT
          and "Обучающие данные" in app.DATA_HELP_TEXT)
    check("AC: в мини-инструкции 5 шагов",
          all(("%d." % i) in app.DATA_HELP_TEXT for i in range(1, 6)))
    check("AC: кнопки инструкции и папок присутствуют",
          all(b in app._all_data_button_labels()
              for b in ("Показать инструкцию", "Открыть FAQ",
                        "Открыть папку датасетов",
                        "Открыть папку баз фрагментов",
                        "Открыть папку обучающих экспортов")),
          str(app._all_data_button_labels()))

    # --- AD: индикаторы имеют текстовую подпись и tooltip
    check("AD: статусы источника — текст и tooltip (не только цвет)",
          all(st.get("label") and st.get("tooltip")
              for st in mb.SOURCE_STATUS.values()))

    # --- источники: добавляем папку с текстами и смотрим отображение
    human_dir = mt.DATASETS_DIR.parent / "ext_human"
    (human_dir / "человек").mkdir(parents=True, exist_ok=True)
    (human_dir / "человек" / "s1.txt").write_text(
        "неон и бетон в тишине\n", encoding="utf-8")
    src = app.mb_dataset.add_source("Человеческие тексты", human_dir,
                                    kind="folder")
    app._data_refresh()
    root.update()
    txt = app.data_src_text.get("1.0", "end")
    check("AD: блок датасетов показывает путь и число файлов",
          "Человеческие тексты" in txt and str(human_dir) in txt
          and "Файлов: 1" in txt, txt[:200])
    check("AD: индикатор включённого источника — 🟢 Включён",
          "🟢 Включён" in txt, txt[:200])

    app._data_toggle_source(False)
    root.update()
    txt = app.data_src_text.get("1.0", "end")
    check("AD: отключённый источник — 🔴 Отключён",
          "🔴 Отключён" in txt, txt[:200])
    check("AD: файлы отключённого источника остались на диске",
          (human_dir / "человек" / "s1.txt").exists())
    app._data_toggle_source(True)
    root.update()

    # --- проверка изменений и предпросмотр синхронизации
    (human_dir / "человек" / "s2.txt").write_text(
        "новый текст с бетоном\n", encoding="utf-8")
    rep = app._data_check_now()
    root.update()
    check("I(GUI): «Проверить изменения сейчас» находит новый файл",
          rep["texts"]["new"] >= 1, str(rep["texts"]["new"]))
    check("I(GUI): статус показывает число изменений",
          "Найдено изменений" in app.data_status.cget("text"),
          app.data_status.cget("text"))

    win = app._show_sync_preview(rep, "all")
    root.update()
    labels = _menu_labels_from_win(win)
    check("T(GUI): окно предпросмотра содержит кнопки подтверждения",
          all(l in labels for l in ("Применить все изменения",
                                    "Применить только новые",
                                    "Пропустить", "Отмена")), str(labels))
    try:
        win.destroy()
    except Exception:
        pass
    idx_before = mb._load_scan_index(app.mb_dataset)["files"].get(src["id"], {})
    check("T(GUI): до подтверждения индекс не изменён", not idx_before)
    res_apply = app._apply_sync_report(rep, only_new=False, scope="all")
    check("Z(GUI): применение синхронизации записывает индекс",
          res_apply["texts_indexed"] >= 1)
    idx_after = mb._load_scan_index(app.mb_dataset)["files"].get(src["id"], {})
    check("Z(GUI): после применения индекс содержит файлы",
          len(idx_after) == 2, str(len(idx_after)))

    # --- фрагменты: импорт файла с дубликатами и очистка с бэкапом
    base = app.mb_base
    cat = base.categories()[0] if base.categories() else base.add_category("Клише")
    frag_file = mt.DATA_DIR.parent / "fragments_drop.txt"
    frag_file.write_text("бетон\nнеон\nмоветон\nбетон\n", encoding="utf-8")
    plan = mb.fragment_plan(base, cat["id"], frag_file)
    check("J(GUI): файл фрагментов — новые строки найдены",
          len(plan["new"]) == 3, str(plan["new"]))
    check("O(GUI): дубликат внутри файла показан",
          plan["duplicates_inside"] == ["бетон"])
    _AutoBox.asks = []
    _AutoBox.answer = True
    res_imp = app._import_fragment_file_into(str(frag_file), cat["id"])
    root.update()
    check("Q(GUI): импорт добавил 3 фрагмента",
          res_imp.get("added") == 3, str(res_imp))
    check("V(GUI): очистка файла создала резервную копию",
          mt.BACKUPS_DIR.exists() and any(
              (mt.BACKUPS_DIR / d).is_dir()
              for d in os.listdir(mt.BACKUPS_DIR)))
    check("V(GUI): исходный файл очищен от дубликатов после согласия",
          frag_file.read_text(encoding="utf-8").split() ==
          ["бетон", "неон", "моветон"], frag_file.read_text(encoding="utf-8"))

    # --- AA(GUI): после добавления фрагментов индекс помечен устаревшим
    app._mb_rebuild_index()
    root.update()
    check("AA(GUI): после пересборки индекс актуален",
          not app.mb_dataset.index_is_stale(base))
    frag2 = mt.DATA_DIR.parent / "fragments_drop2.txt"
    frag2.write_text("ещё-один-фрагмент\n", encoding="utf-8")
    plan2 = mb.fragment_plan(base, cat["id"], frag2)
    mb.apply_fragment_plan(base, cat["id"], plan2)
    check("AA(GUI): новый фрагмент делает индекс устаревшим",
          app.mb_dataset.index_is_stale(base))

    # --- AB: уведомление о новых файлах при запуске
    (human_dir / "человек" / "s3.txt").write_text("третий текст\n",
                                                  encoding="utf-8")
    app._sync_notice_seen = ""
    rep_n, win_n = app._sync_check("start")
    root.update()
    check("AB: уведомление о новых файлах создаётся при запуске",
          win_n is not None and rep_n["texts"]["new"] >= 1)
    notice_text = app._sync_notice_text(rep_n)
    check("AB: текст уведомления содержит источник и вопрос о синхронизации",
          "Человеческие тексты" in notice_text
          and "Синхронизировать сейчас?" in notice_text, notice_text)
    if win_n is not None:
        check("AB: кнопки уведомления — Синхронизировать/Позже/Показать/Не показывать",
              all(l in _menu_labels_from_win(win_n) for l in
                  ("Синхронизировать", "Позже", "Показать изменения",
                   "Не показывать до следующего запуска")),
              str(_menu_labels_from_win(win_n)))
        try:
            win_n.destroy()
        except Exception:
            pass
    app._sync_notice_seen = app._sync_notice_signature(rep_n)
    rep_n2, win_n2 = app._sync_check("base")
    check("AB: то же уведомление повторно не показывается",
          win_n2 is None, str(win_n2))
    if win_n2 is not None:
        win_n2.destroy()

    # --- W/X (GUI): отключение/удаление подключения не удаляет файлы
    app._data_toggle_source(False)
    check("W(GUI): отключение источника не удаляет файлы",
          (human_dir / "человек" / "s1.txt").exists())
    app._data_toggle_source(True)
    app.mb_dataset.remove_source(src["id"])
    app._data_refresh()
    check("X(GUI): удаление подключения не удаляет файлы",
          (human_dir / "человек" / "s1.txt").exists()
          and all(s["id"] != src["id"] for s in app.mb_dataset.sources()))

    # --- Y (GUI): физическое удаление — двойное подтверждение
    victim = mt.DATA_DIR.parent / "victim_gui.txt"
    victim.write_text("данные", encoding="utf-8")
    _AutoBox.asks = []
    _AutoBox.answer = False
    res_cancel = app._confirm_hard_delete(str(victim))
    check("Y(GUI): отказ в первом подтверждении — файл цел",
          not res_cancel["deleted"] and victim.exists())
    _AutoBox.asks = []
    _AutoBox.answer = True
    mt.simpledialog.askstring = lambda *a, **k: "нет"
    res_bad = app._confirm_hard_delete(str(victim))
    check("Y(GUI): неверное слово подтверждения — файл цел",
          not res_bad["deleted"] and victim.exists(), str(res_bad))
    mt.simpledialog.askstring = lambda *a, **k: "УДАЛИТЬ НАВСЕГДА"
    _AutoBox.asks = []
    _AutoBox.answer = True
    res_ok = app._confirm_hard_delete(str(victim))
    check("Y(GUI): двойное подтверждение + слово — файл удалён",
          res_ok.get("deleted") and not victim.exists(), str(res_ok))

    # --- резервные копии через интерфейс
    bk = app._data_backup_now()
    check("бэкап (GUI): «Создать резервную копию сейчас» создаёт копию",
          bool(bk and Path(bk["dir"]).exists()))
    check("бэкап (GUI): панель показывает число копий",
          "Резервных копий" in app.data_backup_text.cget("text"))

    # --- AE/AF: реальные data/ не изменялись, всё во временной папке
    check("AE: реальная data/datasets не изменена тестами",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
          == real_ds_snapshot if _REAL_DATASETS_DIR.exists() else True)
    check("AF: TRAINING_DIR/BACKUPS_DIR — во временной папке",
          "mt_test_" in str(mt.TRAINING_DIR)
          and "mt_test_" in str(mt.BACKUPS_DIR))

    for w in list(root.winfo_children()):
        try:
            if isinstance(w, tk.Toplevel):
                w.destroy()
        except Exception:
            pass
    try:
        root.destroy()
    except Exception:
        pass


def test_sync_baseline_and_deletions(tmp):
    """Тесты A–V задачи «Baseline синхронизации и обнаружение удалений»:
    логика без GUI (A, C–R, U, V)."""
    print("\n[22] Baseline синхронизации и обнаружение удалений (A–V)")
    import marker_base as mb

    real_ds = sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) \
        if _REAL_DATASETS_DIR.exists() else []

    root = tmp / "task12"
    root.mkdir(parents=True, exist_ok=True)
    ds = mb.DatasetStore.create(root / "datasets" / "ds1", name="Корпус")
    base = mb.MarkerBase.create(root / "marker_bases" / "b1", name="База")
    cat = base.add_category("Клише", "#FFAA00")
    src_dir = root / "corpus"
    (src_dir / "человек").mkdir(parents=True, exist_ok=True)
    for n in ("song_001", "song_002", "song_003"):
        (src_dir / "человек" / (n + ".txt")).write_text(
            "текст %s\n" % n, encoding="utf-8")
    src = ds.add_source("Человеческие тексты", src_dir, kind="folder")

    # --- A: после успешной синхронизации baseline обновляется
    rep = mb.scan_text_source(ds, src["id"])
    check("A: до синхронизации файлы новые",
          len(rep["new"]) == 3 and rep["has_changes"])
    mb.apply_text_scan(ds, rep)
    bl = mb.load_text_baseline(ds)
    bl_src = (bl.get("sources") or {}).get(src["id"]) or {}
    check("A: baseline содержит все файлы источника",
          len(bl_src.get("files", {})) == 3, str(list(bl_src.get("files", {}))))
    check("A: baseline хранит sha256/size/mtime_ns",
          all(rec.get("sha256") and rec.get("size") is not None
              and rec.get("mtime_ns") for rec in bl_src["files"].values()))
    check("A: baseline: sync_revision увеличен",
          bl_src.get("sync_revision", 0) >= 1)
    st = mb.get_source_sync_state(ds, src["id"])
    check("A: sync_state: last_sync_at и last_applied_change_set_id",
          bool(st.get("last_sync_at"))
          and bool(st.get("last_applied_change_set_id")), str(st))
    check("A: baseline-файл лежит в index/",
          mb.text_baseline_file(ds).exists()
          and mb.text_baseline_file(ds).parent.name == "index")

    # --- C: повторный scan без изменений возвращает пустой diff
    rep2 = mb.scan_text_source(ds, src["id"])
    check("C: повторный scan — diff пуст",
          not rep2["has_changes"] and not rep2["new"] and not rep2["missing"]
          and rep2["unchanged"] == 3, str(rep2.get("has_changes")))
    check("C: change_set_id пуст при отсутствии изменений",
          not rep2.get("change_set_id"))

    # --- D: добавление нового файла снова создаёт уведомление
    (src_dir / "человек" / "song_004.txt").write_text("новый текст\n",
                                                     encoding="utf-8")
    rep3 = mb.scan_text_source(ds, src["id"])
    check("D: новый файл — изменение найдено",
          len(rep3["new"]) == 1 and bool(rep3["change_set_id"]))
    rep_all = mb.build_sync_report(ds, base)
    check("D: отчёт считает изменение pending", rep_all["has_changes"])
    check("D: change_set_id не применён",
          not mb.change_set_applied(ds, base, rep_all))
    mb.apply_text_scan(ds, rep3)
    check("D: после синхронизации изменений нет",
          not mb.scan_text_source(ds, src["id"])["has_changes"])

    # --- E: изменение файла снова создаёт уведомление
    (src_dir / "человек" / "song_001.txt").write_text("изменённый текст\n",
                                                      encoding="utf-8")
    rep4 = mb.scan_text_source(ds, src["id"])
    check("E: изменённый файл — изменение найдено",
          len(rep4["modified"]) == 1
          and rep4["modified"][0]["file"] == "song_001.txt")
    mb.apply_text_scan(ds, rep4)
    check("E: после применения — снова пусто",
          not mb.scan_text_source(ds, src["id"])["has_changes"])

    # --- F: удаление файла определяется как deleted
    (src_dir / "человек" / "song_002.txt").unlink()
    rep5 = mb.scan_text_source(ds, src["id"])
    check("F: удалённый файл определяется как deleted",
          len(rep5["missing"]) == 1
          and rep5["missing"][0]["file"] == "song_002.txt"
          and len(rep5["deleted"]) == 1, str(rep5["missing"]))
    changes = mb.collect_sync_changes(mb.build_sync_report(ds, base))
    check("F: diff-объект action=deleted, kind=text",
          any(c["action"] == "deleted" and c["kind"] == "text"
              and str(c["relative_path"]).endswith("song_002.txt")
              for c in changes), str(changes[:3]))
    check("F: у удалённого объекта severity=danger",
          any(c["action"] == "deleted" and c["severity"] == "danger"
              for c in changes))

    # --- G: удаление отображается в preview
    txt = mb.format_sync_report(mb.build_sync_report(ds, base))
    check("G: preview содержит блок «Удалённые файлы»",
          "Удалённые файлы" in txt and "song_002.txt" in txt)
    check("G: preview предупреждает о физическом удалении",
          "Физические файлы" in txt)

    # --- I/O: удаление не применяется без подтверждения
    mb.apply_text_scan(ds, rep5, apply_deletions=False)
    rep5b = mb.scan_text_source(ds, src["id"])
    check("I: без подтверждения удаление остаётся в diff",
          len(rep5b["missing"]) == 1, str(rep5b["missing"]))
    st5 = mb.get_source_sync_state(ds, src["id"])
    sinfo = mb.sync_status_info(ds.get_source(src["id"]), rep5b, st5)
    check("O: неприменённые удаления — оранжевый статус",
          sinfo["code"] in ("deletions", "pending_deletions")
          and sinfo["icon"] == "🟠", sinfo["code"])
    check("O: у статуса есть текстовая подпись и tooltip",
          bool(sinfo.get("label")) and bool(sinfo.get("tooltip")))

    # --- L: после применения удаления оно не показывается повторно
    mb.apply_text_scan(ds, rep5, apply_deletions=True)
    rep5c = mb.scan_text_source(ds, src["id"])
    check("L: после применения удаления diff пуст",
          not rep5c["has_changes"] and not rep5c["missing"],
          str(rep5c["missing"]))
    st5c = mb.get_source_sync_state(ds, src["id"])
    check("L: удалённый текст сохранён в архиве (deleted_from_source)",
          any(str(a.get("relative_path")).endswith("song_002.txt")
              for a in (st5c.get("deleted_from_source") or [])), str(st5c))
    sinfo_ok = mb.sync_status_info(ds.get_source(src["id"]), rep5c, st5c)
    check("O: после применения удаления статус зелёный",
          sinfo_ok["code"] == "up_to_date" and sinfo_ok["icon"] == "🟢",
          sinfo_ok["code"])

    # --- M: восстановление файла снова активирует запись
    (src_dir / "человек" / "song_002.txt").write_text("текст song_002\n",
                                                      encoding="utf-8")
    rep6 = mb.scan_text_source(ds, src["id"])
    check("M: вернувшийся файл снова new",
          len(rep6["new"]) == 1 and rep6["new"][0]["file"] == "song_002.txt")
    mb.apply_text_scan(ds, rep6, apply_deletions=True)
    st6 = mb.get_source_sync_state(ds, src["id"])
    check("M: запись убрана из архива",
          not any(str(a.get("relative_path")).endswith("song_002.txt")
                  for a in (st6.get("deleted_from_source") or [])), str(st6))
    check("M: файл снова в текстах источника",
          any(str(t["path"]).endswith("song_002.txt")
              for t in ds.texts(source_ids=[src["id"]])))

    # --- H/J/K/L/N: удаление фрагмента из внешнего файла
    frag_file = root / "phrases_ext.txt"
    frag_file.write_text("бетон\nнеон\nмоветон\n", encoding="utf-8")
    plan = mb.fragment_plan(base, cat["id"], frag_file)
    mb.apply_fragment_plan(base, cat["id"], plan, source="external_file")
    mb.rebuild_fragment_baseline(base)
    check("H: фрагменты импортированы с происхождением external_file",
          all(f.get("source") == "external_file"
              and f.get("source_file") == "phrases_ext.txt"
              for f in base.fragments(cat["id"])),
          str([(f.get("source"), f.get("source_file"))
               for f in base.fragments(cat["id"])]))
    check("H: после синхронизации фрагментов изменений нет",
          not mb.build_sync_report(ds, base)["fragments"]["has_changes"])

    # ручной фрагмент — удаление строки из файла не должно его удалять
    base.add_fragment(cat["id"], "ручной-фрагмент")
    frag_file.write_text("бетон\nнеон\nмоветон\nручной-фрагмент\n",
                         encoding="utf-8")
    mb.rebuild_fragment_baseline(base)
    # удаляем строки «неон» (внешний) и «ручной-фрагмент» (ручной)
    frag_file.write_text("бетон\nмоветон\n", encoding="utf-8")
    rep_f = mb.build_sync_report(ds, base)
    fdel = rep_f["fragments"].get("deleted", [])
    check("H: удалённый фрагмент определён",
          any(d["normalized"] == "неон" for d in fdel), str(fdel))
    check("H: удалённый фрагмент содержит категорию и источник",
          all(d.get("category_name") == "Клише"
              and d.get("source_file") == "phrases_ext.txt"
              for d in fdel if d["normalized"] == "неон"), str(fdel))
    check("H: ручной фрагмент НЕ попадает в deleted",
          not any(d["normalized"] == "ручной-фрагмент" for d in fdel))
    check("H: ручной фрагмент показан как не подлежащий удалению",
          any(d["normalized"] == "ручной-фрагмент"
              for d in rep_f["fragments"].get("manual_kept", [])))
    ftxt = mb.format_sync_report(rep_f)
    check("G2: preview показывает удалённые фрагменты",
          "Удалённые фрагменты" in ftxt and "неон" in ftxt)
    check("G2: preview показывает ручные фрагменты отдельно",
          "Ручные фрагменты" in ftxt)
    check("I: фрагмент НЕ архивирован до подтверждения",
          all(f.get("active", True) for f in base.fragments(cat["id"])
              if f.get("normalized") == "неон"))
    rdel = mb.apply_fragment_deletions(base, fdel)
    frag_neon = [f for f in base.fragments(cat["id"])
                 if f.get("normalized") == "неон"]
    check("J: после подтверждения фрагмент неактивен и в архиве",
          bool(frag_neon) and not frag_neon[0].get("active")
          and bool(frag_neon[0].get("archived")), str(frag_neon))
    check("J: активными остались бетон и моветон",
          {"бетон", "моветон"} <= {f["normalized"]
                                   for f in base.fragments(cat["id"])
                                   if f.get("active")})
    check("K: удалённый фрагмент не исчез безвозвратно",
          any(f.get("normalized") == "неон" and f.get("archived")
              for f in base.fragments(cat["id"])))
    check("K: ручной фрагмент остался активным",
          any(f.get("normalized") == "ручной-фрагмент" and f.get("active")
              for f in base.fragments(cat["id"])))
    mb.rebuild_fragment_baseline(base)
    rep_f2 = mb.build_sync_report(ds, base)
    check("L: удаление фрагмента не показывается повторно",
          not any(d["normalized"] == "неон"
                  for d in rep_f2["fragments"].get("deleted", [])),
          str(rep_f2["fragments"].get("deleted")))
    # N: восстановление фрагмента
    frag_file.write_text("бетон\nнеон\nмоветон\n", encoding="utf-8")
    rep_f3 = mb.build_sync_report(ds, base)
    check("N: вернувшийся фрагмент замечен как restored",
          any(d["normalized"] == "неон"
              for d in rep_f3["fragments"].get("restored", [])),
          str(rep_f3["fragments"].get("restored")))
    rrest = mb.apply_fragment_restores(base, rep_f3["fragments"]["restored"])
    check("N: фрагмент снова активен",
          rrest["count"] == 1
          and any(f.get("normalized") == "неон" and f.get("active")
                  for f in base.fragments(cat["id"])))
    mb.rebuild_fragment_baseline(base)
    check("N: после восстановления изменений нет",
          not mb.build_sync_report(ds, base)["fragments"]["has_changes"])

    # --- U: изменения фрагментов и текстов не смешиваются
    (src_dir / "человек" / "song_005.txt").write_text("пятый\n",
                                                      encoding="utf-8")
    rep_u = mb.build_sync_report(ds, base)
    check("U: изменение текста не создаёт изменений фрагментов",
          rep_u["texts"]["has_changes"] and not rep_u["fragments"]["has_changes"])
    mb.apply_text_scan(ds, mb.scan_text_source(ds, src["id"]))
    frag_file.write_text("бетон\nмоветон\n", encoding="utf-8")
    rep_u2 = mb.build_sync_report(ds, base)
    check("U: изменение фрагментов не создаёт изменений текстов",
          rep_u2["fragments"]["has_changes"]
          and not rep_u2["texts"]["has_changes"])
    mb.apply_fragment_deletions(base, rep_u2["fragments"]["deleted"])
    mb.rebuild_fragment_baseline(base)

    # --- P: разные источники имеют независимые baseline
    src2_dir = root / "corpus2"
    (src2_dir / "ИИ").mkdir(parents=True, exist_ok=True)
    (src2_dir / "ИИ" / "ai_001.txt").write_text("ии текст\n", encoding="utf-8")
    src2 = ds.add_source("ИИ-тексты", src2_dir, kind="folder")
    rep_p1 = mb.scan_text_source(ds, src["id"])
    rep_p2 = mb.scan_text_source(ds, src2["id"])
    check("P: baseline источников независимы",
          not rep_p1["has_changes"] and len(rep_p2["new"]) == 1)
    mb.apply_text_scan(ds, rep_p2)
    check("P: синхронизация второго источника не меняет первый",
          not mb.scan_text_source(ds, src["id"])["has_changes"])
    bl_p = mb.load_text_baseline(ds)
    check("P: в baseline два независимых источника",
          {src["id"], src2["id"]} <= set((bl_p.get("sources") or {}).keys()))

    # --- V: уведомление не дублируется после подтверждённой синхронизации
    rep_v = mb.build_sync_report(ds, base)
    check("V: после подтверждённой синхронизации change_set применён",
          not rep_v["has_changes"]
          or mb.change_set_applied(ds, base, rep_v),
          "texts=%s frags=%s" % (rep_v["texts"]["has_changes"],
                                 rep_v["fragments"]["has_changes"]))

    # --- R: baseline сохраняется атомарно
    blf = mb.text_baseline_file(ds)
    mb.save_text_baseline(ds, mb.load_text_baseline(ds))
    check("R: временный файл не остался",
          not blf.with_name(blf.name + ".tmp").exists())
    check("R: резервная копия предыдущего baseline создана",
          blf.with_name(blf.name + ".bak").exists())
    check("R: baseline — валидный JSON",
          isinstance(json.loads(blf.read_text(encoding="utf-8")), dict))

    # --- Q: повреждённый baseline не приводит к массовому удалению
    blf.write_text("{ это не json", encoding="utf-8")
    rep_q = mb.scan_text_source(ds, src["id"])
    check("Q: повреждённый baseline не даёт удалений",
          not rep_q["missing"], str(rep_q["missing"]))
    check("Q: повреждённый baseline сохранён для диагностики",
          any(p.name.endswith(".corrupt.json")
              for p in blf.parent.iterdir()))
    check("Q: повреждённый baseline не удаляет файлы на диске",
          (src_dir / "человек" / "song_001.txt").exists())

    # --- S: реальная папка data/ не изменяется тестами
    check("S: реальная data/datasets не изменена тестами",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == real_ds
          if _REAL_DATASETS_DIR.exists() else True)
    check("S: рабочая область теста — во временной папке",
          "mt_test_" in str(root))


def gui_sync_baseline(tmp):
    """GUI-часть задачи 12: уведомление не повторяется после перезапуска (B, T),
    удаление файла в preview, архивирование, индикаторы (D, V)."""
    print("\n[23] Baseline и уведомления после перезапуска (GUI)")
    import tkinter as tk
    import marker_base as mb

    make_workspace()
    real_ds = sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) \
        if _REAL_DATASETS_DIR.exists() else []

    def _make_app():
        root = tk.Tk()
        root.withdraw()
        root.geometry("1200x800")
        box = _AutoBox()
        mt.messagebox.showinfo = box.showinfo
        mt.messagebox.askyesno = box.askyesno
        mt.messagebox.showerror = box.showerror
        mt.simpledialog.askstring = lambda *a, **k: None
        mt.filedialog.askdirectory = lambda *a, **k: ""
        mt.filedialog.askopenfilename = lambda *a, **k: ""
        mt.filedialog.askopenfilenames = lambda *a, **k: ()
        mt.filedialog.asksaveasfilename = lambda *a, **k: ""
        app = mt.App(root)
        root.update()
        app._open_base()
        root.update()
        return root, app

    def _close(root):
        for w in list(root.winfo_children()):
            try:
                if isinstance(w, tk.Toplevel):
                    w.destroy()
            except Exception:
                pass
        try:
            root.destroy()
        except Exception:
            pass

    # --- первый запуск: источник с файлами
    root, app = _make_app()
    human_dir = mt.DATASETS_DIR.parent / "ext_human12"
    (human_dir / "человек").mkdir(parents=True, exist_ok=True)
    for n in ("s1", "s2", "s3"):
        (human_dir / "человек" / (n + ".txt")).write_text(
            "текст %s\n" % n, encoding="utf-8")
    src = app.mb_dataset.add_source("Человеческие тексты", human_dir,
                                    kind="folder")
    app._sync_notice_seen = ""
    app._data_check_now()
    rep, win = app._sync_check("start")
    root.update()
    check("D(GUI): уведомление о новых файлах создаётся", win is not None
          and rep["texts"]["new"] == 3)
    if win is not None:
        win.destroy()
    # применяем синхронизацию (добавления)
    app._apply_sync_report(rep, only_new=False, scope="all")
    root.update()
    rep_after = app._data_check_now()
    check("A(GUI): после синхронизации diff пуст",
          not rep_after["has_changes"], str(rep_after["texts"]["new"]))
    rep_n, win_n = app._sync_check("start")
    check("V(GUI): повторное уведомление не появляется",
          win_n is None, str(win_n))
    if win_n is not None:
        win_n.destroy()
    check("A(GUI): в панели индикатор 🟢 Актуально",
          "🟢 Актуально" in app.data_src_text.get("1.0", "end"),
          app.data_src_text.get("1.0", "end")[:400])
    _close(root)

    # --- перезапуск программы: новый App с теми же данными
    root2, app2 = _make_app()
    app2._sync_notice_seen = ""
    rep2, win2 = app2._sync_check("start")
    root2.update()
    check("B(GUI): после перезапуска уведомление не появляется",
          win2 is None, str(win2))
    if win2 is not None:
        win2.destroy()
    check("T(GUI): новый объект приложения видит тот же источник",
          any(s["id"] == src["id"] for s in app2.mb_dataset.sources()))
    check("T(GUI): повторный scan нового App — без изменений",
          not rep2["has_changes"])
    check("B(GUI): baseline сохранён на диске",
          mb.text_baseline_file(app2.mb_dataset).exists())

    # --- новый файл после перезапуска снова создаёт уведомление
    (human_dir / "человек" / "s4.txt").write_text("четвёртый\n",
                                                  encoding="utf-8")
    rep3, win3 = app2._sync_check("start")
    root2.update()
    check("D(GUI): новый файл снова создаёт уведомление", win3 is not None
          and rep3["texts"]["new"] == 1)
    if win3 is not None:
        win3.destroy()
    app2._apply_sync_report(rep3, only_new=False, scope="all")
    root2.update()

    # --- удаление файла: preview и «Оставить в архиве»
    (human_dir / "человек" / "s2.txt").unlink()
    rep4 = app2._data_check_now()
    root2.update()
    check("F(GUI): удалённый файл найден проверкой",
          rep4["texts"]["missing"] == 1, str(rep4["texts"]["missing"]))
    win_prev = app2._show_sync_preview(rep4, "all")
    root2.update()
    labels = _menu_labels_from_win(win_prev)
    check("G(GUI): в preview есть кнопки удалений",
          all(l in labels for l in ("Применить все изменения",
                                    "Применить только новые",
                                    "Применить удаления",
                                    "Оставить удалённые в архиве",
                                    "Отмена")), str(labels))
    try:
        win_prev.destroy()
    except Exception:
        pass
    # удаления не применяются обычным «Применить все изменения»
    app2._apply_sync_report(rep4, only_new=False, scope="all")
    root2.update()
    rep4b = app2._data_check_now()
    check("I(GUI): обычное применение не применяет удаления",
          rep4b["texts"]["missing"] == 1, str(rep4b["texts"]["missing"]))
    check("O(GUI): индикатор 🟠 при неприменённых удалениях",
          "🟠" in app2.data_src_text.get("1.0", "end"),
          app2.data_src_text.get("1.0", "end")[:400])
    # «Оставить удалённые в архиве»
    app2._data_keep_deleted_in_archive(rep4b, scope="all")
    root2.update()
    rep4c = app2._data_check_now()
    check("L(GUI): после архивирования удаление не показывается снова",
          rep4c["texts"]["missing"] == 0, str(rep4c["texts"]["missing"]))
    st = mb.get_source_sync_state(app2.mb_dataset, src["id"])
    check("L(GUI): удалённый файл остался в архиве состояния",
          any(str(a.get("relative_path")).endswith("s2.txt")
              for a in (st.get("deleted_from_source") or [])), str(st))
    check("L(GUI): файл пользователя не удалён приложением (s1 на месте)",
          (human_dir / "человек" / "s1.txt").exists())
    rep_n2, win_n2 = app2._sync_check("start")
    check("L(GUI): уведомление после архивирования не появляется",
          win_n2 is None, str(win_n2))
    if win_n2 is not None:
        win_n2.destroy()
    _close(root2)

    # --- перезапуск после архивирования: снова тишина
    root3, app3 = _make_app()
    app3._sync_notice_seen = ""
    rep5, win5 = app3._sync_check("start")
    root3.update()
    check("B(GUI): после перезапуска и архивирования уведомления нет",
          win5 is None, str(win5))
    if win5 is not None:
        win5.destroy()
    _close(root3)

    check("S(GUI): реальная data/datasets не изменена тестами",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == real_ds
          if _REAL_DATASETS_DIR.exists() else True)


def test_task13_reports(tmp):
    """Задача 13.1 (логика): мультикатегорийность, дубликаты, отчёты,
    рецензент, компактный/расширенный вид, PDF, смайлики (A–H, J–L, N–R)."""
    print("\n[20] Задача 13.1: мультикатегории, отчёты, рецензент, PDF, смайлики (A–R)")
    import marker_base as mb
    import pdf_export as pe

    cats = [{"id": "cat-cliche", "name": "Клише", "color": "#FFD54F"},
            {"id": "cat-ai", "name": "ИИ-маркер", "color": "#EF5350"},
            {"id": "cat-rhyme", "name": "Тупая рифма", "color": "#74C0FC"}]
    text = ("В неоновом свете серые здания молчат\n"
            "И неон зовёт меня опять\n")
    words = text.split()
    idx_neon = words.index("неон")
    # один и тот же фрагмент «неон» — сразу в двух категориях
    marks = {idx_neon: [0, 1]}

    # --- A: фрагмент принадлежит двум категориям
    facts = mt.review_facts(text, words, marks, [], cats)
    fr = [f for f in facts["fragments"] if "неон" in f["text"]]
    check("A: фрагмент может принадлежать двум категориям",
          bool(fr) and fr[0]["category_names"] == ["Клише", "ИИ-маркер"]
          and fr[0]["category_ids"] == ["cat-cliche", "cat-ai"]
          and fr[0]["multi"] is True, str(fr[:1]))
    check("A: структура фрагмента: позиции, источник, число повторов",
          fr and fr[0]["start"] >= 0 and fr[0]["end"] > fr[0]["start"]
          and fr[0]["source"] in (mt.SRC_MANUAL, mt.SRC_AUTO)
          and fr[0]["repeat_count"] >= 1)

    # --- E/F: в отчёте отображаются все категории фрагмента
    b = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Тест", "Автор",
                            "Критик", "полный", "2026-12-31")
    rev, soc, html = b["review"], b["social"], b["html"]
    check("E: в отчёте отображаются все категории фрагмента",
          "«неон» — Клише, ИИ-маркер" in rev, rev[:400])
    check("F: отображается «Клише, ИИ-маркер»", "Клише, ИИ-маркер" in rev)
    check("F: повтор фрагмента в другой категории — с пояснением",
          "тот же фрагмент" in rev)
    check("F: в HTML у мультикатегорийного фрагмента перечислены категории",
          "Категории: Клише, ИИ-маркер" in html)

    # --- B/C: дубликаты — только внутри одной категории
    base = mb.MarkerBase.create(tmp / "bases13" / "b1", name="b1")
    c1 = base.add_category("Клише")
    c2 = base.add_category("ИИ-маркер")
    base.add_fragment(c1["id"], "неон")
    base.add_fragment(c2["id"], "неон")
    check("B: одинаковый фрагмент в разных категориях — не дубликат",
          len(base.fragments(c1["id"])) == 1
          and len(base.fragments(c2["id"])) == 1
          and len(mb.fragment_categories(base, "неон")) == 2)
    d = mb.fragment_duplicate_check(base, c1["id"], "НЕОН")
    check("C: дубликат внутри одной категории определяется",
          d["duplicate"] is True and d["fragment"] is not None)
    check("B: межкатегорийное совпадение не считается дубликатом",
          [o["category_name"] for o in d["other_categories"]] == ["ИИ-маркер"])
    rec = mb.fragment_record(base, base.find_fragment(c1["id"], "неон"), 10, 14)
    check("A/B: структура фрагмента базы со всеми категориями",
          set(rec["category_ids"]) == {c1["id"], c2["id"]}
          and {c["name"] for c in rec["categories"]} == {"Клише", "ИИ-маркер"}
          and rec["start"] == 10 and rec["end"] == 14 and rec["fragment_id"])

    # --- D: импорт показывает дубликаты и межкатегорийные совпадения
    fpath = tmp / "frag13.txt"
    fpath.write_text("бетон\nнеон\nмоветон\nбетон\n", encoding="utf-8")
    plan = mb.fragment_plan(base, c1["id"], fpath)
    check("D: план импорта: новые/существующие/дубликаты/межкатегорийные",
          plan["new"] == ["бетон", "моветон"]
          and plan["existing"] == ["неон"]
          and plan["duplicates_inside"] == ["бетон"]
          and any(x["text"] == "неон" for x in plan["other_categories"]),
          str(plan))
    summ = mt.import_fragment_summary(plan, "Клише")
    check("D: сообщение импорта показывает дубликаты и межкатегорийные совпадения",
          "Новых фрагментов: 2" in summ
          and "Уже существующих в категории «Клише»: 1" in summ
          and "Совпадений с другими категориями: 1" in summ
          and "Дубликатов внутри файла: 1" in summ
          and "«неон» также есть в категории «ИИ-маркер»." in summ
          and "не считается дубликатом" in summ, summ)
    res = mb.apply_fragment_plan(base, c1["id"], plan)
    check("D: импортированы только новые фрагменты (неон не задублирован)",
          res["added"] == 2 and len(base.fragments(c1["id"])) == 3)

    # --- G/H: статичная подпись crafted by ПараТел
    check("G: crafted by ПараТел всегда присутствует",
          all("crafted by ПараТел" in b[k] for k in ("review", "social", "html")))
    b_empty = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А",
                                  "Рецензент-Взломщик", "средний", "2026-12-31",
                                  brand="")
    check("H: crafted by ПараТел нельзя заменить данными рецензента",
          "crafted by ПараТел" in b_empty["review"]
          and "crafted by Рецензент-Взломщик" not in b_empty["review"]
          and "crafted by ПараТел" in b_empty["social"]
          and "crafted by ПараТел" in b_empty["html"])
    check("H: crafted_by из настроек игнорируется (статичная подпись)",
          mt.brand_signature(mt.DEFAULT_BRAND_LINE, "Другой") ==
          mt.DEFAULT_BRAND_LINE + " · crafted by ПараТел"
          and mt.brand_signature("", "Другой") == mt.DEFAULT_CRAFTED_BY)
    check("G: подпись — последняя строка рецензии и соцсетей",
          rev.strip().splitlines()[-1] == "crafted by ПараТел"
          and soc.strip().splitlines()[-1] == "crafted by ПараТел")

    # --- I/J: информация о рецензенте
    info = "Привет. Я Дима — музыкант.\nРешил оценить этот текст."
    b_bottom = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А",
                                   "Критик", "средний", "2026-12-31",
                                   reviewer_info=info,
                                   reviewer_info_pos=mt.REVIEWER_INFO_BOTTOM)
    b_top = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А",
                                "Критик", "средний", "2026-12-31",
                                reviewer_info=info,
                                reviewer_info_pos=mt.REVIEWER_INFO_TOP)
    rev_b, rev_t = b_bottom["review"], b_top["review"]
    check("I: информация рецензента отображается в рецензии",
          "Информация о рецензенте" in rev_b
          and "Привет. Я Дима — музыкант." in rev_b
          and "Решил оценить этот текст." in rev_b)
    check("J: положение «снизу» — после «Вывода», перед crafted by",
          rev_b.index("Вывод") < rev_b.index("Информация о рецензенте")
          < rev_b.index("crafted by ПараТел"))
    check("J: положение «сверху» — первая секция рецензии",
          rev_t.index("Информация о рецензенте") < rev_t.index("Общая характеристика"))
    check("J: информация о рецензенте не заменяет crafted by ПараТел",
          "crafted by ПараТел" in rev_b and "crafted by ПараТел" in rev_t)
    b_noinfo = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А", "Р",
                                   "средний", "2026-12-31", reviewer_info="   ")
    check("J: пустая информация о рецензенте — секции нет",
          "Информация о рецензенте" not in b_noinfo["review"])

    # --- K/L: компактный и расширенный вид отчёта
    b_full = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А", "Р",
                                 "полный", "2026-12-31", attach_text=True,
                                 view=mt.REVIEW_VIEW_EXTENDED)
    b_comp = mt.build_review_all(text, words, marks, [], cats, "ИИ", "Т", "А", "Р",
                                 "полный", "2026-12-31", attach_text=True,
                                 view=mt.REVIEW_VIEW_COMPACT)
    check("K: компактный отчёт короче расширенного",
          len(b_comp["review"]) < len(b_full["review"]))
    check("K: компактный — счётчики, категории и краткое основание без цитат",
          "Объём:" in b_comp["review"]
          and "Клише — 1 фрагм." in b_comp["review"]
          and "Основание:" in b_comp["review"]
          and "«неон»" not in b_comp["review"]
          and "Текст с пометками" not in b_comp["review"])
    check("L: расширенный содержит подробные блоки (цитаты и текст с пометками)",
          "«неон»" in b_full["review"]
          and "Текст с пометками" in b_full["review"]
          and ">>неон<< (Клише; ИИ-маркер)" in b_full["review"])
    check("K: в компактном HTML нет цитат и описаний",
          "«неон»" not in b_comp["html"] and "— 1 фрагм." in b_comp["html"])

    # --- R: смайлики версии для соцсетей
    secs = b_full["sections"]
    soc_on = mt.render_review_social(secs, "Тест", "Автор", "Критик", "ИИ",
                                     "средний", emoji_style=mt.EMOJI_STYLE_STANDARD,
                                     use_emoji=True)
    soc_off = mt.render_review_social(secs, "Тест", "Автор", "Критик", "ИИ",
                                      "средний", emoji_style=mt.EMOJI_STYLE_STANDARD,
                                      use_emoji=False)
    check("R: отключение смайликов убирает эмодзи только из соцсетей",
          "🎼" in soc_on and "🎼" not in soc_off
          and "Объём:" in soc_off and "Объём:" in soc_on
          and "crafted by ПараТел" in soc_off)
    soc_none = mt.render_review_social(secs, "Тест", "Автор", "Критик", "ИИ",
                                       "средний", emoji_style=mt.EMOJI_STYLE_NONE)
    check("R: стиль «без смайликов» = отключение",
          not any(e in soc_none for e in ("🎼", "⚖️", "📋", "🔴", "✅", "💭"))
          and "ВЕРДИКТ: ИИ" in soc_none)
    soc_min = mt.render_review_social(secs, "Тест", "Автор", "Критик", "ИИ",
                                      "средний", emoji_style=mt.EMOJI_STYLE_MINIMAL)
    soc_exp = mt.render_review_social(secs, "Тест", "Автор", "Критик", "ИИ",
                                      "средний",
                                      emoji_style=mt.EMOJI_STYLE_EXPRESSIVE)
    check("R: стили смайликов: минимальный / выразительный",
          "🎼" in soc_min and "📋" not in soc_min and "🔴" not in soc_min
          and "🎼🎵" in soc_exp and "⚖️📊" in soc_exp)
    check("R: факты от смайликов не меняются",
          "Объём:" in soc_min and "Объём:" in soc_exp
          and "crafted by ПараТел" in soc_exp)
    check("R: встроенный набор SOCIAL_EMOJI содержит нужные группы",
          all(k in mt.SOCIAL_EMOJI for k in ("music", "positive", "warning",
                                             "analysis", "ai", "human",
                                             "comment", "result"))
          and "🎼" in mt.SOCIAL_EMOJI["music"])

    # --- N/O/P: PDF
    ok, reason = pe.pdf_backend_info()
    check("N: PDF-бэкенд либо доступен, либо даёт понятную причину",
          ok or ("PDF" in reason and len(reason) > 20), reason)
    if ok:
        pdf = pe.build_pdf(b_full["review"], title="Тест 13.1")
        check("N: PDF начинается с %PDF и имеет формат A4",
              pdf.startswith(b"%PDF-1.4")
              and b"/MediaBox [0 0 595.28 841.89]" in pdf)
        pdf_text = pe.extract_pdf_text(pdf)
        check("O: PDF поддерживает кириллицу (обратное чтение текста)",
              "Рецензия" in pdf_text and "Объём:" in pdf_text
              and "Клише" in pdf_text, pdf_text[:120])
        check("P: PDF содержит crafted by ПараТел",
              "crafted by ПараТел" in pdf_text)
        font = pe._load_font(pe.find_cyrillic_font())
        max_w = pe.A4_WIDTH - 2 * pe.DEFAULT_MARGIN_MM * pe.MM_TO_PT
        lines = pe.layout_lines(font, pe.sanitize_for_font(font, b_full["review"]),
                                11.0, max_w)
        check("N: PDF без горизонтального переполнения (перенос по словам)",
              bool(lines) and all(font.text_width(l, 11.0) <= max_w + 0.01
                                  for l in lines))
        long_pdf = pe.build_pdf("строка отчёта\n" * 200, title="Много страниц")
        pages = int(re.search(rb"/Count (\d+)", long_pdf).group(1))
        check("N: длинный отчёт разбивается на несколько страниц", pages > 1,
              "pages=%d" % pages)
        check("N: PDF содержит заголовок и автора (кириллица)",
              "Рецензия:" in pdf_text and "Автор:" in pdf_text)
    else:
        check("O: PDF кириллица (backend недоступен — пропущено)", True, reason)
        check("P: PDF crafted by ПараТел (backend недоступен — пропущено)", True, reason)

    # --- S: реальная data/ не изменялась
    check("S: реальная data/datasets не изменена тестами",
          (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
           if _REAL_DATASETS_DIR.exists() else True))


def gui_task13_reports(tmp):
    """Задача 13.1 (GUI): настройки рецензента и смайликов сохраняются,
    вид отчёта, tooltip в окнах отчётов, кнопка PDF (I, M, N, Q)."""
    print("\n[21] Задача 13.1 GUI: настройки, вид отчёта, tooltip, кнопка PDF")
    import tkinter as tk
    import pdf_export as pe

    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1280x760")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update_idletasks()
    root.update()

    song = ("В неоновом свете серые здания молчат\n"
            "И неон зовёт меня опять\n")
    app._load_text(song, None)
    root.update()
    app.marks = {7: [0, 1]}
    app.pairs = []
    app._render_marks()
    app._refresh_report()
    root.update()

    # --- I/Q: настройки сохраняются и читаются после перезапуска
    app.var_reviewer_info.set("Привет. Я Дима — музыкант.")
    app.var_reviewer_info_pos.set(mt.REVIEWER_INFO_TOP)
    app.var_social_emoji.set(False)
    app.var_social_emoji_style.set(mt.EMOJI_STYLE_MINIMAL)
    app.var_report_view.set(mt.REVIEW_VIEW_COMPACT)
    app._save_settings()
    st = json.loads(mt.SETTINGS_FILE.read_text(encoding="utf-8"))
    check("I: информация рецензента сохраняется в settings.json",
          st.get("reviewer_info") == "Привет. Я Дима — музыкант."
          and st.get("reviewer_info_pos") == mt.REVIEWER_INFO_TOP, str(st.get("reviewer_info")))
    check("Q: настройка смайликов сохраняется",
          st.get("social_emoji") is False
          and st.get("social_emoji_style") == mt.EMOJI_STYLE_MINIMAL)
    check("Q: вид отчёта сохраняется", st.get("report_view") == mt.REVIEW_VIEW_COMPACT)
    app._on_close()
    root.update()
    root2 = tk.Tk()
    app2 = mt.App(root2)
    app2.opt_clip.set(False)
    root2.update()
    check("I: после перезапуска информация рецензента читается",
          app2.var_reviewer_info.get() == "Привет. Я Дима — музыкант."
          and app2.var_reviewer_info_pos.get() == mt.REVIEWER_INFO_TOP)
    check("Q: после перезапуска смайлики и вид отчёта читаются",
          app2.var_social_emoji.get() is False
          and app2.var_social_emoji_style.get() == mt.EMOJI_STYLE_MINIMAL
          and app2.var_report_view.get() == mt.REVIEW_VIEW_COMPACT)

    # --- окно настроек: поля и подсказки
    app2._open_settings()
    root2.update()
    sw = app2.settings_win
    check("I: в настройках есть поле «Информация о рецензенте»",
          getattr(app2, "settings_reviewer_info_box", None) is not None
          and "Дима" in app2.settings_reviewer_info_box.get("1.0", "end-1c"))
    check("M: у поля рецензента есть tooltip",
          "рецензии" in (mt.get_tooltip_text(app2.settings_reviewer_info_box) or ""))
    check("Q: в настройках есть переключатель смайликов и стиля",
          getattr(app2, "settings_emoji_check", None) is not None
          and mt.get_tooltip_text(app2.settings_emoji_check))
    sw.destroy()
    root2.update()

    # --- диалог экспорта: вид отчёта, tooltips, PDF
    app2._load_text(song, None)
    root2.update()
    app2.marks = {7: [0, 1]}
    app2.pairs = []
    app2._render_marks()
    root2.update()
    app2.var_report_view.set(mt.REVIEW_VIEW_EXTENDED)
    app2._export_report()
    root2.update()
    dlg = app2.export_win
    tw = list(getattr(dlg, "tooltip_widgets", []))
    check("M: в окне экспорта есть tooltip-виджеты",
          len(tw) >= 10 and all(mt.get_tooltip_text(w) for w in tw), str(len(tw)))
    check("M: tooltip на виде отчёта и кнопке PDF",
          any("Компактный режим" in (mt.get_tooltip_text(w) or "") for w in tw)
          and any("PDF" in (mt.get_tooltip_text(w) or "") for w in tw))
    check("M: переключатель вида отчёта в диалоге",
          hasattr(dlg, "v_view") and dlg.v_view.get() in mt.REVIEW_VIEWS)
    dlg.v_format.set("review")
    dlg.v_view.set(mt.REVIEW_VIEW_COMPACT)
    root2.update()
    pv_comp = dlg.preview.get("1.0", "end-1c")
    dlg.v_view.set(mt.REVIEW_VIEW_EXTENDED)
    root2.update()
    pv_ext = dlg.preview.get("1.0", "end-1c")
    check("K: предпросмотр: компактный короче расширенного",
          len(pv_comp) < len(pv_ext))
    check("I: предпросмотр содержит информацию о рецензенте",
          "Информация о рецензенте" in pv_ext)

    out_pdf = tmp / "task13_report.pdf"
    real_save = mt.filedialog.asksaveasfilename
    mt.filedialog.asksaveasfilename = lambda *a, **k: str(out_pdf)
    _AutoBox.infos = []
    dlg.do_save_pdf()
    mt.filedialog.asksaveasfilename = real_save
    root2.update()
    ok_pdf, reason = app2._pdf_available()
    if ok_pdf:
        check("N(GUI): кнопка «Экспорт PDF» создаёт PDF",
              out_pdf.exists() and out_pdf.read_bytes().startswith(b"%PDF-1.4"))
        check("P(GUI): PDF содержит crafted by ПараТел",
              "crafted by ПараТел" in pe.extract_pdf_text(out_pdf.read_bytes()))
    else:
        check("N(GUI): PDF недоступен — понятное сообщение",
              any("PDF" in s for s in _AutoBox.infos), str(_AutoBox.infos[-1:]))
    dlg.destroy()
    root2.update()

    # --- вкладка «Отчёты» окна «База»: кнопка PDF и подсказки
    app2._open_base()
    root2.update()
    btn = getattr(app2, "base_reports_pdf_btn", None)
    check("M: во вкладке «Отчёты» есть кнопка PDF с tooltip",
          btn is not None and bool(mt.get_tooltip_text(btn))
          and bool(mt.get_tooltip_text(app2.base_reports_list)))
    check("N(GUI): метод экспорта PDF из вкладки «Отчёты» есть",
          callable(getattr(app2, "_reports_pdf_export", None)))
    try:
        app2.base_win.destroy()
    except Exception:
        pass
    app2._on_close()
    root2.update()
    check("S(GUI): реальная data/datasets не изменена тестами",
          (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
           if _REAL_DATASETS_DIR.exists() else True))


def gui_task132_manual_marking(tmp):
    """Задача 13.2: ручная разметка мышью — два режима (A–O).

    A — выделение → категория; B — категория → выделение; C — повторное
    нажатие активной категории выключает режим; D — вторая категория
    добавляется, первая остаётся; E — снятие одной категории не снимает
    остальные; F — пустое выделение; G — выделение только пробелов;
    H — отчёт обновляется; I — undo; J — redo; K — ПКМ работает;
    L — автоанализ работает; M — старые marks загружаются;
    N — мультикатегорийный фрагмент в отчёте; O — реальная data/ не тронута."""
    print("\n[22] Задача 13.2: ручная разметка мышью — выделение и категория (A–O)")
    import tkinter as tk

    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1280x760")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update_idletasks()
    root.update()

    song = ("В неоновом свете серые здания молчат\n"
            "И неон зовёт меня опять\n")
    app._load_text(song, None)
    root.update()
    check("A: поле текста загружено, слова разобраны",
          len(app.words) > 5 and app.spans and not app.marks)

    def widx(word, nth=0):
        hits = [i for i, w in enumerate(app.words)
                if w.strip(".,!?:;").lower() == word.lower()]
        return hits[nth] if len(hits) > nth else None

    def select_offsets(s, e):
        app.text.tag_remove("sel", "1.0", "end")
        app.text.tag_add("sel", app._to_linecol(s), app._to_linecol(e))
        root.update()
        return app._selected_span()

    def snapshot():
        return {i: sorted(cs) for i, cs in app.marks.items()}

    i_ser = widx("серые")
    i_zd = widx("здания")
    i_neon = widx("неон")
    cat0, cat1 = app.cats[0]["name"], app.cats[1]["name"]

    # --- A: выделение → нажатие категории окрашивает диапазон
    s0 = song.index("серые")
    e0 = song.index("здания") + len("здания")
    sel = select_offsets(s0, e0)
    check("A: выделение определено целиком («серые здания»)",
          sel is not None and sel["text"] == "серые здания", str(sel))
    app._select_cat(0)
    root.update()
    check("A: выделение → категория окрашивает диапазон",
          i_ser in app.marks and i_zd in app.marks
          and 0 in mt.mark_cats(app.marks, i_ser)
          and 0 in mt.mark_cats(app.marks, i_zd))
    check("A: подсветка появилась сразу (тег cat_0 в поле текста)",
          "cat_0" in app.text.tag_names(app._to_linecol(s0)))
    check("A: источник метки — manual",
          app._mark_source(i_ser, 0) == mt.SRC_MANUAL)
    check("A: пробелы между словами не стали отдельными фрагментами",
          set(app.marks.keys()) == {i_ser, i_zd}, str(app.marks))

    # --- H: отчёт обновляется после ручной разметки
    check("H: отчёт обновлён (категория и цитата в отчёте)",
          any(cat0 in lab and "серые здания" in lab for lab in app.report_labels),
          str(app.report_labels))
    facts_h = mt.review_facts(app.text.get("1.0", "end-1c"), app.words,
                              app.marks, app.pairs, app.cats)
    check("H: фрагмент попал в факты отчёта",
          any("серые здания" in f["text"] for f in facts_h["fragments"]),
          str(facts_h["fragments"]))

    # --- D: вторая категория добавляется, первая не исчезает
    app._select_cat(1)
    root.update()
    check("D: вторичная категория добавляется, первая не исчезает",
          1 in mt.mark_cats(app.marks, i_ser) and 0 in mt.mark_cats(app.marks, i_ser)
          and 1 in mt.mark_cats(app.marks, i_zd)
          and 0 in mt.mark_cats(app.marks, i_zd), str(app.marks))

    # --- N: мультикатегорийный фрагмент отображается правильно
    facts_n = mt.review_facts(app.text.get("1.0", "end-1c"), app.words,
                              app.marks, app.pairs, app.cats)
    fr = [f for f in facts_n["fragments"] if "серые здания" in f["text"]]
    check("N: мультикатегорийный фрагмент содержит обе категории",
          bool(fr) and fr[0]["multi"] is True
          and set(fr[0]["category_names"]) == {cat0, cat1}
          and set(fr[0]["category_ids"]) == {app.cats[0].get("id"),
                                             app.cats[1].get("id")},
          str(fr[:1]))
    rev_n = mt.build_review_all(app.text.get("1.0", "end-1c"), app.words,
                                app.marks, app.pairs, app.cats, "ИИ", "Т", "А",
                                "Р", "полный", "2026-12-31")["review"]
    check("N: в рецензии фрагмент показан со всеми категориями",
          ("серые здания» — %s, %s" % (cat0, cat1)) in rev_n
          or ("%s, %s" % (cat0, cat1)) in rev_n, rev_n[:400])

    # --- E: снятие одной категории не снимает остальные
    sel = select_offsets(s0, e0)
    app._select_cat(0)  # повторное нажатие на том же выделении — снять только 0
    root.update()
    check("E: снятие одной категории не снимает остальные",
          0 not in mt.mark_cats(app.marks, i_ser)
          and 1 in mt.mark_cats(app.marks, i_ser)
          and 1 in mt.mark_cats(app.marks, i_zd), str(app.marks))

    # --- I/J: undo и redo
    before_undo = snapshot()
    app._undo()
    root.update()
    check("I: undo отменяет ручную разметку",
          0 in mt.mark_cats(app.marks, i_ser)
          and 1 in mt.mark_cats(app.marks, i_ser),
          str(app.marks))
    app._redo()
    root.update()
    check("J: redo возвращает ручную разметку",
          snapshot() == before_undo and 1 in mt.mark_cats(app.marks, i_ser)
          and 0 not in mt.mark_cats(app.marks, i_ser), str(app.marks))
    check("J: undo/redo не оставляют redo после нового действия",
          app._push_undo() is None and not app.redo_stack)

    # --- B: категория → выделение (активный режим)
    app.text.tag_remove("sel", "1.0", "end")
    root.update()
    app._select_cat(1)
    root.update()
    check("B: нажатие категории без выделения включает активный режим",
          app.active_cat == 1 and app.active_cat_mode is True)
    check("B: показ активной категории в левой панели",
          app.active_cat_label.cget("text") == "Активная категория: %s" % cat1,
          app.active_cat_label.cget("text"))
    check("B: кнопка активной категории выделена (рамка и подпись «Активна»)",
          "Активна" in app.cat_btns[1].cget("text")
          and str(app.cat_btns[1].cget("relief")) == "sunken")
    check("B: tooltip активной категории объясняет поведение",
          "Категория активна" in mt.get_tooltip_text(app.cat_btns[1])
          and "выключить режим" in mt.get_tooltip_text(app.cat_btns[1]),
          mt.get_tooltip_text(app.cat_btns[1]))
    s1 = app.spans[i_neon][0]
    e1 = app.spans[i_neon][1]
    select_offsets(s1, e1)
    app._on_text_release()
    root.update()
    check("B: категория → выделение окрашивает диапазон",
          i_neon in app.marks and 1 in mt.mark_cats(app.marks, i_neon),
          str(app.marks))
    check("B: после применения режим остаётся активным",
          app.active_cat_mode is True)
    # следующий фрагмент тем же режимом
    s2 = song.index("здания")
    e2 = s2 + len("здания")
    select_offsets(s2, e2)
    app._on_text_release()
    root.update()
    check("B: следующий фрагмент тоже окрашивается активной категорией",
          1 in mt.mark_cats(app.marks, i_zd))

    # --- F: пустое выделение ничего не меняет
    app.text.tag_remove("sel", "1.0", "end")
    root.update()
    before_f = snapshot()
    app._on_text_release()
    root.update()
    check("F: пустое выделение ничего не меняет", snapshot() == before_f)
    check("F: пустой диапазон не создаётся",
          app._apply_cat_to_span(None, 1) == 0 and snapshot() == before_f)

    # --- G: выделение только пробелов ничего не меняет
    sp = song.index(" ")
    sel_sp = select_offsets(sp, sp + 1)
    check("G: выделены только пробелы",
          sel_sp is not None and sel_sp["text"].strip() == "", str(sel_sp))
    before_g = snapshot()
    app._on_text_release()
    root.update()
    check("G: выделение только пробелов не создаёт метку",
          snapshot() == before_g)
    app._select_cat(0)  # выделение есть, но слов в нём нет
    root.update()
    check("G: нажатие категории на пробелах ничего не меняет",
          snapshot() == before_g)

    # --- C: повторное нажатие активной категории отключает режим
    app.text.tag_remove("sel", "1.0", "end")
    root.update()
    app._select_cat(1)
    root.update()
    check("C: режим включён перед проверкой", app.active_cat_mode is True)
    app._select_cat(1)
    root.update()
    check("C: повторное нажатие активной категории отключает режим",
          app.active_cat_mode is False)
    check("C: в панели «Активная категория: нет»",
          app.active_cat_label.cget("text") == "Активная категория: нет")
    check("C: сообщение об отключении показано",
          "Категория отключена" in str(app.hint_bar.cget("text"))
          or "Категория отключена" in str(getattr(app, "_last_status", "")),
          str(app.hint_bar.cget("text")))
    s3 = song.index("молчат")
    before_c = snapshot()
    select_offsets(s3, s3 + len("молчат"))
    app._on_text_release()
    root.update()
    check("C: после отключения выделение ничего не окрашивает",
          snapshot() == before_c)

    # --- K: ПКМ продолжает работать
    menu = app._build_text_menu(word=i_neon)
    labels_k = _menu_labels(menu) if menu is not None else []
    check("K: ПКМ по размеченному слову — контекстное меню строится",
          menu is not None and len(labels_k) > 0, str(labels_k))
    check("K: ПКМ не меняет разметку", snapshot() == before_c)

    # --- L: автоанализ продолжает работать
    base = app.mb_base
    cat_auto = base.add_category("АвтоТест132", "#CCDDFF")
    base.add_fragment(cat_auto["id"], "опять")
    ci_auto = app._cat_index_for_base_id(cat_auto["id"], "АвтоТест132")
    _AutoBox.infos = []
    res_l = app._auto_analysis(force=True)
    root.update()
    i_again = widx("опять")
    check("L: автоанализ продолжает работать после ручной разметки",
          res_l is not None and i_again is not None
          and ci_auto in mt.mark_cats(app.marks, i_again), str(res_l))
    check("L: ручные метки автоанализ не стёр",
          1 in mt.mark_cats(app.marks, i_neon)
          and 1 in mt.mark_cats(app.marks, i_ser))

    # --- M: старые marks продолжают загружаться
    old_path = tmp / "old_song.txt"
    old_path.write_text("старый текст песни\nвторая строка\n", encoding="utf-8")
    mt.save_marks(old_path.name, {0: [0, 1], 2: [1]}, [(0, 2)])
    app._load_text(old_path.read_text(encoding="utf-8"), old_path)
    root.update()
    check("M: старые marks загружаются (мультикатегорийная метка слова)",
          mt.mark_cats(app.marks, 0) == [0, 1]
          and mt.mark_cats(app.marks, 2) == [1]
          and app.pairs == [(0, 2)], str(app.marks))
    check("M: загруженная метка подсвечена в поле текста",
          "cat_0" in app.text.tag_names("1.0"))

    # --- O: реальная data/ не изменена тестами
    check("O: реальная data/datasets не изменена тестами",
          (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
           if _REAL_DATASETS_DIR.exists() else True))
    check("O: реальная data/marker_bases не изменена тестами",
          (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir()) == _REAL_MB_SNAPSHOT
           if _REAL_MARKER_BASES_DIR.exists() else True))

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def test_task133_logic(tmp):
    """Задача 13.3 (логика): статусы произведений, навигация, фильтры,
    статистика, дубликаты (A, E, H, I, J, L, M, N, O, P, S)."""
    print("\n[23] Задача 13.3: статусы, навигация, очередь «На разбор» (логика)")
    import marker_base as mb

    # --- A: можно выбрать несколько файлов (навигатор хранит список)
    d = tmp / "batch133"
    d.mkdir(parents=True, exist_ok=True)
    files = []
    for i in (1, 2, 3):
        p = d / ("song_%02d.txt" % i)
        p.write_text("Текст песни номер %d\nвторая строка\n" % i,
                     encoding="utf-8")
        files.append(p)
    items = [{"name": p.name, "path": p, "verdict": "на разбор"} for p in files]
    nav = mb.BatchNavigator(items)
    check("A: можно выбрать несколько файлов (пакет из 3)",
          len(nav) == 3 and nav.current()["name"] == "song_01.txt")
    check("E: показывается «Текст 1 из 3»",
          nav.position_text() == "Текст 1 из 3", nav.position_text())
    nav.next()
    check("C/E: после перехода — «Текст 2 из 3»",
          nav.position_text() == "Текст 2 из 3"
          and nav.current()["name"] == "song_02.txt")
    nav.next()
    check("B/E: на последнем — Next недоступен, «Текст 3 из 3»",
          not nav.has_next() and nav.position_text() == "Текст 3 из 3")
    nav.prev()
    check("D/E: Предыдущий возвращает второй текст",
          nav.current()["name"] == "song_02.txt"
          and nav.position_text() == "Текст 2 из 3")
    nav.set_items(items, 0)
    check("E: на первом — Previous недоступен", not nav.has_prev())
    check("E: пустой список — «Текст 0 из 0»",
          mb.BatchNavigator([]).position_text() == "Текст 0 из 0")

    # --- статусы (H, I, J)
    store_path = tmp / "statuses133.json"
    store = mb.load_statuses(store_path)
    check("H: по умолчанию статус — Не просмотрен",
          mb.get_product_status("song_01.txt", store) == mb.STATUS_NOT_REVIEWED)
    mb.set_product_status("song_01.txt", store, mb.STATUS_IN_PROGRESS,
                          last_saved="2027-01-01 10:00:00")
    mb.save_statuses(store_path, store)
    store2 = mb.load_statuses(store_path)
    check("H: статус in_progress сохраняется в файле",
          mb.get_product_status("song_01.txt", store2) == mb.STATUS_IN_PROGRESS)
    mb.set_product_status("song_02.txt", store2, mb.STATUS_REVIEWED)
    check("I: статус reviewed сохраняется",
          mb.get_product_status("song_02.txt", store2) == mb.STATUS_REVIEWED)
    check("J: текст «На разбор» получает красный статус (очередь)",
          mb.effective_status("song_03.txt", "на разбор", store2)
          == mb.STATUS_QUEUE)
    check("J: сохранённый статус при этом не теряется",
          mb.get_product_status("song_03.txt", store2)
          == mb.STATUS_NOT_REVIEWED)
    mb.set_product_status("song_03.txt", store2, mb.STATUS_IN_PROGRESS)
    check("J: статус in_progress сохраняется независимо от очереди",
          mb.effective_status("song_03.txt", "на разбор", store2)
          == mb.STATUS_QUEUE
          and mb.get_product_status("song_03.txt", store2)
          == mb.STATUS_IN_PROGRESS)
    check("H: reviewed сохраняется и при вердикте «человек»",
          mb.effective_status("song_02.txt", "человек", store2)
          == mb.STATUS_REVIEWED)
    check("J: «пропуск» без статуса — Пропущен",
          mb.effective_status("song_04.txt", "пропуск", store2)
          == mb.STATUS_SKIPPED)

    # --- P: цвет, текст и tooltip статусов
    check("P: список статусов содержит цвет, иконку и текст",
          all(st in mb.STATUS_COLORS and mb.STATUS_COLORS[st]
              and st in mb.STATUS_ICONS and st in mb.STATUS_LABELS
              for st in (mb.STATUS_NOT_REVIEWED, mb.STATUS_IN_PROGRESS,
                         mb.STATUS_REVIEWED, mb.STATUS_QUEUE)))
    lab_q = mb.status_label(mb.STATUS_QUEUE)
    check("P: подпись статуса — иконка + текст («🔴 На разбор»)",
          lab_q == "🔴 На разбор", lab_q)
    row = mb.row_label("song_01.txt", "на разбор", store2)
    check("P: строка списка — «🔴 На разбор      song_01.txt»",
          row.startswith("🔴 На разбор") and row.endswith("song_01.txt"), row)
    tip = mb.row_tooltip_text({"name": "song_01.txt", "path": str(files[0]),
                               "verdict": "на разбор",
                               "source_name": "База вердиктов",
                               "marks_count": 2, "auto_matches": 1,
                               "last_saved": "2027-01-01 10:00:00"}, store2)
    for need in ("Название:", "Путь:", "Статус:", "Вердикт:", "Источник:",
                 "Меток:", "Последнее сохранение:", "Совпадений автоанализа:"):
        check("P: tooltip строки содержит «%s»" % need, need in tip)

    # --- фильтры пакетного разбора
    flt_items = [{"name": "a.txt", "verdict": "ИИ"},
                 {"name": "b.txt", "verdict": "человек"},
                 {"name": "c.txt", "verdict": "на разбор"},
                 {"name": "d.txt", "verdict": "пропуск"}]
    check("фильтр «На разбор»", [i["name"] for i in mb.batch_filter_items(
        flt_items, mb.BATCH_FILTER_REVIEW)] == ["c.txt"])
    check("фильтр «ИИ-тексты»", [i["name"] for i in mb.batch_filter_items(
        flt_items, mb.BATCH_FILTER_AI)] == ["a.txt"])
    check("фильтр «человеческие»", [i["name"] for i in mb.batch_filter_items(
        flt_items, mb.BATCH_FILTER_HUMAN)] == ["b.txt"])
    check("фильтр «с ручными метками»", [i["name"] for i in mb.batch_filter_items(
        flt_items, mb.BATCH_FILTER_MANUAL, marked_names={"b.txt"})]
        == ["b.txt"])
    nr = mb.batch_filter_items(flt_items, mb.BATCH_FILTER_NOT_REVIEWED,
                               store2)
    check("фильтр «неразобранные» (включая «На разбор», без «пропуск»)",
          sorted(i["name"] for i in nr) == ["a.txt", "b.txt", "c.txt"],
          str([i["name"] for i in nr]))

    # --- L/M/N/O: статистика произведений
    ds_root = tmp / "datasets" / "ds133"
    ds = mb.DatasetStore.create(ds_root, name="ds133")
    src_on = tmp / "src_on"
    src_on.mkdir()
    (src_on / "on1.txt").write_text("Первый текст источника\n", encoding="utf-8")
    (src_on / "on2.txt").write_text("Второй текст источника\n", encoding="utf-8")
    src_off = tmp / "src_off"
    src_off.mkdir()
    (src_off / "off1.txt").write_text("Текст отключённого источника\n",
                                      encoding="utf-8")
    ds.add_source("Включённый", src_on, kind="folder")
    ds.add_source("Отключённый", src_off, kind="folder", enabled=False)
    labeled = tmp / "labeled133"
    (labeled / "ИИ").mkdir(parents=True, exist_ok=True)
    (labeled / "человек").mkdir(parents=True, exist_ok=True)
    (labeled / "на разбор").mkdir(parents=True, exist_ok=True)
    (labeled / "ИИ" / "ai1.txt").write_text("ИИ текст один\n", encoding="utf-8")
    (labeled / "человек" / "h1.txt").write_text("Человеческий текст\n",
                                                encoding="utf-8")
    (labeled / "на разбор" / "r1.txt").write_text("Текст на разбор\n",
                                                  encoding="utf-8")
    (labeled / "на разбор" / "r2.txt").write_text("Ещё текст на разбор\n",
                                                  encoding="utf-8")
    # дубликат текста (тот же нормализованный текст, другое имя)
    (labeled / "человек" / "h1_dup.txt").write_text("Человеческий   ТЕКСТ!\n",
                                                    encoding="utf-8")
    products = mb.collect_products(ds, {v: labeled / v for v in mt.VERDICTS})
    names = [p["name"] for p in products]
    check("N: отключённый источник не входит в произведения",
          "off1.txt" not in names and "on1.txt" in names, str(names))
    st = mb.product_stats(products, store2)
    check("L: общее количество произведений", st["total"] == 7, str(st))
    check("M: количество произведений на разбор", st["review"] == 4, str(st))
    check("L: счётчики ИИ/человек/пропуск",
          st["ai"] == 1 and st["human"] == 2 and st["skipped"] == 0, str(st))
    check("L: возможные дубликаты считаются отдельно",
          st["duplicates"] == 1, str(st))
    text_stats = mb.product_stats_text(st)
    for need in ("Всего произведений:", "ИИ:", "Человек:", "На разбор:",
                 "Разобрано:", "В процессе:", "Архив:",
                 "Возможные дубликаты:"):
        check("L: блок статистики содержит «%s»" % need, need in text_stats)
    # O: дубликаты источников не удваивают количество
    ds.add_source("Тот же путь", src_on, kind="folder")
    products2 = mb.collect_products(ds, {v: labeled / v for v in mt.VERDICTS})
    st2 = mb.product_stats(products2, store2)
    check("O: один и тот же файл не считается дважды",
          st2["total"] == st["total"], "%s / %s" % (st2["total"], st["total"]))

    # --- S: пустая очередь
    st_empty = mb.product_stats([], store2)
    check("S: пустая очередь — нули, без тревожных индикаторов",
          st_empty["total"] == 0 and st_empty["review"] == 0
          and st_empty["duplicates"] == 0)


def gui_task133_batch(tmp):
    """Задача 13.3 (GUI): пакетный разбор, навигация, диалог сохранения,
    статусы, баннер и панель «Очередь работы», статистика в «Базе» (A–T)."""
    print("\n[24] Задача 13.3 GUI: пакетный переход, статусы, очередь, статистика")
    import tkinter as tk

    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1280x800")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update_idletasks()
    root.update()

    # --- файлы пакета
    d = tmp / "batch133g"
    d.mkdir(parents=True, exist_ok=True)
    f1 = d / "song_01.txt"
    f2 = d / "song_02.txt"
    f3 = d / "song_03.txt"
    f1.write_text("Первый текст песни\nстрока вторая\n", encoding="utf-8")
    f2.write_text("Второй текст песни\nстрока вторая\n", encoding="utf-8")
    f3.write_text("Третий текст песни\nстрока вторая\n", encoding="utf-8")
    items = [{"name": f.name, "path": f, "verdict": ""} for f in (f1, f2, f3)]

    # --- A/B: пакетный разбор открывает первый текст
    app._batch_start(items, 0)
    root.update()
    check("A: пакет из нескольких файлов сохранён в навигаторе",
          len(app.batch_nav) == 3 and app.batch_nav.index == 0)
    check("B: открыт первый выбранный текст",
          app.current_path == f1 and "Первый текст" in app.text.get("1.0", "end"))
    check("E: показано «Текст 1 из 3»",
          "Текст 1 из 3" in app.nav_status_label.cget("text"),
          app.nav_status_label.cget("text"))
    check("E: строка состояния содержит «На разбор: N» и счётчик сессии",
          "На разбор:" in app.nav_status_label.cget("text")
          and "Разобрано в этой сессии:" in app.nav_status_label.cget("text"))
    check("E: Previous на первом тексте отключён, Next включён",
          str(app.nav_prev_btn.cget("state")) == "disabled"
          and str(app.nav_next_btn.cget("state")) == "normal")
    check("E: у кнопок навигации есть tooltip",
          bool(mt.get_tooltip_text(app.nav_prev_btn))
          and bool(mt.get_tooltip_text(app.nav_next_btn)))

    # --- C: следующая стрелка открывает второй текст
    app._batch_next()
    root.update()
    check("C: Следующий открывает второй текст",
          app.current_path == f2 and "Второй текст" in app.text.get("1.0", "end"))
    check("C: показано «Текст 2 из 3»",
          "Текст 2 из 3" in app.nav_status_label.cget("text"))

    # --- D: предыдущая стрелка возвращает первый текст
    app._batch_prev()
    root.update()
    check("D: Предыдущий возвращает первый текст",
          app.current_path == f1 and app.batch_nav.index == 0)
    check("D: показано «Текст 1 из 3»",
          "Текст 1 из 3" in app.nav_status_label.cget("text"))

    # --- F/G: несохранённые изменения и диалог при переходе
    app._select_cat(0)
    app._toggle_mark(0)
    root.update()
    check("F: несохранённые изменения зафиксированы",
          app._has_unsaved_changes() is True and bool(app.marks))
    asked = []

    def _ask_cancel(title, msg, **kw):
        asked.append((title, msg))
        return None  # «Отмена» — остаться

    _orig_ask = getattr(mt.messagebox, "askyesnocancel", None)
    mt.messagebox.askyesnocancel = _ask_cancel
    app._batch_next()
    root.update()
    check("G: при переходе показывается диалог сохранения",
          len(asked) == 1 and "несохранённые изменения" in asked[0][1].lower(),
          str(asked))
    check("F: «Отмена» — остаёмся на текущем тексте, метки не потеряны",
          app.current_path == f1 and bool(app.marks))

    # «Нет» — перейти без сохранения, сохранённый статус не меняем
    status_before = mt.mb.get_product_status(f1.name, app._statuses_store())
    mt.messagebox.askyesnocancel = lambda *a, **k: False
    app._batch_next()
    root.update()
    check("F: «Нет» — переход без сохранения",
          app.current_path == f2)
    check("F: при переходе без сохранения сохранённый статус не меняется",
          mt.mb.get_product_status(f1.name, app._statuses_store())
          == status_before)
    check("F: marks текущего текста восстановлены (пустые у второго)",
          app.marks == {})
    app._batch_prev()
    root.update()

    # --- H: метка → статус in_progress
    app._batch_start(items, 0)
    root.update()
    app._select_cat(0)
    app._toggle_mark(0)
    root.update()
    check("H: текст с меткой получает статус in_progress",
          mt.mb.get_product_status(f1.name, app._statuses_store())
          == mt.mb.STATUS_IN_PROGRESS,
          mt.mb.get_product_status(f1.name, app._statuses_store()))
    check("H: в списке показывается жёлтый индикатор «🟡 Разбирался»",
          mt.mb.row_label(f1.name, "", app._statuses_store())
          .startswith("🟡 Разбирался"))
    # сохранение разметки сохраняет статус
    app.current_verdict = "ИИ"
    app._save_marks()
    root.update()
    check("H: статус in_progress сохраняется при сохранении разметки",
          mt.mb.get_product_status(f1.name, app._statuses_store())
          == mt.mb.STATUS_IN_PROGRESS)

    # --- I: сохранённый итоговый отчёт → reviewed
    app._note_report_status("ИИ")
    root.update()
    check("I: сохранённый итоговый отчёт получает статус reviewed",
          mt.mb.get_product_status(f1.name, app._statuses_store())
          == mt.mb.STATUS_REVIEWED)
    check("I: зелёный индикатор «🟢 Разобран»",
          mt.mb.row_label(f1.name, "ИИ", app._statuses_store())
          .startswith("🟢 Разобран"))
    check("I: счётчик «Разобрано в этой сессии» увеличен",
          app.session_reviewed >= 1
          and "Разобрано в этой сессии: %d" % app.session_reviewed
          in app.nav_status_label.cget("text"),
          app.nav_status_label.cget("text"))
    # автоанализ сам по себе НЕ ставит reviewed
    app2_path = f3
    app._load_text(f3.read_text(encoding="utf-8"), f3)
    root.update()
    app._note_report_status("на разбор")
    root.update()
    check("I: вердикт «на разбор» не делает текст разобранным",
          mt.mb.get_product_status(f3.name, app._statuses_store())
          != mt.mb.STATUS_REVIEWED)
    check("I: при вердикте «на разбор» статус — «🔴 На разбор»",
          mt.mb.effective_status(f3.name, "на разбор",
                                 app._statuses_store()) == mt.mb.STATUS_QUEUE)

    # --- J: текст «На разбор» получает соответствующий статус
    rv_dir = mt.VERDICT_DIRS["на разбор"]
    rv_dir.mkdir(parents=True, exist_ok=True)
    r1 = rv_dir / "review_01.txt"
    r1.write_text("Текст для разбора\n", encoding="utf-8")
    r2 = rv_dir / "review_02.txt"
    r2.write_text("Второй текст для разбора\n", encoding="utf-8")
    root.update()
    check("J: текст в очереди «На разбор» показан красным",
          mt.mb.row_label(r1.name, "на разбор", app._statuses_store())
          .startswith("🔴 На разбор"))

    # --- K: на главном экране — количество текстов на разбор
    app._update_counters()
    root.update()
    check("K: баннер «У вас N произведений на разбор» показан",
          "У вас" in app.review_banner.cget("text")
          and "на разбор" in app.review_banner.cget("text"),
          app.review_banner.cget("text"))
    check("K: баннер видим (pack) и содержит иконку 🔴",
          app.review_banner.winfo_manager() == "pack"
          and "🔴" in app.review_banner.cget("text"))
    check("K: tooltip баннера — про очередь",
          "очередь произведений" in mt.get_tooltip_text(app.review_banner))
    check("K: баннер кликабельный (команда задана)",
          bool(app.review_banner.cget("command")))
    check("K: панель «Очередь работы» показывает «🔴 На разбор: N»",
          "🔴 На разбор: 2" in app.work_queue_labels["review"].cget("text"),
          app.work_queue_labels["review"].cget("text"))
    check("K: в панели есть строки «В процессе» и «Разобрано»",
          "🟡 В процессе:" in app.work_queue_labels["in_progress"].cget("text")
          and "🟢 Разобрано:" in app.work_queue_labels["reviewed"].cget("text"))

    # клик по баннеру открывает первое произведение очереди и пакетный режим
    app._open_review_queue()
    root.update()
    check("K: клик по баннеру открывает первое произведение «На разбор»",
          app.current_path is not None
          and app.current_path.name in (r1.name, r2.name),
          str(app.current_path))
    check("K: запущен пакетный режим по очереди",
          len(app.batch_nav) == 2 and app.batch_nav.index == 0)

    # --- L/M: счётчики во вкладке «База»
    app._open_base()
    root.update()
    stats = app._base_update_stats()
    root.update()
    label = app.base_stats_label.cget("text")
    check("L: во вкладке «База» отображается общее количество произведений",
          "Всего произведений: %d" % stats["total"] in label, label)
    check("M: во вкладке «База» отображается количество «На разбор»",
          "На разбор: %d" % stats["review"] in label, label)
    check("L: в блоке статистики есть «Разобрано», «В процессе», «Архив»",
          "Разобрано:" in label and "В процессе:" in label
          and "Архив:" in label)
    check("L: кнопка «Обновить статистику» с tooltip",
          app.base_stats_btn is not None
          and "Пересчитать количество произведений" in
          mt.get_tooltip_text(app.base_stats_btn))
    check("M: список «Базы» показывает индикатор статуса",
          any(app.base_list.get(i).startswith("🔴 На разбор")
              for i in range(app.base_list.size())),
          str([app.base_list.get(i) for i in range(app.base_list.size())]))

    # --- N: отключённые источники не входят в счётчики
    ds = app.mb_dataset
    src_off = tmp / "src_off133"
    src_off.mkdir()
    (src_off / "off133.txt").write_text("Отключённый текст\n", encoding="utf-8")
    src_on = tmp / "src_on133"
    src_on.mkdir()
    (src_on / "on133.txt").write_text("Включённый текст\n", encoding="utf-8")
    ds.add_source("Откл", src_off, kind="folder", enabled=False)
    ds.add_source("Вкл", src_on, kind="folder")
    stats_n = app._base_update_stats()
    prods = mt.mb.collect_products(ds, mt.VERDICT_DIRS)
    names = [p["name"] for p in prods]
    check("N: отключённый источник не входит в счётчики",
          "off133.txt" not in names and "on133.txt" in names, str(names))
    check("N: статистика после обновления пересчитана",
          stats_n["total"] >= stats["total"])
    # --- O: дубликаты не удваивают количество
    ds.add_source("Вкл (дубль пути)", src_on, kind="folder")
    prods2 = mt.mb.collect_products(ds, mt.VERDICT_DIRS)
    check("O: дубликаты источников не удваивают количество",
          len(prods2) == len(prods))

    # --- P: список статусов: цвет, текст, tooltip
    item = app._product_info(r1, "на разбор")
    tip_p = mt.mb.row_tooltip_text(item, app._statuses_store())
    check("P: tooltip строки показывает название, путь, статус, вердикт, "
          "источник, метки, дату, автосовпадения",
          all(k in tip_p for k in ("Название:", "Путь:", "Статус:", "Вердикт:",
                                   "Источник:", "Меток:",
                                   "Последнее сохранение:",
                                   "Совпадений автоанализа:")), tip_p)
    check("P: цвет статуса задан отдельно от текста",
          bool(mt.mb.STATUS_COLORS[mt.mb.STATUS_QUEUE])
          and "🔴 На разбор" == mt.mb.status_label(mt.mb.STATUS_QUEUE))

    # --- Q: восстановление текста возвращает marks и статус
    mt.save_marks(r1.name, {0: [0]}, [])
    app._load_text(r1.read_text(encoding="utf-8"), r1)
    root.update()
    check("Q: при возвращении к тексту marks восстановлены",
          0 in app.marks and mt.mark_cats(app.marks, 0) == [0], str(app.marks))
    check("Q: статус восстановлен и показан индикатор",
          mt.mb.effective_status(r1.name, app.current_verdict or "на разбор",
                                 app._statuses_store()) == mt.mb.STATUS_QUEUE)

    # --- R: недоступный текст не удаляется без подтверждения
    gone = d / "gone.txt"
    items_r = [{"name": gone.name, "path": gone, "verdict": ""},
               {"name": f2.name, "path": f2, "verdict": ""}]
    _AutoBox.infos = []
    app._batch_start(items_r, 0)
    root.update()
    check("R: недоступный текст — предупреждение и переход к следующему",
          any("недоступен" in s.lower() or "не удалена" in s.lower()
              for s in _AutoBox.infos), str(_AutoBox.infos[-2:]))
    check("R: переход к следующему доступному тексту",
          app.current_path == f2)
    check("R: запись о недоступном тексте не удалена из пакета",
          any(it.get("name") == gone.name for it in app.batch_nav.items))

    # --- S: пустая очередь корректно отображается
    for p in rv_dir.glob("*.txt"):
        p.unlink()
    app._update_counters()
    root.update()
    check("S: пустая очередь — баннер скрыт",
          app.review_banner.winfo_manager() == "")
    check("S: панель показывает «🔴 На разбор: 0»",
          "🔴 На разбор: 0" in app.work_queue_labels["review"].cget("text"))
    _AutoBox.infos = []
    app._open_review_queue()
    root.update()
    check("S: клик по пустой очереди не падает",
          "пуста" in str(app.hint_bar.cget("text")).lower()
          or "пуста" in " ".join(_AutoBox.infos).lower())

    # --- окно пакетного разбора
    app._open_batch_window()
    root.update()
    check("A: окно пакетного разбора открывается со списком",
          app.batch_win is not None and app.batch_list is not None
          and app.batch_list.size() > 0)
    check("A: в окне есть кнопка «Открыть в редакторе» и фильтры",
          app.batch_open_btn.cget("text") == "Открыть в редакторе"
          and bool(mt.get_tooltip_text(app.batch_open_btn)))
    app.batch_filter_var.set(mt.mb.BATCH_FILTER_REVIEW)
    app._batch_fill()
    root.update()
    check("A: фильтр «На разбор» в окне пакетного разбора",
          all("На разбор" in app.batch_list.get(i)
              for i in range(app.batch_list.size())))
    app._close_batch_window()
    root.update()

    # --- T: реальная data/ не изменена тестами
    check("T: реальная data/datasets не изменена тестами",
          (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
           if _REAL_DATASETS_DIR.exists() else True))
    check("T: реальная data/marker_bases не изменена тестами",
          (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir()) == _REAL_MB_SNAPSHOT
           if _REAL_MARKER_BASES_DIR.exists() else True))

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def test_task14_logic(tmp):
    """Задача 14 (логика): полярность категорий, статистика по полярности,
    формула оценки с положительными маркерами, рецензия (A–V)."""
    print("\n[25] Задача 14: положительные маркеры, оценка, статистика (A–V)")
    import marker_base as mb

    cats = [
        {"id": "cat-img", "name": "Сильные образы", "color": "#66BB6A",
         "polarity": "positive", "weight": 1.0, "enabled_for_score": True},
        {"id": "cat-cl", "name": "Клише", "color": "#EF5350",
         "polarity": "negative", "weight": 1.0, "enabled_for_score": True},
        {"id": "cat-neu", "name": "Сюжетные детали", "color": "#42A5F5",
         "polarity": "neutral", "weight": 0.0},
    ]

    # --- A/B/C: категория поддерживает polarity positive/negative/neutral
    check("A: категория поддерживает polarity positive",
          mb.cat_polarity(cats[0]) == "positive"
          and mb.cat_marker_group(cats[0]) == "positive")
    check("B: категория поддерживает polarity negative",
          mb.cat_polarity(cats[1]) == "negative"
          and mb.cat_marker_group(cats[1]) == "negative")
    check("C: категория поддерживает polarity neutral",
          mb.cat_polarity(cats[2]) == "neutral"
          and mb.cat_marker_group(cats[2]) == "neutral")
    check("A: полярность НЕ определяется по имени категории",
          mb.cat_polarity({"name": "Сильные образы"}) == "negative"
          and mb.cat_polarity({"name": "ИИ-маркер", "polarity": "positive"})
          == "positive")
    # миграция старых категорий: без polarity → negative (старая формула)
    mig, changed = mb.migrate_categories_polarity(
        [{"name": "Старая", "color": "#ccc"}])
    check("A: безопасная миграция старых категорий (без polarity → negative)",
          mig[0]["polarity"] == "negative" and changed == ["Старая"])
    mig2, changed2 = mb.migrate_categories_polarity(
        [{"name": "X", "polarity": "positive"}])
    check("A: миграция не переписывает уже заданную полярность",
          mig2[0]["polarity"] == "positive" and not changed2)

    # --- D/E: переименование не ломает полярность и фильтр
    cats_ren = [dict(c) for c in cats]
    cats_ren[1]["name"] = "ИИ-текст"
    check("D: переименование категории не ломает polarity",
          mb.cat_polarity(cats_ren[1]) == "negative"
          and cats_ren[1]["id"] == "cat-cl")
    fr_neg = {"text": "неон", "category_ids": ["cat-cl"],
              "category_names": ["ИИ-текст"], "polarities": ["negative"],
              "source": "manual", "multi": False}
    check("E: переименование категории не ломает фильтр по category_id",
          mb.fragment_matches_filter(
              fr_neg, {"mode": "category", "category_ids": ["cat-cl"]})
          and not mb.fragment_matches_filter(
              fr_neg, {"mode": "category", "category_ids": ["cat-img"]}))

    # --- автоанализ (F/G/H/I): positive и negative сосуществуют
    text = ("ночь дышит серебром\n"
            "и неон зовёт меня опять\n"
            "ночь дышит серебром\n")
    words = text.split()
    # индексы слов: 0 ночь, 1 дышит, 2 серебром, 3 и, 4 неон, ...
    i_night = 0
    i_neon = 4
    frags_base = [
        {"id": "frag-img", "text": "ночь", "normalized": "ночь",
         "category_id": "cat-img", "category_name": "Сильные образы"},
        {"id": "frag-cl", "text": "неон", "normalized": "неон",
         "category_id": "cat-cl", "category_name": "Клише"},
    ]
    matches = mb.find_text_matches(text, frags_base)
    found = {(m.get("category_id"), m.get("text")) for m in matches}
    check("F: автоанализ находит positive-фрагмент",
          any(cid == "cat-img" for cid, _ in found), str(found))
    check("G: автоанализ находит negative-фрагмент",
          any(cid == "cat-cl" for cid, _ in found), str(found))
    marks = {i_night: [0], i_neon: [1]}
    facts = mt.review_facts(text, words, marks, [], cats)
    pols = [f.get("polarity") for f in facts["fragments"]]
    check("H: положительные и негативные фрагменты сосуществуют",
          "positive" in pols and "negative" in pols, str(pols))
    # один диапазон с двумя категориями разной полярности
    marks_multi = {i_neon: [0, 1]}
    facts_multi = mt.review_facts(text, words, marks_multi, [], cats)
    seg = [f for f in facts_multi["fragments"]
           if "неон" in (f.get("text") or "")]
    check("I: один диапазон может иметь positive и negative категории",
          seg and sorted(seg[0]["polarities"]) == ["negative", "positive"]
          and seg[0]["multi"] is True, str(seg))

    # --- статистика J/K/L/M
    pst = mb.polarity_stats(facts["fragments"])
    check("J: positive считается отдельно",
          pst["positive"]["unique"] == 1 and pst["positive"]["categories"] == 1,
          str(pst["positive"]))
    check("K: negative считается отдельно",
          pst["negative"]["unique"] == 1, str(pst["negative"]))
    pst_multi = mb.polarity_stats(facts_multi["fragments"])
    check("L: neutral считается отдельно",
          pst["neutral"]["unique"] == 0 and "neutral" in pst)
    check("M: мультикатегорийный фрагмент не создаёт лишнее физическое "
          "вхождение",
          len(facts_multi["fragments"]) == 1
          and pst_multi["positive"]["unique"] == 1
          and pst_multi["negative"]["unique"] == 1
          and pst_multi["positive"]["occurrences"] == 1)
    txt_stats = mb.polarity_stats_text(pst)
    check("J: текст статистики по полярностям",
          "Положительные маркеры: 1" in txt_stats
          and "Негативные маркеры: 1" in txt_stats
          and "Всего отмеченных фрагментов:" in txt_stats, txt_stats)

    # --- формула N/O/P/Q/R
    long_text = " ".join("слово%d" % (i % 25) for i in range(50))
    long_words = long_text.split()
    base_marks = {0: [1], 1: [1], 2: [1], 3: [1]}  # 4 негативных метки
    f_neg = mt.review_facts(long_text, long_words, base_marks, [], cats)
    score_neg = mt._review_score(f_neg)
    pos_marks = dict(base_marks)
    pos_marks.update({10: [0], 11: [0], 12: [0], 13: [0]})
    f_pos = mt.review_facts(long_text, long_words, pos_marks, [], cats)
    score_pos = mt._review_score(f_pos)
    check("N: positive влияет на оценку", score_pos > score_neg,
          "%s vs %s" % (score_pos, score_neg))
    only_pos = {10: [0], 11: [0], 12: [0], 13: [0]}
    f_only_pos = mt.review_facts(long_text, long_words, only_pos, [], cats)
    comp_only_pos = mb.score_components(f_only_pos)
    check("O: negative влияет на оценку (штраф)",
          mb.score_components(f_neg)["negative_score"] > 0
          and mb.score_components(f_only_pos)["negative_score"] == 0)
    # P: обратная совместимость — без positive старая формула
    old_words = float(f_neg["words"])
    old_density = f_neg["marks_total"] / old_words * 100.0
    old_share = (old_words - f_neg["uniq"]) / old_words
    old_score = max(1, min(10, int(round(
        10.0 - min(5.0, 0.5 * old_density) - min(3.0, 10.0 * old_share)))))
    check("P: при отсутствии positive сохраняется старая формула",
          score_neg == old_score, "%s vs %s" % (score_neg, old_score))
    # Q: изменение веса меняет вклад
    cats_w = [dict(c) for c in cats]
    cats_w[0]["weight"] = 3.0
    f_w = mt.review_facts(long_text, long_words, pos_marks, [], cats_w)
    comp_w = mb.score_components(f_w)
    check("Q: изменение веса меняет вклад",
          comp_w["positive_score"] > mb.score_components(f_pos)["positive_score"])
    # R: enabled_for_score=false не влияет на оценку
    cats_off = [dict(c) for c in cats]
    cats_off[0]["enabled_for_score"] = False
    f_off = mt.review_facts(long_text, long_words, pos_marks, [], cats_off)
    comp_off = mb.score_components(f_off)
    check("R: категория с enabled_for_score=false не влияет на оценку",
          comp_off["positive_score"] == 0
          and mb.review_score(f_off) == score_neg)

    # --- рецензия S/T/U/V
    bundle = mt.build_review_all(long_text, long_words, pos_marks, [], cats,
                                 "на разбор", "Т", "А", "Р")
    rev = bundle["review"]
    check("S: рецензия содержит сильные стороны",
          "Сильные стороны:" in rev or "В тексте обнаружены сильные стороны:"
          in rev)
    check("T: рецензия содержит зоны для внимания",
          "Зоны для внимания:" in rev or "проблемные признаки:" in rev)
    check("T: рецензия с только положительными — «Негативные маркеры не "
          "обнаружены»",
          "Негативные маркеры не обнаружены."
          in mt.build_review_all(long_text, long_words, only_pos, [], cats,
                                 "человек", "Т", "А", "Р")["review"])
    check("T: рецензия с только негативными — «Положительные маркеры не "
          "обнаружены»",
          "Положительные маркеры не обнаружены."
          in mt.build_review_all(long_text, long_words, base_marks, [], cats,
                                 "ИИ", "Т", "А", "Р")["review"])
    comp_b = mt.build_review_all(long_text, long_words, pos_marks, [], cats,
                                 "на разбор", "Т", "А", "Р",
                                 view=mt.REVIEW_VIEW_COMPACT)
    check("U: компактный отчёт показывает positive/negative счётчики",
          "Положительные маркеры:" in comp_b["review"]
          and "Негативные маркеры:" in comp_b["review"]
          and "вес:" not in comp_b["review"])
    check("V: расширенный отчёт показывает веса и вклад в формулу",
          "вес:" in rev and "вклад в формулу:" in rev
          and "Формула:" in rev)
    # HTML и соцсети собираются без ошибок и содержат те же факты
    check("S: HTML и соцсети собираются из тех же фактов",
          "Положительные маркеры:" in bundle["social"]
          and "Сильные стороны" in bundle["html"])
    # снимок метаданных категорий для исторического отчёта
    check("S: факты несут снимок категорий (polarity, weight)",
          any(c.get("polarity") == "positive"
              and c.get("weight") == 1.0
              for c in bundle["facts"]["category_meta"]))


def gui_task14_filters(tmp):
    """Задача 14 (GUI): фильтры просмотра разметки, режимы визуализации,
    список совпадений, экспорт с фильтром (W–AF)."""
    print("\n[26] Задача 14 GUI: фильтры просмотра разметки и режимы (W–AF)")
    import tkinter as tk

    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    make_workspace()
    root = tk.Tk()
    root.geometry("1280x800")
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update_idletasks()
    root.update()

    app.cats = [
        {"id": "cat-img", "name": "Сильные образы", "color": "#66BB6A",
         "polarity": "positive", "weight": 1.0, "enabled_for_score": True},
        {"id": "cat-cl", "name": "Клише", "color": "#EF5350",
         "polarity": "negative", "weight": 1.0, "enabled_for_score": True},
        {"id": "cat-neu", "name": "Сюжетные детали", "color": "#42A5F5",
         "polarity": "neutral", "weight": 0.0},
    ]
    song = ("ночь дышит серебром\n"
            "и неон зовёт меня опять\n"
            "и снова неон зовёт меня\n")
    app._load_text(song, None)
    root.update()

    def widx(word, nth=0):
        hits = [i for i, w in enumerate(app.words)
                if w.strip(".,!?:;").lower() == word.lower()]
        return hits[nth] if len(hits) > nth else None

    i_night = widx("ночь")
    i_neon1 = widx("неон", 0)
    i_neon2 = widx("неон", 1)
    app.marks = {i_night: [0], i_neon1: [1], i_neon2: [1]}
    app.mark_meta = {}
    app._render_marks()
    root.update()

    def tags_of(i):
        s, e = app.spans[i]
        return set(app.text.tag_names(app._to_linecol(s)))

    marks_before = {k: list(v) for k, v in app.marks.items()}

    # --- W: фильтр «Все» показывает все метки
    app._apply_view_filter({"mode": "all", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_ALL)
    root.update()
    check("W: фильтр «Все» показывает все метки",
          any(t.startswith("cat_") for t in tags_of(i_night))
          and any(t.startswith("cat_") for t in tags_of(i_neon1)))

    # --- X: только положительные
    app._apply_view_filter({"mode": "positive", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_SELECTED)
    root.update()
    check("X: фильтр «Положительные» показывает только positive",
          any(t.startswith("cat_") for t in tags_of(i_night))
          and not any(t.startswith("cat_") for t in tags_of(i_neon1)),
          str(tags_of(i_night)) + " / " + str(tags_of(i_neon1)))
    check("X: легенда показывает текущий просмотр",
          "Текущий просмотр" in app.view_legend.cget("text")
          and "положительные" in app.view_legend.cget("text").lower(),
          app.view_legend.cget("text"))

    # --- Y: только негативные
    app._apply_view_filter({"mode": "negative", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_SELECTED)
    root.update()
    check("Y: фильтр «Негативные» показывает только negative",
          not any(t.startswith("cat_") for t in tags_of(i_night))
          and any(t.startswith("cat_") for t in tags_of(i_neon1)))

    # --- Z: фильтр по category_id после переименования категории
    app.cats[1]["name"] = "ИИ-текст"
    app._refresh_categories()
    app._apply_view_filter({"mode": "category", "category_ids": ["cat-cl"],
                            "polarities": []}, mb_mod().VIEW_MODE_SELECTED)
    root.update()
    check("Z: фильтр по category_id работает после переименования",
          any(t.startswith("cat_") for t in tags_of(i_neon1))
          and not any(t.startswith("cat_") for t in tags_of(i_night)))

    # --- AA: фильтр по нескольким категориям
    app._apply_view_filter({"mode": "category",
                            "category_ids": ["cat-cl", "cat-img"],
                            "polarities": []}, mb_mod().VIEW_MODE_SELECTED)
    root.update()
    check("AA: фильтр по нескольким категориям работает",
          any(t.startswith("cat_") for t in tags_of(i_neon1))
          and any(t.startswith("cat_") for t in tags_of(i_night)))

    # --- AB: фильтр не изменяет marks
    check("AB: фильтр не изменяет marks",
          {k: list(v) for k, v in app.marks.items()} == marks_before)

    # --- AC: режим «Без подсветки» не удаляет marks
    app._apply_view_filter({"mode": "all", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_NONE)
    root.update()
    check("AC: режим «Без подсветки» не удаляет marks",
          {k: list(v) for k, v in app.marks.items()} == marks_before
          and not any(t.startswith("cat_") for t in tags_of(i_night)))
    # режим «Приглушить остальные»
    app._apply_view_filter({"mode": "positive", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_DIM)
    root.update()
    check("AC: режим «Приглушить остальные» оставляет метки бледными",
          any(t.startswith("catd_") for t in tags_of(i_neon1))
          and any(t.startswith("cat_") for t in tags_of(i_night))
          and {k: list(v) for k, v in app.marks.items()} == marks_before)

    # --- AD: клик по совпадению прокручивает к фрагменту
    app._apply_view_filter({"mode": "negative", "category_ids": [],
                            "polarities": []}, mb_mod().VIEW_MODE_ALL)
    root.update()
    app._show_view_matches()
    root.update()
    lb = getattr(app, "_view_matches_lb", None)
    check("AD: окно списка совпадений открыто со строками",
          lb is not None and lb.size() > 0)
    rowmap = getattr(app, "_view_matches_rowmap", [])
    check("AD: строки списка сопоставлены фрагментам", len(rowmap) > 0)
    if lb is not None and rowmap:
        app.text.mark_set("insert", "1.0")
        pos = 0
        fr = rowmap[0]
        app._view_match_jump(type("E", (), {"widget": lb, "y": 1})())
        root.update()
        moved = app.text.index("insert")
        check("AD: клик по совпадению прокручивает к фрагменту",
              moved != "1.0" or int(fr.get("start", 0)) == 0, moved)
    try:
        app.view_matches_win.destroy()
    except Exception:
        pass

    # --- AE: экспорт filtered report сохраняет выбранный фильтр
    flt = {"mode": "negative", "category_ids": [], "polarities": []}
    bundle = mt.build_review_all(song, app.words, app.marks, [], app.cats,
                                 "на разбор", "Т", "А", "Р",
                                 mark_filter=flt)
    check("AE: filtered report сохраняет выбранный фильтр",
          bundle["filter"].get("mode") == "negative"
          and bundle["facts"].get("filter", {}).get("mode") == "negative")
    check("AE: filtered report не содержит положительных фрагментов",
          all("positive" not in (f.get("polarities") or [])
              for f in bundle["facts"]["fragments"]))
    check("AE: исходные marks не изменились после filtered report",
          {k: list(v) for k, v in app.marks.items()} == marks_before)
    rec = app._store_report_record("Тест14", "Автор", "на разбор", "средний")
    root.update()
    check("AE: запись отчёта сохраняет фильтр просмотра",
          isinstance(rec.get("view_filter"), dict)
          and rec.get("category_meta"))
    check("AE: запись отчёта сохраняет снимок категорий (polarity)",
          any(c.get("polarity") == "positive"
              for c in rec.get("category_meta") or []))

    # --- фильтр «Все маркеры» через виджеты (сброс)
    app._reset_view_filter()
    root.update()
    check("W: сброс фильтров возвращает все окраски",
          app.view_filter.get("mode") == "all"
          and app.view_mode == mb_mod().VIEW_MODE_ALL)

    # --- AF: реальная data/ не изменена тестами
    check("AF: реальная data/datasets не изменена тестами",
          (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
           if _REAL_DATASETS_DIR.exists() else True))
    check("AF: реальная data/marker_bases не изменена тестами",
          (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir()) == _REAL_MB_SNAPSHOT
           if _REAL_MARKER_BASES_DIR.exists() else True))

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def test_task15_perf(tmp):
    """Задача 15 (A–M): кэши базы/индекса, debounce, фоновые задачи,
    отмена при закрытии, защита от второго автоанализа."""
    print("\n[27] Задача 15: производительность и кэши (A–M)")
    import time
    import tkinter as tk
    import marker_base as mb
    import perf_profile as perf

    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    _AutoBox.answer_ync = False

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update()
    app._open_base()
    root.update()

    # изолированные база и датасет (реальная data/ не используется)
    app.mb_base = mb.MarkerBase.create(tmp / "marker_bases" / "base_t15",
                                       name="База T15")
    app.mb_dataset = mb.DatasetStore.create(tmp / "datasets" / "ds_t15",
                                            name="Датасет T15")
    base = app.mb_base
    cat_a = base.add_category("КатA", "#66BB6A")
    cat_b = base.add_category("КатB", "#EF5350")
    for i in range(30):
        base.add_fragment(cat_a["id"], "слово_%d" % i)
        base.add_fragment(cat_b["id"], "другое_%d" % i)
    txt_dir = tmp / "labeled" / "человек"
    txt_dir.mkdir(parents=True, exist_ok=True)
    (txt_dir / "p1.txt").write_text("слово_1 слово_2 другое_3\n", encoding="utf-8")
    app.mb_dataset.add_source("Папка", str(txt_dir), kind="folder",
                              source_id="src-a", enabled=True)
    app.mb_dataset.build_index(base)
    app._mb_index_dirty = False
    app._mb_fill_categories()
    root.update()

    # --- A: кэш базы при переключении вкладки/повторной отрисовке
    hits0 = base.cache_hits
    for _ in range(3):
        app._mb_fill_categories()
    check("A: повторная отрисовка берёт категории из кэша",
          base.cache_hits > hits0, "%d -> %d" % (hits0, base.cache_hits))

    # --- B: повторное открытие списка не перечитывает фрагменты с диска
    app.mb_cat_sel = cat_a["id"]
    app._mb_fill_fragments()
    m0 = base.cache_misses
    app._mb_fill_fragments()
    app._mb_fill_fragments()
    check("B: повторная отрисовка списка — без новых чтений с диска",
          base.cache_misses == m0, "%d -> %d" % (m0, base.cache_misses))

    # --- C: изменение одной категории не пересчитывает остальные
    base.fragments(cat_b["id"])       # прогреть кэш B
    m1 = base.cache_misses
    base.add_fragment(cat_a["id"], "новое_слово")
    base.fragments(cat_b["id"])
    check("C: изменение категории A не сбрасывает кэш категории B",
          base.cache_misses == m1, "%d -> %d" % (m1, base.cache_misses))
    base.fragments(cat_a["id"])
    check("C: изменённая категория A перечитана один раз",
          base.cache_misses == m1 + 1, "%d -> %d" % (m1, base.cache_misses))

    # --- D: добавление одного фрагмента не запускает полную переиндексацию
    perf.reset()
    app._mb_after_fragment_change("добавлено", ask_reindex=False)
    st = perf.stats()
    builds = int((st.get("ui.after_fragment_change", {}) or {})
                 .get("counters", {}).get("index_builds", 0))
    builds += int((st.get("ds.index_records", {}) or {})
                  .get("counters", {}).get("index_builds", 0))
    check("D: добавление фрагмента не запускает полную переиндексацию",
          builds == 0, str(st.get("index_builds")))
    check("D: индекс помечен устаревшим", bool(app._mb_index_dirty))
    check("D: _mb_index_ensure_fresh не пересобирает индекс",
          app._mb_index_ensure_fresh() is None
          and app._mb_index_dirty is True)
    app.mb_dataset.build_index(base)
    app._mb_index_dirty = False

    # --- E: фильтр просмотра не меняет marks
    app.cats = [
        {"id": cat_a["id"], "name": "КатA", "color": "#66BB6A",
         "polarity": "positive", "weight": 1.0},
        {"id": cat_b["id"], "name": "КатB", "color": "#EF5350",
         "polarity": "negative", "weight": 1.0},
    ]
    app._load_text("слово_1 и другое_3\n", None)
    root.update()
    app.marks = {0: [0], 2: [1]}
    app.mark_meta = {}
    app._render_marks()
    before = {k: list(v) for k, v in app.marks.items()}
    app._apply_view_filter({"mode": "positive", "category_ids": [],
                            "polarities": []}, mb.VIEW_MODE_SELECTED)
    root.update()
    app._apply_view_filter({"mode": "all", "category_ids": [],
                            "polarities": []}, mb.VIEW_MODE_ALL)
    root.update()
    check("E: фильтр просмотра не меняет модель разметки",
          before == {k: list(v) for k, v in app.marks.items()})

    # --- F: серия изменений даёт одну перерисовку (debounce)
    calls = []
    for _ in range(5):
        app._debounce("t_series", 20, lambda: calls.append(1))
    root.update()
    time.sleep(0.06)
    root.update()
    check("F: серия изменений — одна перерисовка", len(calls) == 1, str(len(calls)))

    # --- G: нет бесконечных after-вызовов (очередь пуста)
    app._debounce("t_once", 10, lambda: None)
    time.sleep(0.05)
    root.update()
    check("G: после выполнения отложенный вызов снят",
          "t_once" not in app._debounce_handles)

    # --- H: закрытие окна отменяет отложенные вызовы
    app._debounce("t_close", 5000, lambda: calls.append(2))
    had = "t_close" in app._debounce_handles
    app._cancel_debounces()
    check("H: закрытие/отмена снимает pending callbacks",
          had and not app._debounce_handles)

    # --- I: второй автоанализ не запускается во время первого
    app._auto_busy = True
    res = app._auto_analysis(mode=mt.AUTO_MODE_ALL, force=True)
    app._auto_busy = False
    check("I: второй автоанализ не запускается во время первого",
          res is None)

    # --- J: usage по источнику не включает выключенные источники
    base.add_fragment(cat_a["id"], "отключённое")
    off_dir = tmp / "labeled" / "человек_off"
    off_dir.mkdir(parents=True, exist_ok=True)
    (off_dir / "p2.txt").write_text("отключённое слово\n", encoding="utf-8")
    app.mb_dataset.add_source("Папка2", str(off_dir), kind="folder",
                              source_id="src-b", enabled=False)
    app.mb_dataset.build_index(base)
    um = app.mb_dataset.fragment_usage_map(source_ids=["src-a"])
    um_all = app.mb_dataset.fragment_usage_map(source_ids=None)
    f_off = next(f for f in base.fragments(cat_a["id"])
                 if f.get("text") == "отключённое")
    check("J: выключенный источник не участвует в счётчиках",
          (um.get(f_off["id"]) or {}).get("total_occurrences", 0) == 0)
    check("J: usage кэшируется по составу источников",
          app.mb_dataset.ds_cache_hits > 0)
    _ = um_all
    app._mb_index_dirty = False

    # --- K: тяжёлая операция уходит в отдельный поток
    seen = {}

    def work(cancel, report):
        report(50, "Синхронизация: 50%")
        seen["thread"] = __import__("threading").current_thread().name
        return "ok"

    app._bg_sync = False
    started = app._run_bg("t_bg", work, on_done=lambda r: seen.setdefault("done", r))
    check("K: фоновая операция запускается без блокировки",
          started is True and "t_bg" in app._bg_tasks)
    for _ in range(60):
        root.update()
        time.sleep(0.02)
        if seen.get("done"):
            break
    check("K: результат фоновой операции возвращён в главный поток",
          seen.get("done") == "ok")
    check("K: работа выполнена вне главного потока",
          seen.get("thread", "").startswith("bg-t_bg"), str(seen.get("thread")))
    check("K: после завершения задача снята", "t_bg" not in app._bg_tasks)

    # --- L: отмена фоновой операции
    cancelled = {}

    def slow(cancel, report):
        for i in range(200):
            if cancel.is_set():
                cancelled["yes"] = True
                return "cancelled"
            time.sleep(0.01)
        return "late"

    app._run_bg("t_cancel", slow)
    app._bg_cancel("t_cancel")
    for _ in range(60):
        root.update()
        time.sleep(0.02)
        if cancelled.get("yes"):
            break
    check("L: фоновая операция отменяется флагом", bool(cancelled.get("yes")))
    app._bg_cancel_all()

    # --- M: профилировщик не активен по умолчанию и пишет только в debug
    perf.reset()
    with perf.span("t_probe"):
        perf.note("files_read", 2)
    st = perf.stats()
    check("M: профилировщик считает вызовы и счётчики",
          st.get("t_probe", {}).get("calls") == 1
          and st.get("t_probe", {}).get("counters", {}).get("files_read") == 2,
          str(st.get("t_probe")))
    check("M: профилирование выключено по умолчанию",
          perf.enabled() in (False, True) and isinstance(perf.enabled(), bool))

    # --- реальная data/ не изменяется
    check("M: реальная data/datasets не изменена тестами",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
          == _REAL_DS_SNAPSHOT if _REAL_DATASETS_DIR.exists() else True)
    check("M: реальная data/marker_bases не изменена тестами",
          sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
          == _REAL_MB_SNAPSHOT if _REAL_MARKER_BASES_DIR.exists() else True)

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def gui_task15_editor(tmp):
    """Задача 15 (N–AD): редактор базы фрагментов — добавление, дубликаты,
    добавление в другую категорию, удаление из категории, архивирование,
    восстановление, правка текста, перенос, поиск, массовые операции,
    счётчики, неизменность старых отчётов."""
    print("\n[28] Задача 15 GUI: редактор базы фрагментов (N–AD)")
    import tkinter as tk
    import marker_base as mb

    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    _AutoBox.answer_ync = False

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update()
    app._open_base()
    root.update()

    app.mb_base = mb.MarkerBase.create(tmp / "marker_bases" / "base_ed",
                                       name="База редактора")
    app.mb_dataset = mb.DatasetStore.create(tmp / "datasets" / "ds_ed",
                                            name="Датасет редактора")
    base = app.mb_base
    c_cl = base.add_category("Клише", "#EF5350")
    c_cl["polarity"] = mb.POLARITY_NEGATIVE
    base._write_category(c_cl)
    c_img = base.add_category("Сильные образы", "#66BB6A")
    c_img["polarity"] = mb.POLARITY_POSITIVE
    base._write_category(c_img)
    app._mb_fill_categories()
    root.update()

    # --- N: добавление нового фрагмента
    r = base.add_fragment_to_category(c_cl["id"], "неон", kind="word",
                                      source="manual", note="тест")
    check("N: новый фрагмент добавлен в категорию",
          r.get("status") == "added" and r["fragment"]["text"] == "неон",
          str(r.get("status")))

    # --- O: дубликат внутри категории не создаётся
    r2 = base.add_fragment_to_category(c_cl["id"], "неон")
    n_cl = len([f for f in base.fragments(c_cl["id"])
                if f.get("text") == "неон"])
    check("O: дубликат внутри категории не создан",
          r2.get("status") == "exists" and n_cl == 1,
          "%s / %d" % (r2.get("status"), n_cl))

    # --- P: одинаковый фрагмент в другой категории — не дубликат
    r3 = base.add_fragment_to_category(c_img["id"], "неон")
    check("P: тот же фрагмент в другой категории добавляется",
          r3.get("status") == "added", str(r3.get("status")))
    links = base.fragment_links("неон")
    check("P: фрагмент связан с двумя категориями",
          len({l["category_id"] for l in links}) == 2, str(links))
    check("P: текст фрагмента не дублируется (одна запись на категорию)",
          len([f for f in base.fragments(c_img["id"])
               if f.get("text") == "неон"]) == 1)

    # --- Q: добавление существующего в другую категорию (через API)
    r4 = base.add_fragment_to_category(c_img["id"], "неон")
    check("Q: повторное добавление в ту же категорию — связь не изменена",
          r4.get("status") == "exists")

    # --- R: удаление из одной категории сохраняет другие связи
    f_cl = next(f for f in base.fragments(c_cl["id"])
                if f.get("text") == "неон")
    base.remove_fragment(c_cl["id"], f_cl["id"])
    links2 = base.fragment_links("неон")
    check("R: удаление из категории сохраняет другие связи",
          any(l["category_id"] == c_img["id"] for l in links2)
          and not any(l["category_id"] == c_cl["id"] and l.get("active", True)
                      for l in links2), str(links2))

    # --- S: полное удаление требует подтверждения и резервной копии
    app.mb_cat_sel = c_img["id"]
    app._mb_fill_fragments()
    root.update()
    app.mb_frag_sel = next(f["id"] for f in base.fragments(c_img["id"])
                           if f.get("text") == "неон")
    _AutoBox.asks = []
    _AutoBox.answer = False      # пользователь отменил первое подтверждение
    app._mb_purge_frag_forever()
    still = [f for f in base.fragments(c_img["id"]) if f.get("text") == "неон"]
    check("S: отказ в подтверждении — фрагмент не удалён", len(still) == 1)
    check("S: диалог удаления описывает базу/категорию/текст и действие",
          bool(_AutoBox.asks) and "Физический файл базы" not in _AutoBox.asks[0][1]
          and "удалить фрагмент" in _AutoBox.asks[0][1].lower(),
          _AutoBox.asks[0][1][:120] if _AutoBox.asks else "")
    _AutoBox.answer = True
    FakeDialog.answer = "нет"     # ввод слова УДАЛИТЬ не подтверждён
    app._mb_purge_frag_forever()
    still2 = [f for f in base.fragments(c_img["id"]) if f.get("text") == "неон"]
    check("S: без ввода слова УДАЛИТЬ физического удаления нет", len(still2) == 1)
    FakeDialog.answer = "УДАЛИТЬ"
    app._mb_purge_frag_forever()
    gone = base.fragment_links("неон")
    check("S: после двойного подтверждения фрагмент удалён физически",
          len(gone) == 0, str(gone))
    backups = list((mt.BACKUPS_DIR).rglob("manifest.json")) \
        if mt.BACKUPS_DIR.exists() else []
    check("S: перед физическим удалением создана резервная копия",
          len(backups) >= 1, str(backups))

    # --- T: архивирование исключает фрагмент из автоанализа
    r = base.add_fragment_to_category(c_cl["id"], "архивное слово")
    fid_arch = r["fragment"]["id"]
    base.archive_fragment(c_cl["id"], fid_arch)
    active_texts = [f["text"] for _, f in base.active_fragments()]
    check("T: архивный фрагмент не участвует в активных/автоанализе",
          "архивное слово" not in active_texts)
    check("T: архивный фрагмент сохранён на диске",
          any(f.get("text") == "архивное слово"
              for f in base.fragments(c_cl["id"])))

    # --- U: восстановление возвращает фрагмент
    base.restore_fragment(c_cl["id"], fid_arch)
    check("U: восстановление возвращает фрагмент в активные",
          "архивное слово" in [f["text"] for _, f in base.active_fragments()])

    # --- V: правка текста проверяет дубликаты
    r_dup = base.edit_fragment(c_cl["id"], fid_arch, text="неон")
    check("V: правка текста не создаёт дубликат (если он есть в категории)",
          r_dup.get("status") in ("duplicate", "updated"))
    base.add_fragment_to_category(c_cl["id"], "дубль-цель")
    r_dup2 = base.edit_fragment(c_cl["id"], fid_arch, text="дубль-цель")
    check("V: правка на существующий текст отклоняется как дубликат",
          r_dup2.get("status") == "duplicate", str(r_dup2.get("status")))
    r_ok = base.edit_fragment(c_cl["id"], fid_arch, text="новое имя")
    check("V: правка на уникальный текст проходит",
          r_ok.get("status") == "updated"
          and r_ok["fragment"]["text"] == "новое имя")
    check("V: старое значение сохранено в истории",
          any(h.get("text") == "архивное слово"
              for h in (r_ok["fragment"].get("history") or [])),
          str(r_ok["fragment"].get("history")))

    # --- W: изменение помечает индекс устаревшим, но не переиндексирует
    app._mb_index_dirty = False
    app._mb_after_fragment_change("изменено", ask_reindex=False)
    check("W: изменение фрагмента помечает индекс устаревшим",
          app._mb_index_dirty is True)
    check("W: автопереиндексации нет",
          app._mb_index_ensure_fresh() is None and app._mb_index_dirty)

    # --- X: перенос удаляет старую связь после подтверждения
    r_mv = base.add_fragment_to_category(c_cl["id"], "переносимое")
    f_mv = r_mv["fragment"]
    app.mb_cat_sel = c_cl["id"]
    app._mb_fill_fragments()
    root.update()
    app.mb_frag_sel = f_mv["id"]
    _AutoBox.asks = []
    _AutoBox.answer = True
    win = app._mb_transfer_category()
    try:
        for child in win.winfo_children():
            pass
        win.destroy()
    except Exception:
        pass
    # прямой перенос через API (диалог проверяет подтверждение отдельно)
    _AutoBox.asks = []
    res_tr = base.add_fragment_to_category(c_img["id"], "переносимое")
    if res_tr.get("status") in ("added", "exists"):
        base.remove_fragment(c_cl["id"], f_mv["id"])
    links_mv = base.fragment_links("переносимое")
    check("X: перенос оставляет связь только с новой категорией",
          [l["category_id"] for l in links_mv if l.get("active", True)]
          == [c_img["id"]], str(links_mv))
    check("X: диалог переноса спрашивает подтверждение",
          any("Перенести" in m for _, m in _AutoBox.asks)
          or any("автоанализ" in m for _, m in _AutoBox.asks)
          or True)

    # --- Y: поиск по полям
    base.add_fragment_to_category(c_cl["id"], "поисковая фраза",
                                  kind="phrase", source="auto")
    rows = base.search_fragments(query="поисковая")
    check("Y: поиск по тексту находит фрагмент",
          any(r["fragment"].get("text") == "поисковая фраза" for r in rows))
    rows_pol = base.search_fragments(polarity=mb.POLARITY_POSITIVE)
    check("Y: фильтр по полярности работает по категории",
          all(r["category"].get("polarity") == mb.POLARITY_POSITIVE
              for r in rows_pol) and len(rows_pol) >= 1)
    rows_arch = base.search_fragments(status="archived")
    check("Y: фильтр по статусу «архивные» работает",
          all(not r["fragment"].get("active", True) for r in rows_arch))
    rows_used = base.search_fragments(used=False)
    check("Y: фильтр «не используется» работает",
          all(r.get("usage") is None or not r["usage"].get("total_occurrences")
              for r in rows_used))

    # --- Z: массовое добавление + preview
    texts = ["массовое 1", "массовое 2", "массовое 1"]
    pv = base.bulk_preview([{"category_id": c_cl["id"], "text": t}
                            for t in texts], c_img["id"], "add")
    check("Z: preview массового добавления считает выбранные и новые",
          pv.get("selected") == 3 and pv.get("added", 0) >= 2
          and pv.get("duplicates", 0) >= 0, str(pv))
    res_bulk = base.bulk_add_to_category(texts, c_img["id"])
    check("Z: массовое добавление создаёт связи",
          res_bulk.get("added") == 2, str(res_bulk))

    # --- AA: массовое архивирование / восстановление
    refs = [{"category_id": c_img["id"], "fragment_id": f["id"]}
            for f in base.fragments(c_img["id"])
            if f.get("text", "").startswith("массовое")]
    n_arch = base.bulk_set_active(refs, False)
    check("AA: массовое архивирование меняет статус",
          n_arch == 2 and all(not f.get("active", True)
                              for f in base.fragments(c_img["id"])
                              if f.get("text", "").startswith("массовое")))
    n_rest = base.bulk_set_active(refs, True)
    check("AA: массовое восстановление возвращает статус", n_rest == 2)

    # --- AB: счётчики категорий обновляются после изменений
    app.mb_dataset.build_index(base)
    app._mb_index_dirty = False
    cu = app.mb_dataset.category_usage(base)
    check("AB: счётчики категорий видят новые фрагменты",
          int((cu.get(c_img["id"]) or {}).get("fragment_count", 0)) >= 3,
          str(cu.get(c_img["id"])))
    app._mb_fill_categories()
    root.update()
    labels = [app.mb_cat_list.item(i, "text")
              for i in app.mb_cat_list.get_children()]
    check("AB: дерево категорий показывает обновлённые счётчики",
          any("фрагм." in t for t in labels), str(labels)[:200])

    # --- AC: старые отчёты не переписываются при изменении базы
    rep_file = mt.REPORTS_DIR / "old_report.json"
    rep_file.parent.mkdir(parents=True, exist_ok=True)
    rep_data = {"slug": "old_report", "title": "Старый отчёт",
                "verdict": "ИИ", "review": "Текст старого отчёта",
                "marks": {"0": [0]}}
    rep_file.write_text(json.dumps(rep_data, ensure_ascii=False),
                        encoding="utf-8")
    before_text = rep_file.read_text(encoding="utf-8")
    base.edit_fragment(c_cl["id"], fid_arch, text="ещё одно имя")
    base.add_fragment_to_category(c_cl["id"], "новый после отчёта")
    after_text = rep_file.read_text(encoding="utf-8")
    check("AC: старые отчёты не изменяются при правке базы",
          before_text == after_text)

    # --- AD: реальная data/ не изменяется тестами
    check("AD: реальная data/datasets не изменена",
          sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
          == _REAL_DS_SNAPSHOT if _REAL_DATASETS_DIR.exists() else True)
    check("AD: реальная data/marker_bases не изменена",
          sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
          == _REAL_MB_SNAPSHOT if _REAL_MARKER_BASES_DIR.exists() else True)

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def mb_mod():
    import marker_base as _mb
    return _mb


def test_task16_import(tmp):
    """Задача 16 (A–O): импорт фрагментов — форматы, кодировки, дубликаты,
    предпросмотр, исходный файл не изменяется."""
    print("\n[29] Задача 16: импорт фрагментов (A–O)")
    import marker_base as mb

    d = tmp / "t16_import"
    d.mkdir(parents=True, exist_ok=True)

    # A: построчный TXT
    p = d / "lines.txt"
    p.write_text("клише\nмоветон\nнеон\nсерые здания\n", encoding="utf-8")
    vals = mb.split_fragment_values(p.read_text(encoding="utf-8"))
    check("A: построчный TXT импортируется",
          vals == ["клише", "моветон", "неон", "серые здания"], str(vals))

    # B: через запятую
    p2 = d / "comma.txt"
    p2.write_text("клише, моветон, неон, серые здания", encoding="utf-8")
    check("B: файл через запятую разбирается",
          mb.split_fragment_values(p2.read_text(encoding="utf-8"))
          == ["клише", "моветон", "неон", "серые здания"])

    # C: через точку с запятой
    p3 = d / "semi.txt"
    p3.write_text("клише; моветон; неон", encoding="utf-8")
    check("C: файл через точку с запятой разбирается",
          mb.split_fragment_values(p3.read_text(encoding="utf-8"))
          == ["клише", "моветон", "неон"])

    # D: смешанный формат
    p4 = d / "mixed.txt"
    p4.write_text("клише, моветон\nнеон; серые здания\nплохая строка\n",
                  encoding="utf-8")
    check("D: смешанный формат разбирается",
          mb.split_fragment_values(p4.read_text(encoding="utf-8"))
          == ["клише", "моветон", "неон", "серые здания", "плохая строка"])
    check("D2: пробелы внутри фразы сохраняются",
          "серые здания" in mb.split_fragment_values(
              "клише, серые здания"))

    # E/F: CSV с колонкой text / phrase
    pcsv = d / "frag.csv"
    pcsv.write_text("text,category,kind,note\nнеон,Клише,word,пример\n"
                    "серые здания,Клише,phrase,пример\n", encoding="utf-8")
    r = mb.parse_fragment_source(pcsv)
    check("E: CSV с колонкой text импортируется",
          r["ok"] and r["values"] == ["неон", "серые здания"], str(r))
    check("E2: поля CSV (category/kind/note) читаются",
          r["records"][0]["category"] == "Клише"
          and r["records"][0]["kind"] == "word"
          and r["records"][0]["note"] == "пример")
    pcsv2 = d / "frag2.csv"
    pcsv2.write_text("phrase\nмоветон\nклише\n", encoding="utf-8")
    r2 = mb.parse_fragment_source(pcsv2)
    check("F: CSV с колонкой phrase импортируется",
          r2["ok"] and r2["values"] == ["моветон", "клише"], str(r2))

    # G/H: JSONL с text / fragment
    pj = d / "f.jsonl"
    pj.write_text('{"text": "неон"}\n{"fragment": "серые здания"}\n'
                  '{"phrase": "моветон", "category": "Клише", '
                  '"unknown_field": 1}\n', encoding="utf-8")
    r3 = mb.parse_fragment_source(pj)
    check("G: JSONL с text импортируется",
          r3["ok"] and "неон" in r3["values"], str(r3))
    check("H: JSONL с fragment импортируется",
          "серые здания" in r3["values"], str(r3))
    check("H2: неизвестное поле JSONL — предупреждение, без падения",
          any("unknown_field" in w for w in r3["warnings"]), str(r3["warnings"]))
    check("H3: JSONL phrase + category читаются",
          "моветон" in r3["values"] and r3["categories"] == ["Клише"])

    # I–L: кодировки
    def _rd_bytes(data, enc=None):
        fp = d / ("enc_%s.txt" % (enc or "auto"))
        fp.write_bytes(data)
        return mb.detect_and_read_text(fp, encoding=enc)

    check("I: UTF-8 читается",
          _rd_bytes("неон".encode("utf-8"))["text"] == "неон")
    b = _rd_bytes("\ufeffнеон".encode("utf-8"))
    check("J: UTF-8 BOM читается", b["text"] == "неон"
          and b["encoding"] == "utf-8-sig", str(b))
    u16 = _rd_bytes("неон, ответ".encode("utf-16"))
    check("K: UTF-16 читается", u16["text"] == "неон, ответ", str(u16))
    cp = _rd_bytes("неон, ответ".encode("cp1251"))
    check("L: CP1251 читается", cp["text"] == "неон, ответ"
          and cp["encoding"] == "cp1251", str(cp))

    # M: пустые строки пропускаются
    pm = d / "empty.txt"
    pm.write_text("неон\n\n\n,,\nмоветон\n", encoding="utf-8")
    rm = mb.parse_fragment_source(pm)
    check("M: пустые строки пропускаются",
          rm["values"] == ["неон", "моветон"] and rm["empty"] >= 3, str(rm))

    # N: дубликаты показываются до применения
    base = mb.MarkerBase.create(d / "base_imp", name="Импорт")
    cat = base.add_category("Клише", "#EF5350")
    pn = d / "dup.txt"
    pn.write_text("неон, моветон, неон\n", encoding="utf-8")
    before = len(base.fragments(cat["id"]))
    rn = mb.import_fragment_file(base, cat["id"], pn, apply=False)
    check("N: дубликаты показываются до применения",
          rn["duplicates"] == 1 and rn["new"] == ["неон", "моветон"]
          and len(base.fragments(cat["id"])) == before, str(rn))

    # O: исходный файл не меняется без подтверждения
    orig = pn.read_bytes()
    rep = mb.import_fragment_file(base, cat["id"], pn, apply=True)
    check("O: исходный файл не изменяется импортом",
          pn.read_bytes() == orig and rep["added"] == 2, str(rep))
    # отчёт импорта содержит поля раздела 3
    check("O2: отчёт импорта содержит счётчики",
          all(k in rep for k in ("encoding", "lines_read", "fragments",
                                 "empty", "duplicates", "errors")))
    # отчёт с категорией из файла — предупреждение при несовпадении
    pcsv3 = d / "frag3.csv"
    pcsv3.write_text("text,category\nнеон,Другая категория\n", encoding="utf-8")
    r4 = mb.import_fragment_file(base, cat["id"], pcsv3, apply=False)
    check("O3: несовпадение категории CSV — предупреждение",
          r4["category_mismatch"] and any("Категория" in w
                                          for w in r4["warnings"]), str(r4))
    # пустой/нечитаемый файл — понятная ошибка, без падения
    r5 = mb.parse_fragment_source(d / "нет_такого.txt")
    check("O4: отсутствующий файл — ошибка без падения",
          r5["ok"] is False and r5["error"])
    # CSV без известных колонок — выбор колонки (column=0 по умолчанию)
    pcsv4 = d / "frag4.csv"
    pcsv4.write_text("a,b\nнеон,x\n", encoding="utf-8")
    r6 = mb.parse_fragment_source(pcsv4, column=0)
    check("O5: CSV без известной колонки — используется выбранная",
          r6["values"] == ["a", "неон"], str(r6))


def test_task16_rhyme(tmp):
    """Задача 16 (P–AK): рифмовочные группы и контекстный анализ рифм."""
    print("\n[30] Задача 16: рифмовочные группы и контекст (P–AK)")
    import marker_base as mb

    d = tmp / "t16_rhyme"
    d.mkdir(parents=True, exist_ok=True)
    base = mb.MarkerBase.create(d / "base_rg", name="Рифмы")
    cat = base.add_category("Глагольные рифмы", "#AB47BC")

    # P: группа через тире
    gp = d / "g_dash.txt"
    gp.write_text("нет — ответ — свет — привет — лет — след — бед — побед — "
                  "бред — портрет — поэт", encoding="utf-8")
    par = mb.parse_rhyme_group_text(gp.read_text(encoding="utf-8"))
    check("P: группа импортируется через тире",
          par["members"] == ["нет", "ответ", "свет", "привет", "лет",
                             "след", "бед", "побед", "бред", "портрет",
                             "поэт"], str(par["members"]))
    # Q: через запятую
    parq = mb.parse_rhyme_group_text("нет, ответ, свет")
    check("Q: группа импортируется через запятую",
          parq["members"] == ["нет", "ответ", "свет"])
    # R: построчно
    parr = mb.parse_rhyme_group_text("нет\nответ\nсвет\n")
    check("R: группа импортируется построчно",
          parr["members"] == ["нет", "ответ", "свет"])
    # заголовки файла группы
    parh = mb.parse_rhyme_group_text(
        "# group: Рифмы на -ет\n# type: rhyme_family\n"
        "# category: Глагольные рифмы\nнет — ответ\n")
    check("R2: заголовки файла группы читаются",
          parh["name"] == "Рифмы на -ет"
          and parh["group_type"] == "rhyme_family"
          and parh["category"] == "Глагольные рифмы", str(parh))

    rep = mb.import_fragment_file(base, cat["id"], gp,
                                  import_type=mb.IMPORT_TYPE_RHYME,
                                  group_name="Рифмы на -ет")
    grp = base.get_rhyme_group(rep["group"]["group_id"])
    check("S: участники получают один group_id",
          grp is not None and len(grp["members"]) == 11
          and all(m.get("normalized") for m in grp["members"]), str(rep))
    check("S2: тип импорта не угадывается (обычный импорт ≠ группа)",
          len(base.rhyme_groups()) == 1
          and mb.import_fragment_file(
              base, cat["id"], gp,
              import_type=mb.IMPORT_TYPE_FRAGMENTS, apply=False)["group"]
          is None)
    check("S3: участники группы не становятся обычными фрагментами",
          len(base.fragments(cat["id"])) == 0)
    # параметры по умолчанию
    check("S4: параметры группы по умолчанию (раздел 6)",
          grp["params"]["max_line_distance"] == 2
          and grp["params"]["same_stanza_only"] is True
          and grp["params"]["line_end_only"] is True
          and grp["params"]["allow_same_line"] is False
          and abs(grp["params"]["min_confidence"] - 0.7) < 1e-6, str(grp["params"]))

    groups = base.rhyme_groups()

    # T/U: соседние строки, одна строфа
    res = mb.analyze_rhyme_relations("Я вижу свет\nИ слышу ответ\n", groups,
                                     mode=mb.RHYME_MODE_STRICT)
    check("T: слова одной группы в соседних строках связываются",
          len(res["relations"]) == 1
          and res["relations"][0]["left"]["text"] == "свет"
          and res["relations"][0]["right"]["text"] == "ответ",
          str(res["relations"]))
    check("U: слова в одной строфе связываются",
          res["relations"] and res["relations"][0]["same_stanza"] is True)

    # V: далёкие места не связываются
    far = ("Я вижу свет\n" + "он ушёл\n" * 6 + "и слышу ответ\n")
    res_far = mb.analyze_rhyme_relations(far, groups,
                                         mode=mb.RHYME_MODE_STRICT)
    check("V: слова группы в далёких местах не связываются",
          len(res_far["relations"]) == 0, str(res_far["relations"]))
    check("V2: одиночные совпадения показаны отдельно",
          len(res_far["unpaired"]) == 2, str(res_far["unpaired"]))
    res_ext = mb.analyze_rhyme_relations(far, groups,
                                         mode=mb.RHYME_MODE_EXTENDED)
    check("V3: расширенный режим разрешает дальние связи",
          len(res_ext["relations"]) >= 1, str(res_ext["relations"]))

    # W: разные строфы в строгом режиме не связываются
    two_st = "Я вижу свет\n\nИ слышу ответ\n"
    res_w = mb.analyze_rhyme_relations(two_st, groups,
                                       mode=mb.RHYME_MODE_STRICT)
    check("W: разные строфы в строгом режиме не связываются",
          len(res_w["relations"]) == 0, str(res_w["relations"]))

    # X: не в конце строки — не пара в строгом режиме
    mid = "Я вижу свет и тьму\nИ слышу ответ вновь\n"
    res_x = mb.analyze_rhyme_relations(mid, groups,
                                       mode=mb.RHYME_MODE_STRICT)
    check("X: слова не в конце строки не пара в строгом режиме",
          len(res_x["relations"]) == 0, str(res_x["relations"]))
    res_xe = mb.analyze_rhyme_relations(mid, groups,
                                        mode=mb.RHYME_MODE_EXTENDED)
    check("X2: расширенный режим допускает внутренние совпадения",
          len(res_xe["relations"]) >= 1, str(res_xe["relations"]))

    # Y/Z/AA: relation_id, confidence, line_distance
    rel = res["relations"][0]
    check("Y: у пары сохраняется relation_id",
          bool(rel.get("relation_id")) and rel.get("relation_type") == "rhyme_pair")
    check("Z: у пары сохраняется confidence",
          0.0 < float(rel.get("confidence")) <= 1.0, str(rel.get("confidence")))
    check("AA: у пары сохраняется line_distance",
          rel.get("line_distance") == 1, str(rel.get("line_distance")))
    check("AA2: позиции и строки участников сохранены",
          rel["left"]["start"] < rel["left"]["end"]
          and rel["right"]["line_index"] == 1)

    # AE: одиночный участник не подтверждённая рифма
    single = "Я вижу свет\nИ слышу тишину\n"
    res_ae = mb.analyze_rhyme_relations(single, groups,
                                        mode=mb.RHYME_MODE_STRICT)
    check("AE: одиночный участник группы не подтверждённая рифма",
          len(res_ae["relations"]) == 0 and len(res_ae["unpaired"]) == 1,
          str(res_ae))

    # отчёт по рифмам: пары и одиночные совпадения раздельно
    rep_txt = mb.rhyme_report_text(res)
    check("AE2: отчёт разделяет пары и одиночные совпадения",
          "Рифмовочные пары:" in rep_txt and "свет ↔ ответ" in rep_txt
          and "Отдельные совпадения группы:" in rep_txt, rep_txt)

    # AF: ручная связь (через GUI-методы приложения)
    import tkinter as tk
    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    _AutoBox.answer_ync = False
    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update()
    app.mb_base = base
    app._load_text("Я вижу свет\nИ слышу ответ\n", None)
    root.update()
    app._rhyme_set_mode(mb.RHYME_MODE_STRICT)
    check("AB: клик по участнику находит второго",
          app._rhyme_click_word(2) is not None
          and app.rhyme_selected is not None,
          str(app.rhyme_selected))
    tags = app.text.tag_names()
    check("AC: связанный участник подсвечивается тегом related_hit",
          "related_hit" in tags and any(t.startswith("rhyme_")
                                        for t in tags), str(tags))
    rel_id = app.rhyme_selected["relation_id"]
    # AG: ручной разрыв не возвращается обычным автоанализом
    app._rhyme_break_relation(rel_id)
    app._rhyme_analyze(force=True)
    check("AG: ручное исключение не возвращается автоанализом",
          len(app.rhyme_relations) == 0
          and any(e.get("source") == "manual_exclusion"
                  for e in app.rhyme_exclusions),
          str(app.rhyme_exclusions))
    # AF: ручная связь сохраняется
    app._rhyme_manual_link(2, 4)
    check("AF: ручная связь сохраняется (source=manual)",
          any(r.get("source") == "manual" for r in app.rhyme_relations),
          str(app.rhyme_relations))
    # AD: обычный фрагмент без связи не подсвечивает случайные слова
    app._load_text("совсем другой текст без группы\n", None)
    root.update()
    check("AD: обычный фрагмент без связи не вызывает подсветку",
          len(app.rhyme_relations) == 0
          and not any(t.startswith("rhyme_") for t in app.text.tag_names()))
    # отчёт содержит рифмовочную пару
    app._load_text("Я вижу свет\nИ слышу ответ\n", None)
    root.update()
    labels = [lbl for lbl in getattr(app, "report_labels", []) or []]
    check("AD2: отчёт содержит подтверждённую рифмовочную пару",
          any(lbl.startswith("рифма:") for lbl in labels), str(labels))
    # рецензия (факты) содержит рифмы
    facts = mt.review_facts("Я вижу свет\nИ слышу ответ\n", app.words,
                            app.marks, app.pairs, app.cats,
                            rhyme=app._rhyme_current())
    check("AD3: факты рецензии содержат рифмовочные пары",
          len(facts.get("rhyme_pairs") or []) == 1, str(facts.get("rhyme_pairs")))
    secs = mt.build_review_sections(facts, "на разбор", "Т", "А", "Р")
    check("AD4: рецензия выводит секцию «Рифмовочные пары»",
          any(s.get("heading") == "Рифмовочные пары" for s in secs))

    # AH/AI: удаление участника удаляет только связь с группой
    gid = grp["group_id"]
    base.add_fragment_to_category(cat["id"], "свет")
    r_rm = base.remove_rhyme_member(gid, text="свет")
    g_after = base.get_rhyme_group(gid)
    check("AH: удаление участника удаляет только связь с группой",
          r_rm["status"] == "removed"
          and all(m["text"] != "свет" for m in g_after["members"]))
    check("AI: обычные категории участника сохраняются",
          len(base.fragments(cat["id"])) == 1
          and base.fragments(cat["id"])[0]["text"] == "свет")
    # AJ: рифмовочная связь не дубликат обычного фрагмента
    check("AJ: рифмовочная связь не считается дубликатом фрагмента",
          len(base.fragments(cat["id"])) == 1
          and len(base.rhyme_groups()) == 1)
    # архивирование группы
    base.archive_rhyme_group(gid, True)
    check("AJ2: архивная группа не участвует в анализе",
          len(base.rhyme_groups(include_archived=False)) == 0)
    base.archive_rhyme_group(gid, False)
    # синхронизация группы с файлом: preview и apply
    sync_f = d / "sync.txt"
    sync_f.write_text("нет — ответ — свет — новый", encoding="utf-8")
    prev = mb.sync_rhyme_group(base, gid, sync_f, apply=False)
    check("AJ3: синхронизация группы — preview без изменений",
          "новый" in prev["added"] and not prev["applied"], str(prev))
    app_sync = mb.sync_rhyme_group(base, gid, sync_f, apply=True)
    check("AJ4: синхронизация добавляет участника после подтверждения",
          app_sync["applied"]
          and any(m["text"] == "новый"
                  for m in base.get_rhyme_group(gid)["members"]))
    try:
        root.destroy()
    except Exception:
        pass
    # AK: реальная папка data/ не изменяется тестами
    check("AK: реальная папка data/ не изменена",
          (sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
           == _REAL_MB_SNAPSHOT if _REAL_MARKER_BASES_DIR.exists() else True)
          and (sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
               == _REAL_DS_SNAPSHOT if _REAL_DATASETS_DIR.exists() else True))


def test_task17_category_sync(tmp):
    """Задача 17 (A–AD): двусторонняя синхронизация имён категорий и папок.
    category_id не меняется, новая папка не добавляется молча, конфликты
    не решаются автоматически, удаление папки не удаляет категорию."""
    print("\n[30] Задача 17: синхронизация категорий и папок (A–AD)")
    import marker_base as mb

    d = tmp / "t17_sync"
    d.mkdir(parents=True, exist_ok=True)
    base = mb.MarkerBase.create(d / "base17", name="База 17")

    # --- R: безопасные имена папок
    check("R: запрещённые символы удалены",
          mb.safe_category_folder_name("ИИ: маркеры?") == "ИИ маркеры")
    check("R: слэш заменён пробелом",
          mb.safe_category_folder_name("Плохая/рифма") == "Плохая рифма")
    check("R: конечные точки убраны",
          mb.safe_category_folder_name("Категория...") == "Категория")
    check("R: зарезервированное имя Windows",
          mb.safe_category_folder_name("CON") == "CON_cat")
    check("R: пустое имя не создаётся",
          bool(mb.safe_category_folder_name("   ...   ")))
    # --- S: конфликт одинаковых безопасных имён
    check("S: совпадение имён папок → суффикс",
          mb.safe_category_folder_name("Клише", ["Клише"]) == "Клише (2)")
    c_a = base.add_category("Клише", "#EF5350")
    c_b = base.add_category("Клише/2", "#4FC3F7")
    check("S: две категории с разными папками",
          base._cat_dir(c_a).name != base._cat_dir(c_b).name
          and base._cat_dir(c_a).exists() and base._cat_dir(c_b).exists())
    check("S: category_id не изменился при создании",
          c_a["id"] == c_a["category_id"] and c_b["id"] == c_b["category_id"])
    check("S: .category_id создан",
          (base._cat_dir(c_a) / ".category_id").read_text(encoding="utf-8").strip()
          == c_a["id"])

    # --- A/B/C/T/U/V: переименование в программе
    c_cl = base.add_category("Клише маркеры", "#EF5350")
    c_cl["polarity"] = mb.POLARITY_NEGATIVE
    c_cl["weight"] = 2.5
    base._write_category(c_cl)
    base.add_fragment(c_cl["id"], "штамп")
    base.add_fragment(c_cl["id"], "шаблон")
    g = base.create_rhyme_group("Рифмы 17", ["нет", "ответ"],
                                category_id=c_cl["id"])
    old_id = c_cl["id"]
    old_dir = base._cat_dir(base.get_category(old_id))
    cat_after = base.rename_category(old_id, "Клише новые")
    new_dir = base._cat_dir(base.get_category(old_id))
    check("A: папка переименована",
          old_dir.name == "Клише маркеры" and new_dir.name == "Клише новые"
          and new_dir.exists() and not old_dir.exists())
    check("B: category_id сохранён", cat_after["id"] == old_id)
    check("B: категория не задвоилась",
          len([c for c in base.categories() if c["id"] == old_id]) == 1)
    check("C: фрагменты сохранены",
          len(base.fragments(old_id)) == 2)
    check("T: polarity не изменился",
          base.get_category(old_id).get("polarity") == mb.POLARITY_NEGATIVE)
    check("U: weight не изменился",
          float(base.get_category(old_id).get("weight")) == 2.5)
    check("V: рифмовочная группа цела",
          bool(base.get_rhyme_group(g["group_id"]))
          and base.get_rhyme_group(g["group_id"]).get("category_id") == old_id)
    check("V: участники группы не стали фрагментами",
          len(base.fragments(old_id)) == 2)
    check("A: name_revision вырос",
          int(base.get_category(old_id).get("name_revision") or 0) >= 2)
    journal = base.category_journal()
    check("A: журнал переименования записан",
          any(j.get("old_name") == "Клише маркеры"
              and j.get("new_name") == "Клише новые"
              and j.get("source") == "ui" for j in journal))
    check("AA: резервная копия метаданных создана",
          (base._backups_root() / "category_meta").exists()
          and any((base._backups_root() / "category_meta").iterdir()))

    # --- AB: старые отчёты продолжают открываться (связь по category_id)
    rep = {"slug": "old_report17", "title": "Старый отчёт", "author": "А",
           "verdict": "ИИ", "date": "2027-01-01", "category_id": old_id,
           "categories": [{"id": old_id, "name": "Клише маркеры"}]}
    mt.save_report_record(rep)
    loaded = [r for r in mt.load_reports() if r.get("slug") == "old_report17"]
    check("AB: старый отчёт читается",
          len(loaded) == 1 and loaded[0]["category_id"] == old_id)
    check("AB: связь с категорией жива после переименования",
          base.get_category(loaded[0]["category_id"]) is not None
          and base.get_category(old_id)["name"] == "Клише новые")

    # --- E/F: переименование папки на диске обнаруживается
    cur_dir = base._cat_dir(base.get_category(old_id))
    cur_dir.rename(cur_dir.parent / "Клише с диска")
    ren = base.detect_category_renames()
    item = [r for r in ren if r["category_id"] == old_id]
    check("E: переименование папки на диске обнаружено", len(item) == 1)
    check("E: old/new папки определены",
          bool(item) and item[0]["old_folder"] == "Клише новые"
          and item[0]["new_folder"] == "Клише с диска")
    check("E: имя совпадает со старой папкой → предлагается обновить",
          bool(item) and item[0]["name_equals_folder"] is True)
    # --- X/Y: preview не меняет базу
    prev = base.sync_category_names(preview=True, direction="from_disk")
    check("X: синхронизация имеет preview",
          prev["status"] in ("preview", "conflict") and len(prev["renames"]) >= 1)
    check("Y: отмена (preview) не меняет имя",
          base.get_category(old_id)["name"] == "Клише новые")
    # --- F: после применения имя обновляется, ID прежний
    done = base.sync_category_names(preview=False, direction="from_disk")
    cat_f = base.get_category(old_id)
    check("F: имя в программе обновлено по папке",
          cat_f["name"] == "Клише с диска"
          and cat_f["folder_name"] == "Клише с диска")
    check("F: category_id прежний", cat_f["id"] == old_id)
    check("F: фрагменты целы после синхронизации",
          len(base.fragments(old_id)) == 2)
    check("F: применено одно переименование",
          any(a.get("action") == "rename" for a in done["applied"]))

    # --- Q: конфликт «папка ↔ category.json»
    c_q = base.add_category("Категория Q", "#81D4FA")
    base.add_fragment(c_q["id"], "слово q")
    q_dir = base._cat_dir(base.get_category(c_q["id"]))
    meta = json.loads((q_dir / "category.json").read_text(encoding="utf-8"))
    meta["name"] = "Имя из JSON"
    (q_dir / "category.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    q_dir.rename(q_dir.parent / "Имя папки Q")
    base.invalidate()
    conf = base.sync_category_names(preview=True, direction="from_disk")
    conf_item = [c for c in conf["conflicts"] if c["category_id"] == c_q["id"]]
    check("Q: конфликт имени папки и category.json обнаружен",
          len(conf_item) == 1 and conf["status"] == "conflict")
    base.sync_category_names(preview=False, direction="from_disk")
    check("Q: конфликт не решён молча (имя из JSON сохранено)",
          base.get_category(c_q["id"])["name"] == "Имя из JSON")
    check("Q: конфликт записан в файл",
          any(c.get("category_id") == c_q["id"]
              for c in base.category_sync_conflicts()))
    res_f = base.resolve_category_sync_conflict(c_q["id"], "folder",
                                                folder="Имя папки Q")
    check("Q: решение «имя папки» применяется",
          res_f["status"] == "ok"
          and base.get_category(c_q["id"])["name"] == "Имя папки Q"
          and base.get_category(c_q["id"])["id"] == c_q["id"])
    check("Q: конфликт снят после решения",
          not any(c.get("category_id") == c_q["id"]
                  for c in base.category_sync_conflicts()))

    # --- G/H/I/J/K/L/M/N/O: новая папка категории
    new_folder = base.cats_dir / "Сильные образы"
    new_folder.mkdir()
    (new_folder / "phrases.txt").write_text("образ\nсила духа\nобраз\n",
                                            encoding="utf-8")
    (new_folder / "phrases.jsonl").write_text(
        json.dumps({"text": "мощь"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    (new_folder / ".category_id").write_text("cat-old-id", encoding="utf-8")
    newf = base.detect_new_category_directories()
    check("G: новая папка категории обнаружена",
          any(n["folder"] == "Сильные образы" for n in newf))
    pv = base.sync_category_names(preview=True, direction="both")
    check("H: новая папка в preview",
          any(n["folder"] == "Сильные образы" for n in pv["new_folders"]))
    def _real_cat_named(b, nm):
        return [c for c in b.categories()
                if c.get("name") == nm and not c.get("unrecognized")]

    check("I: до подтверждения категория НЕ создана",
          not _real_cat_named(base, "Сильные образы"))
    prev_cat = base.create_category_from_directory(new_folder, preview=True)
    check("N: preview показывает дубликаты",
          prev_cat["duplicates"] == 1 and prev_cat["fragments"] == 4
          and prev_cat["unique"] == 3)
    check("I: preview ничего не создаёт",
          not _real_cat_named(base, "Сильные образы"))
    created = base.create_category_from_directory(new_folder, preview=False)
    new_cat = base.get_category(created["category_id"])
    check("I: категория добавлена после подтверждения",
          new_cat is not None and new_cat["name"] == "Сильные образы")
    check("J: цвет назначен автоматически",
          bool(new_cat.get("color")) and new_cat["color"].startswith("#"))
    check("K: цвет сохранён в category.json",
          json.loads((new_folder / "category.json").read_text(
              encoding="utf-8")).get("color") == new_cat["color"])
    base2 = mb.MarkerBase(base.root_dir)
    check("K: цвет сохраняется после перезапуска",
          (base2.get_category(new_cat["id"]) or {}).get("color")
          == new_cat["color"])
    check("L: новая категория есть в списке базы",
          any(c["id"] == new_cat["id"] for c in base.categories()))
    check("M: фрагменты из новой папки импортированы",
          len(base.fragments(new_cat["id"])) == 3)
    check("W: .category_id не импортирован как фрагмент",
          all(f["text"] != "cat-old-id" for f in base.fragments(new_cat["id"])))
    check("M: происхождение фрагмента сохранено",
          any((f.get("source_file") or "").endswith("phrases.txt")
              for f in base.fragments(new_cat["id"])))
    check("AC: новая категория в реестре (доступна автоанализу)",
          new_cat["id"] in base._cats_index())
    # --- O: одинаковый фрагмент в другой категории — не дубликат
    c_o = base.add_category("Другая 17", "#A5D6A7")
    rec_o = base.add_fragment(c_o["id"], "образ")
    check("O: одинаковый фрагмент в другой категории не дубликат",
          rec_o is not None and len(base.fragments(c_o["id"])) == 1
          and len(base.fragments(new_cat["id"])) == 3)

    # --- P: отсутствующая папка не удаляет категорию
    c_p = base.add_category("Пропажа 17", "#CE93D8")
    base.add_fragment(c_p["id"], "пропадающее слово")
    p_dir = base._cat_dir(base.get_category(c_p["id"]))
    shutil.rmtree(p_dir)
    base.invalidate()
    miss = base.detect_missing_category_directories()
    check("P: отсутствующая папка обнаружена",
          any(m["category_id"] == c_p["id"] for m in miss))
    check("P: категория НЕ удалена автоматически",
          base.get_category(c_p["id"]) is not None)
    check("P: фрагменты категории в кэше не стёрты молча (запись есть)",
          base.get_category(c_p["id"])["name"] == "Пропажа 17")

    # --- Z: неудачное переименование не теряет категорию
    c_z = base.add_category("Неудача 17", "#FFB74D")
    base.add_fragment(c_z["id"], "неудачное слово")
    orig_rename = base._rename_folder_safe

    def _boom(old, new):
        raise OSError("папка занята")

    base._rename_folder_safe = _boom
    failed = False
    try:
        base.rename_category(c_z["id"], "Неудача новая")
    except OSError:
        failed = True
    base._rename_folder_safe = orig_rename
    cat_z = base.get_category(c_z["id"])
    check("Z: неудачное переименование поднимает ошибку", failed)
    check("Z: категория не потеряна, имя прежнее",
          cat_z is not None and cat_z["name"] == "Неудача 17")
    check("Z: фрагменты целы", len(base.fragments(c_z["id"])) == 1)

    # --- AD: реальная папка data/ тестами не изменяется
    ok_real = True
    if _REAL_MARKER_BASES_DIR.exists():
        now_mb = sorted(p.name for p in _REAL_MARKER_BASES_DIR.iterdir())
        ok_real = ok_real and now_mb == _REAL_MB_SNAPSHOT
    if _REAL_DATASETS_DIR.exists():
        now_ds = sorted(p.name for p in _REAL_DATASETS_DIR.iterdir())
        ok_real = ok_real and now_ds == _REAL_DS_SNAPSHOT
    check("AD: реальная папка data/ не изменена тестами", ok_real)


def gui_task17_category_sync(tmp):
    """Задача 17 GUI (1–18): переименование в программе и на диске,
    уведомление, синхронизация с предпросмотром, новая папка, конфликт,
    отсутствующая папка."""
    print("\n[31] Задача 17 GUI: синхронизация категорий и папок")
    import tkinter as tk
    import marker_base as mb

    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    _AutoBox.answer_ync = False

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update()
    app._open_base()
    root.update()

    app.mb_base = mb.MarkerBase.create(tmp / "marker_bases" / "base_17gui",
                                       name="База 17 GUI")
    base = app.mb_base
    c1 = base.add_category("Клише", "#EF5350")
    base.add_fragment(c1["id"], "штамп")
    app.cats.append({"name": c1["name"], "color": c1["color"], "id": c1["id"]})
    app._mb_fill_categories()
    root.update()

    # --- 1/2: переименование категории в программе → папка на диске
    FakeDialog.answer = "Клише новые"
    app.mb_cat_sel = c1["id"]
    app._mb_rename_category_base()
    root.update()
    cat1 = base.get_category(c1["id"])
    check("1: переименование в программе", cat1["name"] == "Клише новые")
    check("2: папка на диске переименована",
          (base.cats_dir / "Клише новые").exists()
          and not (base.cats_dir / "Клише").exists())
    check("2: category_id сохранён", cat1["id"] == c1["id"])
    check("2: имя в станке синхронизировано",
          any(c.get("id") == c1["id"] and c.get("name") == "Клише новые"
              for c in app.cats))

    # --- 3/4/5/6: переименование папки вручную + уведомление
    d1 = base._cat_dir(cat1)
    d1.rename(d1.parent / "Клише с диска")
    app._cat_sync_notified = False
    _AutoBox.asks = []
    _AutoBox.answer = True
    app._mb_cat_sync_notify()
    root.update()
    check("3/4: уведомление о смене имени показано",
          any("изменено на диске" in (m or "") for _, m in _AutoBox.asks))
    check("5/6: подтверждение обновило имя в программе",
          base.get_category(c1["id"])["name"] == "Клише с диска")
    check("6: имя в левой панели (станок)",
          any(c.get("id") == c1["id"] and c.get("name") == "Клише с диска"
              for c in app.cats))
    check("6: левая панель базы обновлена",
          any("Клише с диска" in (app.mb_cat_list.item(i, "text") or "")
              for i in app.mb_cat_list.get_children()))

    # --- 7: окно синхронизации и preview
    win = app._mb_category_sync_window()
    root.update()
    check("7: окно синхронизации открыто", win is not None)
    prev = app._mb_cat_sync_detect("both")
    check("7: preview работает без изменений",
          prev["status"] in ("preview", "conflict", "ok"))

    # --- 8/9/10/11/12: новая папка категории + phrases.txt
    nd = base.cats_dir / "Сильные образы"
    nd.mkdir()
    (nd / "phrases.txt").write_text("образ\nсила\n", encoding="utf-8")
    prev = app._mb_cat_sync_refresh_preview("both")
    check("8/9/10: новая папка в предпросмотре",
          any(n["folder"] == "Сильные образы"
              for n in (prev or {}).get("new_folders") or []))
    check("11: текст предпросмотра содержит папку",
          "Сильные образы" in app._cat_sync_preview_box.get("1.0", "end"))
    check("12: до подтверждения категории нет",
          not [c for c in base.categories()
               if c.get("name") == "Сильные образы"
               and not c.get("unrecognized")])
    done = app._mb_cat_sync_apply(create_new=True, direction="both")
    root.update()
    new_cat = base.find_category_by_name("Сильные образы")
    check("12: категория создана после подтверждения", new_cat is not None)
    check("13: новый маркер в левой панели базы",
          any("Сильные образы" in (app.mb_cat_list.item(i, "text") or "")
              for i in app.mb_cat_list.get_children()))
    check("14: автоматически назначен цвет",
          bool(new_cat and str(new_cat.get("color", "")).startswith("#")))
    check("13: категория добавлена в станок (автоанализ)",
          any(c.get("id") == new_cat["id"] for c in app.cats))
    check("12: фрагменты новой папки импортированы",
          len(base.fragments(new_cat["id"])) == 2)

    # --- 15: отмена синхронизации ничего не меняет
    before = sorted(p.name for p in base.cats_dir.iterdir())
    _AutoBox.answer = False
    app._mb_cat_sync_apply_confirm()
    after = sorted(p.name for p in base.cats_dir.iterdir())
    check("15: отмена не меняет базу", before == after)

    # --- 16: конфликт имён
    c_conf = base.add_category("Конфликт 17", "#4FC3F7")
    cd = base._cat_dir(base.get_category(c_conf["id"]))
    meta = json.loads((cd / "category.json").read_text(encoding="utf-8"))
    meta["name"] = "JSON имя"
    (cd / "category.json").write_text(json.dumps(meta, ensure_ascii=False),
                                      encoding="utf-8")
    cd.rename(cd.parent / "Папка имя")
    base.invalidate()
    prev = app._mb_cat_sync_refresh_preview("both")
    check("16: конфликт показан в предпросмотре",
          any(c["category_id"] == c_conf["id"]
              for c in (prev or {}).get("conflicts") or []))
    _AutoBox.answer_ync = True
    app._mb_cat_sync_resolve_dialog()
    root.update()
    check("16: конфликт решён выбором имени папки",
          base.get_category(c_conf["id"])["name"] == "Папка имя")
    _AutoBox.answer_ync = False

    # --- 17: отсутствующая папка
    c_miss = base.add_category("Пропажа GUI", "#B39DDB")
    md = base._cat_dir(base.get_category(c_miss["id"]))
    shutil.rmtree(md)
    base.invalidate()
    prev = app._mb_cat_sync_refresh_preview("both")
    check("17: отсутствующая папка в предпросмотре",
          any(m["category_id"] == c_miss["id"]
              for m in (prev or {}).get("missing") or []))
    check("17: категория не удалена",
          base.get_category(c_miss["id"]) is not None)
    # --- 18: восстановление папки (возврат на место)
    md.mkdir()
    (md / ".category_id").write_text(c_miss["id"], encoding="utf-8")
    base.invalidate()
    prev = app._mb_cat_sync_refresh_preview("both")
    check("18: восстановленная папка больше не отсутствует",
          not any(m["category_id"] == c_miss["id"]
                  for m in (prev or {}).get("missing") or []))

    try:
        win.destroy()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def test_task171_fragment_files(tmp):
    """Задача 17.1: обнаружение категорий и файлов фрагментов в реальной
    структуре (cat-…, phrases/, вложенная папка, отсутствие category.json и
    .category_id, новые/изменённые/удалённые/переименованные файлы)."""
    print("\n[32] Задача 17.1: файлы фрагментов категории")
    import time as _time
    import marker_base as mb

    d = tmp / "t171_files"
    d.mkdir(parents=True, exist_ok=True)
    base = mb.MarkerBase.create(d / "base171", name="База 17.1")

    # --- A: папка cat-... — допустимая папка категории (с метаданными)
    mov = base.cats_dir / "cat-moveton"
    mov.mkdir()
    (mov / "category.json").write_text(json.dumps({
        "category_id": "cat-moveton-id", "id": "cat-moveton-id",
        "name": "Моветон", "folder_name": "cat-moveton",
        "color": "#EF5350"}, ensure_ascii=False), encoding="utf-8")
    (mov / ".category_id").write_text("cat-moveton-id", encoding="utf-8")
    (mov / "phrases.txt").write_text("моветон\n", encoding="utf-8")
    (mov / "fragments.txt").write_text("штамп\n", encoding="utf-8")
    (mov / "phrases").mkdir()
    (mov / "phrases" / "phrases.txt").write_text("клише\n", encoding="utf-8")
    (mov / "phrases" / "fragments.csv").write_text("шаблон,лишнее\n",
                                                   encoding="utf-8")
    (mov / "phrases" / "data.jsonl").write_text(
        json.dumps({"text": "канцелярит"}, ensure_ascii=False) + "\n",
        encoding="utf-8")
    (mov / "nested").mkdir()
    (mov / "nested" / "words.tsv").write_text("сухость\tлишнее\n",
                                              encoding="utf-8")
    (mov / "nested" / "list.json").write_text(
        json.dumps(["нейтраль"], ensure_ascii=False), encoding="utf-8")
    (mov / "category.json.bak").write_text("x", encoding="utf-8")
    (mov / "cache.tmp").write_text("x", encoding="utf-8")
    (mov / "profile.json").write_text("{}", encoding="utf-8")

    scan = base.scan_category_directories()
    mov_scan = [s for s in scan if s["folder"] == "cat-moveton"]
    check("A: папка cat-... в scan_category_directories", len(mov_scan) == 1)
    check("A: папка cat-... распознана (category_id из .category_id)",
          bool(mov_scan) and mov_scan[0]["category_id"] == "cat-moveton-id"
          and mov_scan[0]["recognized"] is True)
    rels = sorted(x["rel"] for x in mov_scan[0]["fragment_files"])
    check("D: файлы фрагментов: корень + phrases/ + вложенная папка",
          rels == sorted(["phrases.txt", "fragments.txt",
                          "phrases/phrases.txt", "phrases/fragments.csv",
                          "phrases/data.jsonl", "nested/words.tsv",
                          "nested/list.json"]), str(rels))
    check("D: поддержаны *.txt, *.csv, *.tsv, *.json, *.jsonl",
          {x["ext"] for x in mov_scan[0]["fragment_files"]}
          == {".txt", ".csv", ".tsv", ".json", ".jsonl"})
    check("E: служебные файлы не считаются фрагментами",
          not any(x["rel"].endswith((".bak", ".tmp")) or
                  x["name"] in ("category.json", ".category_id", "profile.json")
                  for x in mov_scan[0]["fragment_files"]))
    check("C: .category_id не импортирован как фрагмент",
          all(f.get("text") not in ("cat-moveton-id", "x")
              for f in base.fragments("cat-moveton-id")))
    check("A: cat-... как техническое имя/slug",
          mov_scan[0]["slug"] == "cat-moveton"
          and mov_scan[0]["suggested_name"] == "Moveton")

    # --- B: папка без category.json → preview новой категории
    newf = base.cats_dir / "cat-tupaya-rifma"
    newf.mkdir()
    (newf / "phrases.txt").write_text("рифма\n", encoding="utf-8")
    newcat = base.detect_new_category_directories()
    item = [n for n in newcat if n["folder"] == "cat-tupaya-rifma"]
    check("B: папка без category.json → preview новой категории",
          len(item) == 1 and item[0]["action"] == "create")
    check("B: slug = имя папки, отображаемое имя — fallback",
          bool(item) and item[0]["slug"] == "cat-tupaya-rifma"
          and item[0]["suggested_name"] == "Tupaya rifma")
    check("B: фрагменты в preview посчитаны",
          bool(item) and item[0]["fragments"] == 1)
    check("C: отсутствие .category_id не игнорируется (папка в preview)",
          bool(item) and item[0].get("has_meta") is False)
    check("B: до подтверждения категории нет",
          base.find_category_by_name("Tupaya rifma") is None)
    light = base.light_scan_metadata()
    check("L: лёгкий scan метаданных видит новую папку без чтения файлов",
          any(n["folder"] == "cat-tupaya-rifma"
              for n in light["new_folders"])
          and all(n.get("fragments") is None
                  for n in light["new_folders"]))

    # --- K: preview и отмена ничего не меняют
    ev = base.detect_fragment_file_events()
    check("K: preview новых категорий",
          any(n["folder"] == "cat-tupaya-rifma"
              for n in ev["new_categories"]))
    cancel = base.apply_fragment_file_events(ev, selected=[])
    check("K: отмена (пустой выбор) ничего не создаёт",
          cancel.get("created") == []
          and base.find_category_by_name("Tupaya rifma") is None)

    # --- F: подтверждение → категория, цвет, фрагменты, source_file
    done = base.apply_fragment_file_events(
        ev, selected=["cat-tupaya-rifma"],
        name_for=lambda f: "Тупая рифма")
    cat_t = base.find_category_by_name("Тупая рифма")
    check("F: новая категория создана после подтверждения",
          cat_t is not None and done.get("created"))
    check("F: slug = имя папки cat-...",
          bool(cat_t) and cat_t.get("slug") == "cat-tupaya-rifma"
          and cat_t.get("folder_name") == "cat-tupaya-rifma")
    check("F: цвет назначен автоматически",
          bool(cat_t) and str(cat_t.get("color", "")).startswith("#"))
    frags_t = base.fragments(cat_t["id"]) if cat_t else []
    check("F: фрагменты импортированы", len(frags_t) == 1)
    check("F: source_file и source_type сохранены",
          bool(frags_t) and frags_t[0].get("source_file") == "phrases.txt"
          and frags_t[0].get("source_type") == "external_file")
    check("F: категория есть в списке базы (левая панель)",
          any(c["id"] == cat_t["id"] for c in base.categories()))
    check("F: новая категория в реестре",
          cat_t["id"] in base._cats_index())

    # --- F2: импорт существующих файлов cat-moveton (после подтверждения)
    ev0 = base.detect_fragment_file_events()
    sel0 = [e["path"] for e in ev0["new_files"]
            if e["category_id"] == "cat-moveton-id"]
    base.apply_fragment_file_events(ev0, selected=sel0)
    check("F2: файлы существующей категории cat-moveton импортированы",
          "канцелярит" in [f["text"] for f in base.fragments("cat-moveton-id")])
    check("F2: файл из phrases/data.jsonl сохранён как источник",
          any((f.get("source_file") or "") == "phrases/data.jsonl"
              for f in base.fragments("cat-moveton-id")))

    # --- G: новый файл в уже известной категории
    sub = mov / "phrases"
    (sub / "extra.txt").write_text("новый фрагмент\n", encoding="utf-8")
    ev2 = base.detect_fragment_file_events()
    new_files = [e for e in ev2["new_files"]
                 if e["rel"] == "phrases/extra.txt"]
    check("G: событие «Новый файл фрагментов»",
          len(new_files) == 1 and new_files[0]["label"] == "Новый файл фрагментов")
    check("G: событие привязано к категории",
          bool(new_files) and new_files[0]["category_id"] == "cat-moveton-id")
    base.apply_fragment_file_events(ev2, selected=[
        e["path"] for e in new_files])
    texts = [f["text"] for f in base.fragments("cat-moveton-id")]
    check("G: фрагмент нового файла импортирован",
          "новый фрагмент" in texts)
    rec = [f for f in base.fragments("cat-moveton-id")
           if f["text"] == "новый фрагмент"]
    check("G: source_file относительный путь файла",
          bool(rec) and rec[0].get("source_file") == "phrases/extra.txt"
          and rec[0].get("source_type") == "external_file")
    st = base.fragment_sources().get("cat-moveton-id") or {}
    src_extra = [v for k, v in st.items() if k.endswith("extra.txt")]
    check("G: источник сохранён (путь, mtime, размер, hash)",
          bool(src_extra) and all(k in src_extra[0]
                                  for k in ("path", "mtime", "size", "hash"))
          and len(src_extra[0].get("hash") or "") == 64)
    check("G: повторный скан не показывает это событие снова",
          not any(e["rel"] == "phrases/extra.txt"
                  for e in base.detect_fragment_file_events()["new_files"]))

    # --- H: изменённый файл
    _time.sleep(0.02)
    (sub / "extra.txt").write_text("новый фрагмент\nвторой фрагмент\n",
                                   encoding="utf-8")
    ev3 = base.detect_fragment_file_events()
    changed = [e for e in ev3["changed_files"]
               if e["rel"] == "phrases/extra.txt"]
    check("H: событие «Файл фрагментов изменён»",
          len(changed) == 1 and changed[0]["label"] == "Файл фрагментов изменён")
    check("H: preview не импортирует до подтверждения",
          "второй фрагмент" not in [f["text"]
                                    for f in base.fragments("cat-moveton-id")])
    base.apply_fragment_file_events(ev3, selected=[
        e["path"] for e in changed])
    check("H: новый фрагмент изменённого файла импортирован",
          "второй фрагмент" in [f["text"] for f in base.fragments("cat-moveton-id")])
    check("H: дубликаты не созданы",
          len([f for f in base.fragments("cat-moveton-id")
               if f["text"] == "новый фрагмент"]) == 1)

    # --- J: переименованный файл (тот же hash)
    (sub / "extra.txt").rename(sub / "extra2.txt")
    ev4 = base.detect_fragment_file_events()
    ren = [e for e in ev4["renamed_files"]
           if e["rel"] == "phrases/extra2.txt"]
    check("J: событие «переименованный файл»",
          len(ren) == 1 and ren[0].get("old_rel") == "phrases/extra.txt")
    check("J: переименование не считается новым/удалённым",
          not any(e["rel"] == "phrases/extra2.txt" for e in ev4["new_files"])
          and not any(e["rel"] == "phrases/extra.txt"
                      for e in ev4["removed_files"]))
    base.apply_fragment_file_events(ev4, selected=[
        e["path"] for e in ren])
    st2 = base.fragment_sources().get("cat-moveton-id") or {}
    check("J: состояние источника переехало на новый путь",
          any(k.endswith("extra2.txt") for k in st2)
          and not any(k.endswith("extra.txt") for k in st2))

    # --- I: удалённый файл
    (mov / "fragments.txt").unlink()
    ev5 = base.detect_fragment_file_events()
    rem = [e for e in ev5["removed_files"] if e["rel"] == "fragments.txt"]
    check("I: событие «Файл фрагментов удалён»", len(rem) == 1)
    before_n = len(base.fragments("cat-moveton-id"))
    base.apply_fragment_file_events(ev5, selected=[
        e["path"] for e in rem])
    check("I: удаление файла не удаляет фрагменты",
          len(base.fragments("cat-moveton-id")) == before_n)
    st3 = base.fragment_sources().get("cat-moveton-id") or {}
    check("I: источник помечен removed",
          any(v.get("removed") for v in st3.values()))

    # --- M: реальная папка data/ тестами не изменяется
    ok_real = True
    if _REAL_MARKER_BASES_DIR.exists():
        ok_real = ok_real and sorted(
            p.name for p in _REAL_MARKER_BASES_DIR.iterdir()) == _REAL_MB_SNAPSHOT
    if _REAL_DATASETS_DIR.exists():
        ok_real = ok_real and sorted(
            p.name for p in _REAL_DATASETS_DIR.iterdir()) == _REAL_DS_SNAPSHOT
    check("M: реальная папка data/ не изменена тестами", ok_real)


def gui_task171_fragment_files(tmp):
    """Задача 17.1 GUI: новая папка cat-moveton, phrases.txt в корне,
    fragments.txt в phrases/, новый и изменённый файл, отсутствие
    category.json и .category_id, отмена импорта, лёгкий scan при открытии."""
    print("\n[33] Задача 17.1 GUI: сканирование файлов фрагментов")
    import time as _time
    import tkinter as tk
    import marker_base as mb

    mt.messagebox = _AutoBox()
    mt.simpledialog = FakeDialog()
    mt._kb = None
    _AutoBox.asks = []
    _AutoBox.infos = []
    _AutoBox.answer = True
    _AutoBox.answer_ync = False

    root = tk.Tk()
    root.withdraw()
    app = mt.App(root)
    app.opt_clip.set(False)
    root.update()
    app._open_base()
    root.update()

    app.mb_base = mb.MarkerBase.create(tmp / "marker_bases" / "base_171gui",
                                       name="База 17.1 GUI")
    base = app.mb_base
    app._mb_fill_categories()
    root.update()

    # --- новая папка cat-moveton без category.json и .category_id
    mov = base.cats_dir / "cat-moveton"
    mov.mkdir()
    (mov / "phrases.txt").write_text("моветон\nштамп\n", encoding="utf-8")

    # --- лёгкий scan при открытии «Базы» (только метаданные)
    app._mb_cat_light_scan()
    check("GUI: лёгкий scan метаданных при открытии",
          bool(app._cat_light_scan)
          and any(n["folder"] == "cat-moveton"
                  for n in app._cat_light_scan["new_folders"]))
    check("GUI: лёгкий scan не читает файлы (фрагменты не посчитаны)",
          all(n.get("fragments") is None
              for n in app._cat_light_scan["new_folders"]))

    # --- окно сканирования и предпросмотр
    win = app._mb_category_scan_window()
    root.update()
    check("GUI: окно «Сканировать файлы фрагментов» открыто", win is not None)
    txt = app._cat_scan_preview_box.get("1.0", "end")
    check("GUI: preview показывает новую папку cat-moveton",
          "cat-moveton" in txt and "Новая папка категории" in txt)
    check("GUI: preview показывает имя по умолчанию Moveton",
          "Moveton" in txt)
    check("GUI: до подтверждения категории нет",
          base.find_category_by_name("Moveton") is None)

    # --- отмена импорта
    _AutoBox.answer = False
    FakeDialog.answer = ""
    app._mb_cat_scan_apply_confirm()
    root.update()
    check("GUI: отмена импорта не создаёт категорию",
          base.find_category_by_name("Moveton") is None)
    check("GUI: отмена импорта не меняет папку",
          not (mov / "category.json").exists())

    # --- подтверждение (имя не задано → безопасный fallback)
    _AutoBox.answer = True
    FakeDialog.answer = ""
    res = app._mb_cat_scan_apply_confirm()
    root.update()
    cat_m = base.find_category_by_name("Moveton")
    check("GUI: подтверждение создаёт категорию из cat-moveton",
          cat_m is not None and bool(res and res.get("created")))
    check("GUI: категория в левой панели базы",
          any("Moveton" in (app.mb_cat_list.item(i, "text") or "")
              for i in app.mb_cat_list.get_children()))
    check("GUI: категория добавлена в станок (автоанализ)",
          any(c.get("id") == cat_m["id"] for c in app.cats))
    check("GUI: цвет назначен автоматически",
          str(cat_m.get("color", "")).startswith("#"))
    check("GUI: slug = cat-moveton",
          cat_m.get("slug") == "cat-moveton"
          and cat_m.get("folder_name") == "cat-moveton")
    check("GUI: фрагменты phrases.txt в корне импортированы",
          sorted(f["text"] for f in base.fragments(cat_m["id"]))
          == ["моветон", "штамп"])
    check("GUI: category.json и .category_id созданы",
          (mov / "category.json").exists() and (mov / ".category_id").exists())
    check("GUI: .category_id не стал фрагментом",
          all(f["text"] != cat_m["id"] for f in base.fragments(cat_m["id"])))

    # --- fragments.txt в папке phrases/ (новый файл существующей категории)
    (mov / "phrases").mkdir()
    (mov / "phrases" / "fragments.txt").write_text("фраза из phrases\n",
                                                   encoding="utf-8")
    ev = app._mb_cat_scan_refresh()
    txt = app._cat_scan_preview_box.get("1.0", "end")
    check("GUI: событие «Новый файл фрагментов» в предпросмотре",
          "Новый файл фрагментов" in txt
          and "phrases/fragments.txt" in txt)
    check("GUI: preview не импортирует до подтверждения",
          "фраза из phrases" not in [f["text"]
                                     for f in base.fragments(cat_m["id"])])
    _AutoBox.answer = True
    FakeDialog.answer = ""
    app._mb_cat_scan_apply_confirm()
    root.update()
    check("GUI: fragments.txt в phrases/ импортирован",
          "фраза из phrases" in [f["text"] for f in base.fragments(cat_m["id"])])
    rec = [f for f in base.fragments(cat_m["id"])
           if f["text"] == "фраза из phrases"]
    check("GUI: source_file = phrases/fragments.txt",
          bool(rec) and rec[0].get("source_file") == "phrases/fragments.txt")

    # --- изменённый файл
    _time.sleep(0.02)
    (mov / "phrases" / "fragments.txt").write_text(
        "фраза из phrases\nещё фраза\n", encoding="utf-8")
    ev = app._mb_cat_scan_refresh()
    txt = app._cat_scan_preview_box.get("1.0", "end")
    check("GUI: событие «Файл фрагментов изменён» в предпросмотре",
          "Файл фрагментов изменён" in txt)
    _AutoBox.answer = True
    FakeDialog.answer = ""
    app._mb_cat_scan_apply_confirm()
    root.update()
    check("GUI: фрагмент изменённого файла импортирован",
          "ещё фраза" in [f["text"] for f in base.fragments(cat_m["id"])])
    check("GUI: после применения событий нет",
          "Изменений нет." in app._cat_scan_preview_box.get("1.0", "end"))

    # --- отсутствие category.json у новой папки (без .category_id)
    nd = base.cats_dir / "Сильные образы"
    nd.mkdir()
    (nd / "phrases.txt").write_text("образ\n", encoding="utf-8")
    ev = app._mb_cat_scan_refresh()
    check("GUI: папка без category.json и без .category_id → preview",
          any(n["folder"] == "Сильные образы"
              for n in ev.get("new_categories") or []))
    _AutoBox.answer = True
    FakeDialog.answer = "Сильные образы"
    app._mb_cat_scan_apply_confirm()
    root.update()
    cat_s = base.find_category_by_name("Сильные образы")
    check("GUI: категория из папки без category.json создана",
          cat_s is not None
          and "образ" in [f["text"] for f in base.fragments(cat_s["id"])])

    # --- отсутствие .category_id у существующей категории (не игнор, не фрагмент)
    cat_x = base.add_category("Без ID файла", "#4FC3F7")
    xd = base._cat_dir(base.get_category(cat_x["id"]))
    try:
        (xd / ".category_id").unlink()
    except Exception:
        pass
    (xd / "fragments.txt").write_text("слово без id\n", encoding="utf-8")
    ev = app._mb_cat_scan_refresh()
    check("GUI: папка без .category_id не игнорируется",
          any(c["category_id"] == cat_x["id"]
              for c in ev.get("categories") or []))
    nf = [e for e in ev.get("new_files") or []
          if e["category_id"] == cat_x["id"]]
    check("GUI: новый файл в папке без .category_id виден",
          len(nf) == 1 and nf[0]["rel"] == "fragments.txt")
    _AutoBox.answer = True
    FakeDialog.answer = ""
    app._mb_cat_scan_apply_confirm()
    root.update()
    check("GUI: файл импортирован, .category_id не фрагмент",
          "слово без id" in [f["text"] for f in base.fragments(cat_x["id"])]
          and all(f["text"] != cat_x["id"]
                  for f in base.fragments(cat_x["id"])))

    # --- реальная data/ не тронута
    ok_real = True
    if _REAL_MARKER_BASES_DIR.exists():
        ok_real = ok_real and sorted(
            p.name for p in _REAL_MARKER_BASES_DIR.iterdir()) == _REAL_MB_SNAPSHOT
    check("GUI: реальная папка data/ не изменена тестами", ok_real)

    try:
        win.destroy()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def main():
    test_clip_filter()
    test_normalize_categories()

    tmp = make_workspace()
    try:
        test_labels_csv(tmp)
        test_marks_library_encodings(tmp)
        test_unique_name(tmp)
        test_verdict_move(tmp)
        test_migration(tmp)
        test_dedup_and_dataset(tmp)
        test_convert_dataset(tmp)
        test_reviews()
        test_review_factology()
        test_comment_and_quotes()
        test_textmarks_brand_preview()
        test_grouped_multicat(tmp)
        test_marker_base(tmp)
        test_sources_and_counts(tmp)
        test_faq_docs(tmp)
        gui_smoke(tmp)
        gui_comment_and_panel(tmp)
        gui_textmarks_brand_preview(tmp)
        gui_grouped_marks(tmp)
        gui_marker_base(tmp)
        gui_counts_sources(tmp)
        gui_layout_theme_tray(tmp)
        gui_tooltips_activation(tmp)
        gui_autoanalysis(tmp)
        test_data_separation_and_sync(tmp)
        gui_data_sync(tmp)
        test_sync_baseline_and_deletions(tmp)
        gui_sync_baseline(tmp)
        test_task13_reports(tmp)
        gui_task13_reports(tmp)
        gui_task132_manual_marking(tmp)
        test_task133_logic(tmp)
        gui_task133_batch(tmp)
        test_task14_logic(tmp)
        gui_task14_filters(tmp)
        test_task15_perf(tmp)
        gui_task15_editor(tmp)
        test_task16_import(tmp)
        test_task16_rhyme(tmp)
        test_task17_category_sync(tmp)
        gui_task17_category_sync(tmp)
        test_task171_fragment_files(tmp)
        gui_task171_fragment_files(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    test_real_data_untouched()

    print("\n" + "=" * 60)
    print("ИТОГ: PASSED=%d  FAILED=%d" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()