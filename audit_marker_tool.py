# -*- coding: utf-8 -*-
"""AST-аудит marker_tool.py.

Проверяет:
  1. Каждая ссылка self.<имя> существует: метод класса App, атрибут класса
     или атрибут, присваиваемый где-то в классе (self.<имя> = ...).
  2. Каждый вызов self.<имя>(...) — это реальный метод класса App.
  3. Ни одна глобальная переменная модуля (включая _kb модуля keyboard)
     не присваивается внутри функций без объявления global.
Вывод: отчёт метод/атрибут -> строки использования -> есть/нет.
"""
import ast
import io
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PATH = Path(__file__).resolve().parent / "marker_tool.py"
src = PATH.read_text(encoding="utf-8")
tree = ast.parse(src, filename=str(PATH))

errors = []
warnings = []

# ---------------------------------------------------------------- класс App
app = None
for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name == "App":
        app = node
        break
if app is None:
    print("КРИТИЧНО: класс App не найден")
    sys.exit(1)

methods = {}          # имя -> lineno определения
for n in app.body:
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
        methods[n.name] = n.lineno

class_attrs = set()   # присваивания прямо в теле класса (base_win = None и т.п.)
for n in app.body:
    if isinstance(n, ast.Assign):
        for t in n.targets:
            if isinstance(t, ast.Name):
                class_attrs.add(t.id)

assigned_attrs = {}   # имя -> список строк присваивания self.имя = ...
for n in ast.walk(app):
    if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) \
            and isinstance(n.value, ast.Name) and n.value.id == "self":
        assigned_attrs.setdefault(n.attr, []).append(n.lineno)

# ---------------------------------------------------------------- чтения self.X
reads = {}            # имя -> список (lineno, kind) kind: 'call' | 'attr'
for n in ast.walk(app):
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "self":
        reads.setdefault(n.func.attr, []).append((n.func.lineno, "call"))
    elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load) \
            and isinstance(n.value, ast.Name) and n.value.id == "self":
        reads.setdefault(n.attr, []).append((n.lineno, "attr"))

# Убираем дубли: вызов self.X() даёт и 'call', и 'attr' — оставим только call.
for name in list(reads):
    kinds = [k for _, k in reads[name]]
    if "call" in kinds:
        reads[name] = [(ln, k) for ln, k in reads[name] if k == "call"]

known = set(methods) | set(assigned_attrs) | class_attrs

print("=" * 72)
print("АУДИТ self.X ССЫЛОК В КЛАССЕ App")
print("=" * 72)
print("Методов класса: %d, атрибутов класса: %d, присваиваемых self.*: %d"
      % (len(methods), len(class_attrs), len(assigned_attrs)))
print()

missing = []
for name in sorted(reads):
    sites = reads[name]
    if name in known:
        where = []
        if name in methods:
            where.append("метод L%d" % methods[name])
        if name in assigned_attrs:
            where.append("присваивание L%s" % ",".join(map(str, assigned_attrs[name])))
        if name in class_attrs:
            where.append("атрибут класса")
        status = "ЕСТЬ (%s)" % "; ".join(where)
    else:
        status = "НЕТ — ОТСЮДА БУДЕТ AttributeError"
        missing.append((name, sites))
        status = "ОТСУТСТВУЕТ"
    lines = ",".join(str(ln) for ln, _ in sites)
    print("self.%-24s -> строки [%s]: %s" % (name, lines, status))

print()
if missing:
    print("ОШИБКИ (нет в классе):")
    for name, sites in missing:
        print("  self.%s — строки %s" % (name, [ln for ln, _ in sites]))
        errors.append("missing self.%s" % name)
else:
    print("ОК: все self.X ссылки разрешимы (метод/атрибут класса/присваивание).")

# Вызовы несуществующих методов отдельно (self.X() где X не метод и не атрибут)
bad_calls = []
for n in ast.walk(app):
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
            and isinstance(n.func.value, ast.Name) and n.func.value.id == "self":
        nm = n.func.attr
        if nm not in methods and nm not in assigned_attrs and nm not in class_attrs:
            bad_calls.append((nm, n.lineno))
if bad_calls:
    print("ОШИБКИ вызовов:")
    for nm, ln in bad_calls:
        print("  self.%s(...) — строка %d: метод не найден" % (nm, ln))
        errors.append("bad call self.%s L%d" % (nm, ln))
else:
    print("ОК: все вызовы self.X(...) указывают на реальные методы/атрибуты.")

# ---------------------------------------------------------------- глобалы
mod_globals = set()
for n in tree.body:
    if isinstance(n, (ast.Import, ast.ImportFrom)):
        for a in n.names:
            mod_globals.add(a.asname or a.name.split(".")[0])
    elif isinstance(n, ast.Assign):
        for t in n.targets:
            if isinstance(t, ast.Name):
                mod_globals.add(t.id)
    elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
        mod_globals.add(n.target.id)

print()
print("=" * 72)
print("АУДИТ ПРИСВАИВАНИЙ ГЛОБАЛЬНЫХ ПЕРЕМЕННЫХ БЕЗ global")
print("=" * 72)
print("Глобалов модуля: %d (включая _kb)" % len(mod_globals))

global_violations = []
for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
    declared = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Global):
            declared |= set(n.names)
    for n in ast.walk(fn):
        targets = []
        if isinstance(n, ast.Assign):
            targets = [t for t in n.targets if isinstance(t, ast.Name)]
        elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
            if isinstance(n.target, ast.Name):
                targets = [n.target]
        for t in targets:
            if t.id in mod_globals and t.id not in declared:
                global_violations.append((fn.name, t.id, n.lineno))

if global_violations:
    print("ОШИБКИ:")
    for fname, gname, ln in global_violations:
        print("  %s(): присваивание %r без global — строка %d" % (fname, gname, ln))
        errors.append("global %s in %s L%d" % (gname, fname, ln))
else:
    print("ОК: глобальные переменные модуля (включая _kb) нигде не "
          "присваиваются внутри функций без global.")

# Отдельно: _kb только читается?
kb_writes = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Assign)
             for t in n.targets
             if isinstance(t, ast.Name) and t.id == "_kb"]
kb_writes_in_funcs = []
for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == "_kb":
                    kb_writes_in_funcs.append((fn.name, n.lineno))
print("Присваиваний _kb всего: %d (на уровне модуля: %d, внутри функций: %d)"
      % (len(kb_writes), len([l for l in kb_writes if l < 40]), len(kb_writes_in_funcs)))
if kb_writes_in_funcs:
    for fname, ln in kb_writes_in_funcs:
        print("  ПОД ОЗНАКОМ: %s(): _kb = ... строка %d" % (fname, ln))

# ---------------------------------------------------------------- ключевые атрибуты
print()
print("=" * 72)
print("КОНТРОЛЬ КЛЮЧЕВЫХ АТРИБУТОВ (создаются до первого использования)")
print("=" * 72)
for attr in ("hint_bar", "base_win", "report_items", "report_labels",
             "on_escape", "_on_escape", "_manual_clip"):
    in_methods = attr in methods
    a_lines = assigned_attrs.get(attr, [])
    r_lines = [ln for ln, _ in reads.get(attr, [])]
    print("self.%-16s метод=%s присваивания=%s использования=%s"
          % (attr, in_methods, a_lines or "—", r_lines or "—"))

print()
if errors:
    print("ИТОГ: ОШИБОК — %d" % len(errors))
    sys.exit(1)
print("ИТОГ: ОШИБОК НЕТ. Аудит пройден.")