# -*- coding: utf-8 -*-
"""convert_dataset_to_txt.py — режет датасет (.csv/.parquet/.jsonl) на отдельные .txt.

Один .txt = одна песня. Имя файла — slug из названия (если задана --title-col)
или порядковый номер. Кодировки входа: utf-8 (с/без BOM) -> cp1251.

Примеры:
    python convert_dataset_to_txt.py data.csv --text-col lyrics --out-dir C:\\dev\\datasets
    python convert_dataset_to_txt.py data.csv --text-col lyrics --title-col title --author-col artist
    python convert_dataset_to_txt.py data.parquet --text-col text --title-col title --out-dir D:\\songs
    python convert_dataset_to_txt.py data.jsonl --text-col text --out-dir D:\\songs

Требует pandas только для .parquet (для .csv/.jsonl работает и без него).
"""
import argparse
import csv
import json
import re
import sys
from pathlib import Path


def slugify(title, fallback=""):
    """Имя файла из названия: буквы/цифры/_, нижний регистр, до 80 символов."""
    s = re.sub(r"[^\w]+", "_", (title or "").strip().lower(), flags=re.UNICODE).strip("_")
    return s[:80] or fallback


def _clean(v):
    """Строка или пусто (NaN/None -> '')."""
    if v is None:
        return ""
    if isinstance(v, float) and v != v:  # NaN без pandas
        return ""
    s = str(v).strip()
    if s.lower() in ("nan", "none", "<na>"):
        return ""
    return s


def read_csv_rows(path):
    """Читает csv в список словарей: utf-8-sig -> utf-8 -> cp1251."""
    last = None
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            with open(path, "r", encoding=enc, newline="") as fh:
                return list(csv.DictReader(fh))
        except UnicodeDecodeError as exc:
            last = exc
            continue
    raise ValueError("не удалось прочитать %s (кодировки utf-8/cp1251): %s" % (path, last))


def read_jsonl_rows(path):
    rows = []
    for enc in ("utf-8-sig", "utf-8", "cp1251"):
        try:
            with open(path, "r", encoding=enc) as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        rows.append(obj)
            return rows
        except UnicodeDecodeError:
            continue
        except json.JSONDecodeError:
            raise
    raise ValueError("не удалось прочитать %s (кодировки utf-8/cp1251)" % path)


def read_parquet_rows(path):
    try:
        import pandas as pd
    except Exception as exc:
        raise RuntimeError("для .parquet нужен pandas: %s" % exc)
    df = pd.read_parquet(path)
    return df.to_dict(orient="records")


def read_rows(path):
    """Автоопределение формата по расширению."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".csv":
        return read_csv_rows(p)
    if ext in (".jsonl", ".ndjson", ".json"):
        return read_jsonl_rows(p)
    if ext == ".parquet":
        return read_parquet_rows(p)
    raise ValueError("неизвестный формат датасета: %s (нужен .csv/.jsonl/.parquet)" % ext)


def convert(path, out_dir, text_col, title_col=None, author_col=None,
            with_header=False, limit=None, log=None):
    """Режет датасет на .txt. Возвращает (сохранено, пропущено)."""
    rows = read_rows(path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    saved = skipped = 0
    for i, row in enumerate(rows, 1):
        if limit and saved >= limit:
            break
        text = _clean(row.get(text_col))
        if not text:
            skipped += 1
            continue
        title = _clean(row.get(title_col)) if title_col else ""
        author = _clean(row.get(author_col)) if author_col else ""
        name = slugify(title, fallback="%05d" % i) if title else "%05d" % i
        target = out / (name + ".txt")
        n = 2
        while target.exists():
            target = out / ("%s_%d.txt" % (name, n))
            n += 1
        body = text
        if with_header and (title or author):
            head = " — ".join(x for x in (author, title) if x)
            body = head + "\n\n" + text
        target.write_text(body, encoding="utf-8")
        saved += 1
        if log:
            log(target)
    return saved, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Режет датасет (.csv/.parquet/.jsonl) на отдельные .txt (один файл = одна песня).")
    ap.add_argument("path", help="файл датасета (.csv/.parquet/.jsonl)")
    ap.add_argument("--text-col", required=True, help="колонка с текстом песни")
    ap.add_argument("--title-col", default=None, help="колонка с названием (для имени файла)")
    ap.add_argument("--author-col", default=None, help="колонка с автором")
    ap.add_argument("--out-dir", default="dataset_txt", help="куда сложить .txt")
    ap.add_argument("--with-header", action="store_true",
                    help="добавить в .txt первую строку «Автор — Название»")
    ap.add_argument("--limit", type=int, default=None, help="взять не больше N песен")
    args = ap.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        saved, skipped = convert(args.path, args.out_dir, args.text_col,
                                 args.title_col, args.author_col,
                                 with_header=args.with_header, limit=args.limit)
    except Exception as exc:
        print("ОШИБКА: %s" % exc)
        return 1
    print("Сохранено .txt: %d, пропущено (пустой текст): %d -> %s" % (
        saved, skipped, Path(args.out_dir).resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
