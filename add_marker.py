# -*- coding: utf-8 -*-
"""Добавление маркера в пользовательскую базу data/custom_markers.json.

Использование:
    python add_marker.py "фраза" [вес] [категория]
Пример:
    python add_marker.py "неоновый рассвет" 2 custom
"""
import json
import os
import sys

CUSTOM_PATH = os.path.join("data", "custom_markers.json")


def add_marker(phrase, weight=2.0, category="custom"):
    """Добавляет (или обновляет) маркер в пользовательской базе."""
    data = {}
    if os.path.exists(CUSTOM_PATH):
        with open(CUSTOM_PATH, encoding="utf-8") as f:
            data = json.load(f)
    key = phrase.lower().strip()
    data[key] = {"weight": float(weight), "category": category}
    os.makedirs(os.path.dirname(CUSTOM_PATH), exist_ok=True)
    with open(CUSTOM_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return data[key]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print('использование: add_marker.cmd "фраза" [вес] [категория]')
        sys.exit(1)
    phrase = sys.argv[1]
    weight = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
    category = sys.argv[3] if len(sys.argv) > 3 else "custom"
    entry = add_marker(phrase, weight, category)
    print(f'добавлено: "{phrase}" (вес {entry["weight"]}, категория {entry["category"]})')
    with open(CUSTOM_PATH, encoding="utf-8") as f:
        total = len(json.load(f))
    print(f"всего пользовательских маркеров: {total}")
