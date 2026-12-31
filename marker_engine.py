# -*- coding: utf-8 -*-
"""Движок маркеров: правила и клише из markers.json. ЯДРО — не править."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKERS = ROOT / "markers.json"


def load():
    try:
        data = json.loads(MARKERS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        print("markers.json не читается: {}".format(e))
        return []
    return data.get("markers", [])


def check_text(text, feats):
    """Возвращает [(имя маркера, вес, пояснение)] для сработавших маркеров."""
    hits = []
    for m in load():
        if m.get("type") == "rule":
            key = m.get("feature")
            if key not in feats:
                continue
            if m.get("min_lines") and feats.get("n_lines", 0) < m["min_lines"]:
                continue
            val, thr = feats.get(key, 0.0), m.get("threshold", 0)
            ok = val < thr if m.get("op", "below") == "below" else val > thr
            if ok:
                hits.append((m.get("name", m.get("id")), float(m.get("weight", 1.0)),
                             m.get("comment", "")))
        elif m.get("type") == "combo":
            ok = True
            for cond in m.get("all", []):
                key = cond.get("feature")
                if key not in feats:
                    ok = False
                    break
                if m.get("min_lines") and feats.get("n_lines", 0) < m["min_lines"]:
                    ok = False
                    break
                val, thr = feats.get(key, 0.0), cond.get("threshold", 0)
                good = val < thr if cond.get("op", "below") == "below" else val > thr
                if not good:
                    ok = False
                    break
            if ok:
                hits.append((m.get("name", m.get("id")), float(m.get("weight", 1.0)),
                             m.get("comment", "")))
        elif m.get("type") == "phrase":
            cnt = sum(len(re.findall(re.escape(ph.lower()), text.lower()))
                      for ph in m.get("phrases", []))
            if cnt >= m.get("threshold", 1):
                hits.append((m.get("name", m.get("id")), float(m.get("weight", 1.0)),
                             "клише x{}".format(cnt)))
    return hits
