# -*- coding: utf-8 -*-
"""Разметка глазами: клавиши A (ИИ) / H (человек) / S (пропустить) / Q (выход).

Использование:
    markup.cmd data/suspect
"""
import shutil
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else "data/suspect"
    src = ROOT / folder
    if not src.exists():
        print("папка не найдена: {}".format(folder))
        return
    files = sorted(src.glob("*.txt"))
    if not files:
        print("в {} нет .txt файлов".format(folder))
        return
    print("файлов: {}. A=ИИ, H=человек, S=пропустить, Q=выход.".format(len(files)))
    done = 0
    for i, f in enumerate(files, 1):
        print("=" * 60)
        print("[{}/{}] {}".format(i, len(files), f.name))
        try:
            print(f.read_text(encoding="utf-8")[:1200])
        except Exception as e:
            print("(не читается: {})".format(e))
        ans = input("[A/H/S/Q] > ").strip().lower()
        if ans == "q":
            break
        if ans == "s":
            continue
        if ans not in ("a", "h"):
            continue
        dest = ROOT / ("data/ai" if ans == "a" else "data/human")
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest / f.name))
        done += 1
        print("-> {}".format(dest.name))
    print("размечено: {}, осталось в папке: {}".format(done, len(list(src.glob("*.txt")))))


if __name__ == "__main__":
    main()
