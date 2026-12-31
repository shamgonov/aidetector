# -*- coding: utf-8 -*-
"""Обучение ансамбля: статистика + n-граммы, групповой сплит."""
import json
import sys
from collections import Counter
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import balanced_accuracy_score, classification_report
from sklearn.model_selection import GroupShuffleSplit

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent


def main(dataset="data/dataset.jsonl", out="models/detector.joblib"):
    path = ROOT / dataset
    rows = [json.loads(l) for l in open(path, encoding="utf-8")]
    if len(rows) < 10:
        print("мало данных: {} записей, минимум 10".format(len(rows)))
        return
    LABELS = ["human", "ai"]
    y = np.array([LABELS.index(r["label"]) for r in rows])
    if len(set(y.tolist())) < 2:
        print("нужны оба класса (human и ai)")
        return
    counts = Counter(LABELS[i] for i in y)
    print("классы: " + ", ".join("{} {}".format(k, v) for k, v in counts.items()))
    texts = [r["text"] for r in rows]
    groups = [r.get("group") or r.get("file", "?") for r in rows]
    print("групп (авторов/генераторов): {}".format(len(set(groups))))
    keys = sorted(rows[0]["features"].keys())
    X = np.array([[r["features"].get(k, 0.0) for k in keys] for r in rows])

    splitter = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)
    tr_idx, te_idx = next(splitter.split(X, y, groups))
    Xtr, Xte, ytr, yte = X[tr_idx], X[te_idx], y[tr_idx], y[te_idx]
    ttr = [texts[i] for i in tr_idx]
    tte = [texts[i] for i in te_idx]
    n_ai_te = int((yte == 1).sum())
    print("валидация: {} текстов, из них ai: {}".format(len(te_idx), n_ai_te))
    if n_ai_te == 0:
        print("ВНИМАНИЕ: в валидации нет ai — метрики по ai не определить, поменяй random_state")

    cls_count = np.bincount(ytr, minlength=2).astype(float)
    w = cls_count.sum() / (2.0 * cls_count)
    wtr = w[ytr]

    m1 = GradientBoostingClassifier(random_state=42).fit(Xtr, ytr, sample_weight=wtr)
    p1 = m1.predict_proba(Xte)[:, 1]
    a1 = balanced_accuracy_score(yte, (p1 >= 0.5).astype(int))

    tttr = [t[:1200] for t in ttr]
    ttte = [t[:1200] for t in tte]
    for lab in LABELS:
        ls = [len(t) for t, yy in zip(texts, y) if yy == LABELS.index(lab)]
        print("средняя длина {}: {} симв. ({} текстов)".format(lab, int(np.mean(ls)), len(ls)))
    tf = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), min_df=1).fit(tttr)
    m2 = LogisticRegression(max_iter=2000, class_weight="balanced", alpha=0.5).fit(tf.transform(tttr), ytr)
    p2 = m2.predict_proba(tf.transform(ttte))[:, 1]
    a2 = balanced_accuracy_score(yte, (p2 >= 0.5).astype(int))
    in_sample = balanced_accuracy_score(ytr, (m2.predict_proba(tf.transform(tttr))[:, 1] >= 0.5).astype(int))
    print("n-граммы на обучении (проверка переучивания): {:.2f}".format(in_sample))

    ens = 0.5 * p1 + 0.5 * p2
    pred = (ens >= 0.5).astype(int)
    a3 = balanced_accuracy_score(yte, pred)

    print("--- стат. модель ---")
    print(classification_report(yte, (p1 >= 0.5).astype(int), target_names=LABELS, digits=2, zero_division=0))
    print("--- n-граммы ---")
    print(classification_report(yte, (p2 >= 0.5).astype(int), target_names=LABELS, digits=2, zero_division=0))

    (ROOT / "models").mkdir(parents=True, exist_ok=True)
    joblib.dump({"keys": keys, "feat": m1, "tfidf": tf, "char": m2}, ROOT / out)
    print("[1/3] Статистические признаки   balanced acc: {:.2f}".format(a1))
    print("[2/3] N-граммы 2-4 симв.       balanced acc: {:.2f}".format(a2))
    print("[3/3] Ансамбль                 balanced acc: {:.2f}".format(a3))
    print("модель сохранена: {}".format(out))


if __name__ == "__main__":
    main(*(sys.argv[1:3] or []))
