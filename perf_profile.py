"""Профилирование производительности (задача 15).

Диагностика НЕ включена по умолчанию и не показывается пользователю:
включается переменной окружения AIDETECTOR_PROFILE=1 или полем
`profile_enabled` в settings.json. Результаты пишутся в файл
performance_profile.jsonl (по строке JSON на замер).

Измеряется wall time и счётчики:
  files_read        — прочитанных файлов
  fragments         — обработанных фрагментов
  ui_updates        — обновлений интерфейса
  report_builds     — построений отчёта
  index_builds      — пересборок индекса
  disk_reads        — обращений к диску
  searches          — вызовов поиска
  bytes_loaded      — объём загруженных данных (байт)

Модуль не зависит от Tkinter и не бросает исключений наружу: профилирование
никогда не должно ломать основную работу.
"""
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

_LOCK = threading.RLock()
_ENABLED = None
_PATH = None
# имя замера -> {"calls", "wall", "min", "max", "counters": {key: total}}
_STATS = {}
# счётчики, накопленные внутри текущего замера (потокобезопасно)
_CUR = threading.local()

COUNTER_KEYS = ("files_read", "fragments", "ui_updates", "report_builds",
                "index_builds", "disk_reads", "searches", "bytes_loaded")


def enabled():
    """Включено ли профилирование (env AIDETECTOR_PROFILE или configure())."""
    global _ENABLED
    if _ENABLED is not None:
        return bool(_ENABLED)
    return str(os.environ.get("AIDETECTOR_PROFILE", "")).strip().lower() in (
        "1", "true", "yes", "on")


def configure(path=None, enabled_flag=None):
    """Явная настройка (тесты / запуск из настроек)."""
    global _ENABLED, _PATH
    with _LOCK:
        if enabled_flag is not None:
            _ENABLED = bool(enabled_flag)
        if path is not None:
            _PATH = str(path)


def profile_path():
    if _PATH:
        return Path(_PATH)
    return Path(__file__).resolve().parent / "performance_profile.jsonl"


def reset():
    """Очистить накопленную статистику (не файл)."""
    with _LOCK:
        _STATS.clear()


def _cur_stack():
    stack = getattr(_CUR, "stack", None)
    if stack is None:
        stack = []
        _CUR.stack = stack
    return stack


def note(key, n=1):
    """Учесть счётчик в текущем замере (если замер активен)."""
    try:
        n = int(n or 0)
        if not n:
            return
        for frame in _cur_stack():
            frame[key] = frame.get(key, 0) + n
    except Exception:
        pass


def note_bytes(path):
    """Учесть объём файла в счётчике bytes_loaded."""
    try:
        note("bytes_loaded", Path(path).stat().st_size)
    except Exception:
        pass


def record(name, wall, counters=None):
    """Записать один замер."""
    try:
        with _LOCK:
            st = _STATS.setdefault(name, {"calls": 0, "wall": 0.0,
                                          "min": None, "max": 0.0,
                                          "counters": {}})
            st["calls"] += 1
            st["wall"] += float(wall)
            st["min"] = float(wall) if st["min"] is None else min(st["min"], wall)
            st["max"] = max(st["max"], wall)
            for k, v in (counters or {}).items():
                st["counters"][k] = st["counters"].get(k, 0) + v
            if enabled():
                rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "name": name, "wall_ms": round(float(wall) * 1000.0, 3)}
                rec.update({k: int(v) for k, v in (counters or {}).items() if v})
                try:
                    with profile_path().open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                except Exception:
                    pass
    except Exception:
        pass


@contextmanager
def span(name, **extra):
    """Контекст-менеджер замера: `with perf.span("base_fill"): ...`."""
    if not enabled() and not getattr(_CUR, "force", False):
        # даже при выключенном профилировании считаем счётчики для summary()
        pass
    frame = {}
    stack = _cur_stack()
    stack.append(frame)
    t0 = time.perf_counter()
    try:
        yield frame
    finally:
        wall = time.perf_counter() - t0
        try:
            stack.pop()
        except Exception:
            pass
        if stack:
            # вложенный замер добавляет свои счётчики в родительский
            for k, v in frame.items():
                stack[-1][k] = stack[-1].get(k, 0) + v
        counters = dict(frame)
        for k, v in extra.items():
            counters[k] = counters.get(k, 0) + (v if isinstance(v, int) else 1)
        record(name, wall, counters)


def summary():
    """Текстовая сводка: имя, число вызовов, суммарное/среднее время, счётчики."""
    lines = []
    with _LOCK:
        items = sorted(_STATS.items(), key=lambda kv: -kv[1]["wall"])
    for name, st in items:
        calls = st["calls"] or 1
        avg_ms = st["wall"] / calls * 1000.0
        cnt = " ".join("%s=%d" % (k, v) for k, v in sorted(st["counters"].items())
                       if v)
        lines.append("%-34s calls=%-4d total=%8.1f ms avg=%7.2f ms max=%7.2f ms %s"
                     % (name, st["calls"], st["wall"] * 1000.0, avg_ms,
                        st["max"] * 1000.0, cnt))
    return "\n".join(lines)


def stats():
    """Машиночитаемая сводка (для тестов и отчётов)."""
    with _LOCK:
        out = {}
        for name, st in _STATS.items():
            calls = st["calls"] or 1
            out[name] = {"calls": st["calls"],
                         "wall": st["wall"],
                         "avg": st["wall"] / calls,
                         "min": st["min"],
                         "max": st["max"],
                         "counters": dict(st["counters"])}
        return out


def read_profile_file(path=None):
    """Прочитать performance_profile.jsonl (для отчётов)."""
    p = Path(path) if path else profile_path()
    out = []
    if not p.exists():
        return out
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    except Exception:
        pass
    return out
