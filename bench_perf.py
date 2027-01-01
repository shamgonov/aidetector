"""Бенчмарк горячих операций станка разметки (задача 15).

Создаёт временную базу маркеров и датасет, замеряет типовые операции
интерфейса базы и печатает (или сохраняет в JSON) результат.

Запуск:
    python bench_perf.py            # замер + печать таблицы
    python bench_perf.py out.json   # замер + сохранение в файл

Реальная папка data/ не используется: все пути подменяются на временную.
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def build_fixture(tmp, n_cats=4, n_frags=150, n_texts=60):
    """Временная база + датасет (все пути подменяются)."""
    import marker_tool as mt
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
    return mt


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else None
    tmp = Path(tempfile.mkdtemp(prefix="mt_bench_"))
    mt = build_fixture(tmp)

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    t0 = time.perf_counter()
    app = mt.App(root)
    root.update()
    res = {"open_app_ms": round((time.perf_counter() - t0) * 1000, 1)}
    app.opt_clip.set(False)

    # база: 4 категории по 150 фрагментов, часть повторяется в другой категории
    base = app.mb_base
    cats = []
    for c in range(4):
        cat = base.add_category("Кат%d" % c, "#66BB6A")
        cats.append(cat)
        for i in range(150):
            base.add_fragment(cat["id"], "слово%d_%d" % (c, i))
    # датасет: 60 текстов, в каждом по 20 слов из базы
    human_dir = mt.LABELED_DIR / "человек"
    human_dir.mkdir(parents=True, exist_ok=True)
    for t in range(60):
        words = ["слово%d_%d" % ((t + i) % 4, (t * 7 + i) % 150)
                 for i in range(20)]
        (human_dir / ("t%03d.txt" % t)).write_text(" ".join(words) + "\n",
                                                    encoding="utf-8")
    app.mb_dataset.build_index(base)
    app._mb_index_dirty = False

    def bench(name, fn, repeat=1):
        t = time.perf_counter()
        for _ in range(repeat):
            fn()
        root.update()
        ms = (time.perf_counter() - t) * 1000.0 / repeat
        res[name + "_ms"] = round(ms, 2)

    bench("open_base", lambda: app._open_base(), 1)
    root.update()
    bench("fill_categories", lambda: app._mb_fill_categories(), 3)
    bench("fill_fragments", lambda: app._mb_fill_fragments(), 3)
    bench("switch_category", lambda: app._mb_select_cat(), 3)

    frags = app.mb_base.fragments(cats[0]["id"])
    fid = frags[0]["id"]
    bench("tooltip_x100", lambda: [app._mb_frag_tooltip_text(frags[i % len(frags)])
                                   for i in range(100)], 1)
    bench("find_fragment_x100", lambda: [app._mb_find_fragment_any(fid)
                                         for _ in range(100)], 1)
    bench("usage_map", lambda: app._mb_usage_map(), 3)
    bench("category_usage", lambda: app._mb_category_usage(), 3)

    def add_one():
        base.add_fragment(cats[1]["id"], "новый_%d" % time.perf_counter_ns())
        app._mb_mark_index_dirty()
        app._mb_fill_fragments()
        app._mb_fill_categories()

    bench("add_fragment_ui", add_one, 3)

    def remove_one():
        f = base.fragments(cats[1]["id"])[-1]
        base.remove_fragment(cats[1]["id"], f["id"])
        app._mb_mark_index_dirty()
        app._mb_fill_fragments()
        app._mb_fill_categories()

    bench("remove_fragment_ui", remove_one, 3)

    # текст + автоанализ + отчёт
    song = "\n".join(" ".join("слово%d_%d" % ((i + j) % 4, (i * 5 + j) % 150)
                              for j in range(10)) for i in range(6))
    app._load_text(song, None)
    root.update()
    bench("auto_analysis", lambda: app._auto_analysis(mode=mt.AUTO_MODE_ALL, force=True), 1)
    bench("refresh_report", lambda: app._refresh_report(), 5)
    bench("refresh_marks", lambda: app._render_marks(), 5)
    bench("filter_apply", lambda: app._apply_view_filter(
        {"mode": "positive", "category_ids": [], "polarities": []},
        mt.mb.VIEW_MODE_SELECTED), 5)
    bench("stats_window", lambda: (app._mb_stats_window(frags[0]),
                                   app.mb_stats_win and app.mb_stats_win.destroy(),
                                   setattr(app, "mb_stats_win", None)), 3)
    bench("index_rebuild", lambda: app.mb_dataset.build_index(base), 1)

    try:
        app._on_close()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass

    for k in sorted(res):
        print("%-28s %10.2f" % (k.replace("_ms", ""), res[k]))
    if out_path:
        Path(out_path).write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
        print("saved:", out_path)


if __name__ == "__main__":
    main()
