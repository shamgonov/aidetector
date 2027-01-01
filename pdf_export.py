# -*- coding: utf-8 -*-
"""PDF-экспорт отчётов без внешних зависимостей.

Задача 13.1: «Экспорт PDF» должен поддерживать кириллицу, A4, поля, перенос
длинных строк, несколько страниц, без горизонтального переполнения.

Реализация: минимальный собственный генератор PDF 1.4.
  * шрифт — TrueType из системы (Arial/DejaVu/…), встраивается целиком
    (FontFile2, сжатие zlib);
  * кодировка — Identity-H (2 байта на глиф), поэтому кириллица работает
    без WinAnsi-ограничений;
  * ToUnicode CMap — чтобы текст в PDF можно было копировать и искать;
  * перенос строк — по словам, с измерением ширины по hmtx;
  * страницы — A4 (595.28 x 841.89 pt), поля по умолчанию 18 мм.

Если TrueType-шрифт с кириллицей не найден — PdfBackendError с понятным
сообщением (станок не падает, предлагает HTML-экспорт как альтернативу).

Публичный API:
    pdf_backend_info() -> (bool, str)     — доступность и причина отказа
    find_cyrillic_font() -> Path | None   — путь к подходящему шрифту
    build_pdf(text, title="", ...) -> bytes
    extract_pdf_text(pdf_bytes) -> str    — обратное чтение (для тестов)
"""

import os
import re
import struct
import zlib
from pathlib import Path

A4_WIDTH = 595.28
A4_HEIGHT = 841.89
DEFAULT_MARGIN_MM = 18.0
MM_TO_PT = 72.0 / 25.4

# Кандидаты шрифтов: сначала явная настройка, потом системные.
FONT_CANDIDATES = (
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    r"C:\Windows\Fonts\times.ttf",
    r"C:\Windows\Fonts\tahoma.ttf",
    r"C:\Windows\Fonts\verdana.ttf",
    r"C:\Windows\Fonts\consola.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/Library/Fonts/Arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)

# Символы, которых обычно нет в шрифте, но которые встречаются в отчётах.
_CHAR_REPLACEMENTS = {
    "\u2500": "-",   # ─
    "\u2501": "-",   # ━
    "\u2015": "-",   # ―
    "\u2212": "-",   # −
    "\u2022": "-",   # •
    "\u00b7": "-",   # ·
    "\u2026": "...",  # …
    "\u2192": "->",  # →
    "\u21c4": "<->",  # ⇄
    "\u21af": "",     # ↯
    "\u2190": "<-",  # ←
    "\u2713": "v",   # ✓
    "\u00a0": " ",   # NBSP
}


class PdfBackendError(Exception):
    """PDF-бэкенд недоступен или текст невозможно отрисовать."""


# ------------------------------------------------------------------ TrueType

class TrueTypeFont:
    """Минимальный парсер TrueType: cmap (format 4), hmtx, hhea, head."""

    def __init__(self, path):
        self.path = Path(path)
        self.data = self.path.read_bytes()
        self._parse()

    def _parse(self):
        data = self.data
        if len(data) < 12:
            raise PdfBackendError("Файл шрифта слишком мал: %s" % self.path)
        if data[:4] == b"ttcf":
            raise PdfBackendError("TrueType Collection не поддерживается: %s" % self.path)
        sfnt, num = struct.unpack(">IH", data[:6])
        if sfnt == 0x4F54544F:  # 'OTTO' — CFF-контуры
            raise PdfBackendError("CFF-шрифт (OTTO) не поддерживается: %s" % self.path)
        if sfnt not in (0x00010000, 0x74727565):  # 'true'
            raise PdfBackendError("Не TrueType-шрифт: %s" % self.path)
        self.tables = {}
        for i in range(num):
            off = 12 + i * 16
            tag, _cs, offset, length = struct.unpack(">4sIII", data[off:off + 16])
            self.tables[tag.decode("latin-1")] = (offset, length)
        for need in ("head", "hhea", "hmtx", "cmap", "maxp"):
            if need not in self.tables:
                raise PdfBackendError("В шрифте нет таблицы %s: %s" % (need, self.path))
        head_off = self.tables["head"][0]
        self.units_per_em = struct.unpack(">H", data[head_off + 18:head_off + 20])[0] or 1000
        self.bbox = struct.unpack(">hhhh", data[head_off + 36:head_off + 44])
        hhea_off = self.tables["hhea"][0]
        self.ascender = struct.unpack(">h", data[hhea_off + 4:hhea_off + 6])[0]
        self.descender = struct.unpack(">h", data[hhea_off + 6:hhea_off + 8])[0]
        self.num_hmetrics = struct.unpack(">H", data[hhea_off + 34:hhea_off + 36])[0]
        self.num_glyphs = struct.unpack(">H", data[self.tables["maxp"][0] + 4:
                                                   self.tables["maxp"][0] + 6])[0]
        self.hmtx_off = self.tables["hmtx"][0]
        self._cmap4 = self._parse_cmap()
        self._adv_cache = {}

    def _parse_cmap(self):
        data = self.data
        off = self.tables["cmap"][0]
        _ver, n = struct.unpack(">HH", data[off:off + 4])
        best = None
        for i in range(n):
            pid, eid, so = struct.unpack(">HHI", data[off + 4 + i * 8: off + 12 + i * 8])
            sub = off + so
            fmt = struct.unpack(">H", data[sub:sub + 2])[0]
            if fmt != 4:
                continue
            score = 0
            if pid == 3 and eid == 1:
                score = 3
            elif pid == 0:
                score = 2
            elif pid == 3 and eid == 0:
                score = 1
            if score and (best is None or score > best[0]):
                best = (score, sub)
        if best is None:
            raise PdfBackendError("В шрифте нет Unicode cmap (format 4): %s" % self.path)
        sub = best[1]
        seg_count = struct.unpack(">H", data[sub + 6:sub + 8])[0] // 2
        end_off = sub + 14
        start_off = end_off + seg_count * 2 + 2
        delta_off = start_off + seg_count * 2
        range_off = delta_off + seg_count * 2
        segs = []
        for i in range(seg_count):
            end = struct.unpack(">H", data[end_off + i * 2:end_off + i * 2 + 2])[0]
            start = struct.unpack(">H", data[start_off + i * 2:start_off + i * 2 + 2])[0]
            delta = struct.unpack(">h", data[delta_off + i * 2:delta_off + i * 2 + 2])[0]
            ro = struct.unpack(">H", data[range_off + i * 2:range_off + i * 2 + 2])[0]
            segs.append((start, end, delta, ro, range_off + i * 2))
        return segs

    def gid(self, ch):
        """Glyph ID для символа (0 — .notdef)."""
        cp = ord(ch)
        if cp > 0xFFFF:
            return 0
        for start, end, delta, ro, ro_pos in self._cmap4:
            if start <= cp <= end:
                if ro == 0:
                    g = (cp + delta) & 0xFFFF
                else:
                    addr = ro_pos + ro + 2 * (cp - start)
                    if addr + 2 > len(self.data):
                        return 0
                    g = struct.unpack(">H", self.data[addr:addr + 2])[0]
                    if g:
                        g = (g + delta) & 0xFFFF
                return g
        return 0

    def has(self, ch):
        return self.gid(ch) != 0

    def advance(self, gid):
        """Ширина глифа в единицах шрифта (hmtx)."""
        hit = self._adv_cache.get(gid)
        if hit is not None:
            return hit
        idx = gid if gid < self.num_hmetrics else self.num_hmetrics - 1
        off = self.hmtx_off + idx * 4
        if off + 2 > len(self.data) or idx < 0:
            w = self.units_per_em // 2
        else:
            w = struct.unpack(">H", self.data[off:off + 2])[0]
        self._adv_cache[gid] = w
        return w

    def text_width(self, text, size):
        """Ширина строки в пунктах при кегле size."""
        total = 0
        for ch in text:
            total += self.advance(self.gid(ch))
        return total * size / float(self.units_per_em or 1000)


_FONT_CACHE = {}


def _load_font(path):
    key = str(path)
    font = _FONT_CACHE.get(key)
    if font is None:
        font = TrueTypeFont(path)
        _FONT_CACHE[key] = font
    return font


def find_cyrillic_font():
    """Первый доступный TrueType-шрифт с кириллицей (или None)."""
    env = os.environ.get("AIDETECTOR_PDF_FONT")
    candidates = ([env] if env else []) + list(FONT_CANDIDATES)
    for c in candidates:
        p = Path(c)
        try:
            if not p.is_file():
                continue
            font = _load_font(p)
        except Exception:
            continue
        if all(font.has(ch) for ch in ("А", "я", "ё", "«", "»", "—")):
            return p
    return None


def pdf_backend_info():
    """(доступно ли, причина). Причина — понятный текст для пользователя."""
    try:
        p = find_cyrillic_font()
    except Exception as exc:  # noqa: BLE001
        return False, "PDF недоступен: %s" % exc
    if p is None:
        return False, ("PDF недоступен: не найден системный TrueType-шрифт "
                       "с кириллицей (Arial/DejaVu/…). Установите шрифт или "
                       "используйте «Сохранить HTML» и печать в PDF (Ctrl+P).")
    return True, str(p)


# --------------------------------------------------------------- верстка

def sanitize_for_font(font, text):
    """Оставляет только символы, которые есть в шрифте; заменяет известные
    типографские знаки; эмодзи и прочее без глифа удаляет."""
    out = []
    for ch in str(text or ""):
        if ch == "\n":
            out.append(ch)
            continue
        if ch == "\t":
            out.append("    ")
            continue
        if ch == "\r":
            continue
        if font.has(ch):
            out.append(ch)
            continue
        repl = _CHAR_REPLACEMENTS.get(ch)
        if repl is not None:
            out.append(repl)
            continue
        # неизвестный символ (эмодзи и т.п.) — пропускаем
    return "".join(out)


def layout_lines(font, text, size, max_width):
    """Перенос текста по словам: список строк, каждая не шире max_width.
    Длинные «слова» режутся по символам (горизонтального переполнения нет)."""
    lines = []
    for para in str(text or "").splitlines():
        para = para.rstrip()
        if not para.strip():
            lines.append("")
            continue
        cur = ""
        for word in para.split(" "):
            cand = (cur + " " + word) if cur else word
            if font.text_width(cand, size) <= max_width:
                cur = cand
                continue
            if cur:
                lines.append(cur)
                cur = ""
            # слово длиннее строки — режем по символам
            piece = ""
            for ch in word:
                if font.text_width(piece + ch, size) <= max_width or not piece:
                    piece += ch
                else:
                    lines.append(piece)
                    piece = ch
            cur = piece
        if cur:
            lines.append(cur)
    return lines


# ------------------------------------------------------------------ PDF

def _hex_str(font, text):
    return "<" + "".join("%04X" % font.gid(ch) for ch in text) + ">"


def _to_unicode_cmap(font, chars):
    """ToUnicode CMap: gid -> unicode (BMP). Блоки по 100 записей."""
    pairs = []
    seen = set()
    for ch in chars:
        g = font.gid(ch)
        if g in seen:
            continue
        seen.add(g)
        pairs.append((g, ord(ch)))
    parts = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        "<0000> <FFFF>",
        "endcodespacerange",
    ]
    for i in range(0, len(pairs), 100):
        chunk = pairs[i:i + 100]
        parts.append("%d beginbfchar" % len(chunk))
        for g, cp in chunk:
            parts.append("<%04X> <%04X>" % (g, cp))
        parts.append("endbfchar")
    parts += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(parts) + "\n"


def _pdf_escape(s):
    return (str(s or "").replace("\\", "\\\\").replace("(", "\\(")
            .replace(")", "\\)"))


def build_pdf(text, title="", font_size=11.0, margin_mm=DEFAULT_MARGIN_MM,
              line_factor=1.35, page_width=A4_WIDTH, page_height=A4_HEIGHT):
    """Собирает PDF (bytes): A4, поля, перенос по словам, много страниц,
    кириллица. Бросает PdfBackendError, если шрифт недоступен."""
    font_path = find_cyrillic_font()
    if font_path is None:
        raise PdfBackendError(pdf_backend_info()[1])
    font = _load_font(font_path)
    size = float(font_size)
    margin = float(margin_mm) * MM_TO_PT
    max_width = page_width - 2 * margin
    line_height = size * float(line_factor)
    top_y = page_height - margin

    clean = sanitize_for_font(font, text)
    lines = layout_lines(font, clean, size, max_width)

    # страницы: список строк
    per_page = max(1, int((top_y - margin) // line_height))
    pages = []
    for i in range(0, len(lines), per_page):
        pages.append(lines[i:i + per_page])
    if not pages:
        pages = [[""]]

    # используемые символы (для ToUnicode и /W)
    chars = sorted({ch for ch in clean if ch != "\n"})
    gids = sorted({font.gid(ch) for ch in chars})
    scale = 1000.0 / float(font.units_per_em or 1000)
    w_parts = []
    for g in gids:
        w_parts.append("%d [%d]" % (g, int(round(font.advance(g) * scale))))
    w_array = "[%s]" % " ".join(w_parts) if w_parts else "[0 [500]]"

    content_streams = []
    for page_lines in pages:
        ops = ["BT", "/F1 %.2f Tf" % size,
               "1 0 0 1 %.2f %.2f Tm" % (margin, top_y - size)]
        first = True
        for ln in page_lines:
            if not first:
                ops.append("0 -%.2f Td" % line_height)
            first = False
            if ln:
                ops.append("%s Tj" % _hex_str(font, ln))
        ops.append("ET")
        content_streams.append("\n".join(ops) + "\n")

    # --- объекты
    objs = []          # список bytes (без "N 0 obj"/"endobj")

    def add(body):
        objs.append(body if isinstance(body, bytes) else body.encode("latin-1"))
        return len(objs)

    def stream(dict_extra, data):
        if isinstance(data, str):
            data = data.encode("latin-1")
        head = ("<< /Length %d %s >>\nstream\n" % (len(data), dict_extra)).encode("latin-1")
        return head + data + b"\nendstream"

    # 1 catalog, 2 pages (заполняются после)
    add(b"")  # 1
    add(b"")  # 2
    font_file = zlib.compress(font.data, 9)
    ff_id = add(stream("/Length1 %d /Filter /FlateDecode" % len(font.data), font_file))
    cmap_bytes = _to_unicode_cmap(font, chars).encode("latin-1")
    cmap_id = add(stream("", cmap_bytes))
    bbox = " ".join(str(int(round(v * scale))) for v in font.bbox)
    ascent = int(round(font.ascender * scale))
    descent = int(round(font.descender * scale))
    desc_id = add(
        "<< /Type /FontDescriptor /FontName /ArialMT /Flags 32 "
        "/FontBBox [%s] /ItalicAngle 0 /Ascent %d /Descent %d /CapHeight %d "
        "/StemV 80 /FontFile2 %d 0 R >>" % (bbox, ascent, descent, ascent, ff_id))
    fd_id = add(
        "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /ArialMT "
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
        "/FontDescriptor %d 0 R /CIDToGIDMap /Identity /DW 1000 /W %s >>"
        % (desc_id, w_array))
    font_id = add(
        "<< /Type /Font /Subtype /Type0 /BaseFont /ArialMT /Encoding /Identity-H "
        "/DescendantFonts [%d 0 R] /ToUnicode %d 0 R >>" % (fd_id, cmap_id))

    page_ids = []
    for content in content_streams:
        cid = add(stream("", content))
        pid = add(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] "
            "/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (page_width, page_height, font_id, cid))
        page_ids.append(pid)

    # Title в UTF-16BE (hex-строка) — кириллица не зависит от кодировки PDF
    title_hex = (b"\xfe\xff" + str(title or "").encode("utf-16-be")).hex().upper()
    info_id = add(
        "<< /Title <%s> /Producer (aidetector pdf_export) /Creator (aidetector) >>"
        % title_hex)

    objs[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[1] = ("<< /Type /Pages /Kids [%s] /Count %d >>" % (
        " ".join("%d 0 R" % p for p in page_ids), len(page_ids))).encode("latin-1")

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += ("%d 0 obj\n" % i).encode("latin-1")
        out += body
        out += b"\nendobj\n"
    xref_pos = len(out)
    out += ("xref\n0 %d\n" % (len(objs) + 1)).encode("latin-1")
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += ("%010d 00000 n \n" % off).encode("latin-1")
    out += ("trailer\n<< /Size %d /Root 1 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objs) + 1, info_id, xref_pos)).encode("latin-1")
    return bytes(out)


def extract_pdf_text(pdf_bytes):
    """Обратное чтение текста из PDF, созданного build_pdf (для тестов и
    самопроверки). Разбирает ToUnicode CMap и hex-строки в BT..ET."""
    data = bytes(pdf_bytes)
    gid_to_char = {}
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, flags=re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]{4})>\s*<([0-9A-Fa-f]{4})>", block):
            gid = int(m.group(1), 16)
            cp = int(m.group(2), 16)
            gid_to_char[gid] = chr(cp)
    out = []
    for block in re.findall(rb"BT(.*?)ET", data, flags=re.S):
        for m in re.finditer(rb"<([0-9A-Fa-f]+)>\s*Tj", block):
            hx = m.group(1).decode("ascii")
            for i in range(0, len(hx), 4):
                gid = int(hx[i:i + 4], 16)
                out.append(gid_to_char.get(gid, ""))
        out.append("\n")
    return "".join(out)
