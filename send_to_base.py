# -*- coding: utf-8 -*-
"""Отправить .txt файл в базу: python send_to_base.py <slug> <файл>"""
import csv, os, shutil, sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
LABELED = os.path.join(ROOT, "data", "labeled")
CSV_PATH = os.path.join(ROOT, "data", "labels.csv")
SLUGS = {"ai": "ai", "human": "human", "review": "review", "skip": "skip"}

def main():
    if len(sys.argv) < 3:
        return
    slug = SLUGS.get(sys.argv[1])
    path = sys.argv[2]
    if slug is None or not os.path.isfile(path):
        return
    d = os.path.join(LABELED, slug)
    os.makedirs(d, exist_ok=True)
    name = os.path.basename(path)
    dst = os.path.join(d, name)
    if os.path.exists(dst):
        base, ext = os.path.splitext(name)
        dst = os.path.join(d, f"{base}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}")
    try:
        shutil.copy2(path, dst)
    except Exception:
        return
    rows = []
    if os.path.exists(CSV_PATH):
        try:
            with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
        except Exception:
            rows = []
    header = rows[0] if rows and rows[0] and rows[0][0] == "file" else ["file", "verdict", "marks", "date"]
    if rows and rows[0] and rows[0][0] == "file":
        rows = rows[1:]
    rows.append([os.path.basename(dst), slug, 0, datetime.now().isoformat(timespec="seconds")])
    try:
        with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
    except Exception:
        pass

if __name__ == "__main__":
    main()
