# -*- coding: utf-8 -*-
r"""Проверка текста детектором. ЯДРО — не править.

Использование:
    predict.cmd песня.txt
    predict.cmd data\human\poetry_bulk\bulk_0042_*.txt
    predict.cmd "текст в кавычках"
"""
import glob
import sys
from pathlib import Path

import joblib
import numpy as np

from features import extract_features
from markers import score, dumb_rhymes
from marker_engine import check_text

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
MODEL = ROOT / "models" / "detector.joblib"


def reasons_for(text, feats):
    r = []
    s = score(text)
    hits = sorted(s["hits"], key=lambda h: h[1] * h[2], reverse=True)[:5]
    if hits:
        r.append("штампы: " + ", ".join("{} (x{})".format(m, c) for m, _, c in hits))
    dr = dumb_rhymes(text)
    if dr:
        r.append("тупые рифмы: {}".format(dr))
    for name, w, comment in check_text(text, feats):
        r.append("маркер [{}] {} — {}".format(w, name, comment) if comment
                 else "маркер [{}] {}".format(w, name))
    return r


def predict_text(model, text):
    feats = extract_features(text)
    X = np.array([[feats[k] for k in model["keys"]]])
    p1 = float(model["feat"].predict_proba(X)[0, 1])
    p2 = float(model["char"].predict_proba(model["tfidf"].transform([text]))[0, 1])
    ens = 0.5 * p1 + 0.5 * p2
    return p1, p2, ens, reasons_for(text, feats)


def main():
    if not MODEL.exists():
        print("модели нет — сначала запусти train.cmd")
        return
    if len(sys.argv) < 2:
        print("использование: predict.cmd файл.txt | predict.cmd \"текст\"")
        return
    model = joblib.load(MODEL)
    items = []
    for arg in sys.argv[1:]:
        if Path(arg).exists():
            items.append((arg, Path(arg).read_text(encoding="utf-8")))
        else:
            items.extend((p, Path(p).read_text(encoding="utf-8"))
                         for p in sorted(glob.glob(arg)))
    if not items:
        items = [("аргумент", sys.argv[1])]
    for src, text in items:
        p1, p2, ens, reasons = predict_text(model, text)
        n_words = len(text.split())
        if n_words < 25:
            if any(r.startswith(("штампы:", "маркер")) for r in reasons):
                verdict = "AI (короткий текст: решают маркеры)"
            else:
                verdict = "HUMAN (короткий текст, маркеров нет)"
        else:
            verdict = "AI" if ens >= 0.7 else ("HUMAN" if ens <= 0.3 else "?")
        print("файл: {}".format(src))
        print("статистика: {:.2f} | n-граммы: {:.2f} | ансамбль: {:.2f} -> {}".format(p1, p2, ens, verdict))
        for r in reasons:
            print("причина: " + r)


if __name__ == "__main__":
    main()
