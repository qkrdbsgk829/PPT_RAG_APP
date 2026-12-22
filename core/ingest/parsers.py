"""파일 형식별 텍스트 추출 → 검색 단위(청크) 목록.

각 파서는 ParseResult 를 돌려준다. units 의 locator 는 원문 위치(slide:3, sheet:매출!A1:F31, page:2 …).
이미지·스캔 PDF 처럼 글자가 거의 없는 파일은 needs_vision=True 로 표시해 두고,
Claude 키가 연결되면 Vision 으로 설명 텍스트를 만든다 (TODO P2).
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

from core.config import source_taxonomy

MAX_CHARS = 1800        # 청크 1개 최대 길이 (한글 기준 대략 1,000토큰)
XLSX_ROWS = 30          # 표를 나눌 때 묶을 행 수


@dataclass
class Unit:
    locator: str
    text: str
    section: str | None = None


@dataclass
class ParseResult:
    units: list[Unit] = field(default_factory=list)
    title: str | None = None            # 문서 안에서 찾은 제목 (있으면 분류 제안에 사용)
    pages: int | None = None
    needs_vision: bool = False
    warnings: list[str] = field(default_factory=list)


LEGACY_EXT = {".ppt": ".pptx", ".xls": ".xlsx", ".doc": ".docx"}


def legacy_hint(filename: str) -> str | None:
    """구형 Office 형식이면 변환 안내 문구, 아니면 None."""
    ext = Path(filename).suffix.lower()
    return f"구형 {ext} 는 읽을 수 없습니다. {LEGACY_EXT[ext]} 로 저장한 뒤 올려주세요." if ext in LEGACY_EXT else None


def detect_format(filename: str) -> str | None:
    ext = Path(filename).suffix.lower()
    for f in source_taxonomy()["formats"]:
        if ext in f["extensions"]:
            return f["code"]
    return None


def supported_extensions() -> list[str]:
    return [e.lstrip(".") for f in source_taxonomy()["formats"] for e in f["extensions"]]


def _split(text: str, limit: int = MAX_CHARS) -> list[str]:
    """긴 텍스트를 문단 경계로 나눈다."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts, buf = [], ""
    for para in text.split("\n"):
        while len(para) > limit:
            if buf:
                parts.append(buf.strip()); buf = ""
            parts.append(para[:limit]); para = para[limit:]
        if len(buf) + len(para) + 1 > limit:
            parts.append(buf.strip()); buf = ""
        buf += para + "\n"
    if buf.strip():
        parts.append(buf.strip())
    return parts


# ------------------------------------------------------------
# PPTX
# ------------------------------------------------------------
def _shape_texts(shape) -> list[str]:
    out = []
    if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
        out.append(shape.text_frame.text.strip())
    if getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                out.append(" | ".join(cells))
    if shape.shape_type == 6:  # GROUP
        for s in shape.shapes:
            out += _shape_texts(s)
    return out


def parse_pptx(data: bytes) -> ParseResult:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    res = ParseResult(pages=len(prs.slides))
    empty = 0
    for n, slide in enumerate(prs.slides, start=1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        if n == 1 and title:
            res.title = title
        lines = []
        for shape in slide.shapes:
            lines += _shape_texts(shape)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            lines.append("[노트] " + slide.notes_slide.notes_text_frame.text.strip())
        body = "\n".join(lines).strip()
        if len(body) < 20:
            empty += 1
        if not body:
            continue
        for i, part in enumerate(_split(f"슬라이드 {n}: {title}\n{body}" if title else f"슬라이드 {n}\n{body}")):
            res.units.append(Unit(f"slide:{n}" + (f"#{i + 1}" if i else ""), part, title or None))
    if prs.slides and empty / len(prs.slides) > 0.5:
        res.needs_vision = True
        res.warnings.append(f"슬라이드 {empty}/{len(prs.slides)}장에 글자가 거의 없습니다 (도식 위주 → Vision 필요).")
    return res


# ------------------------------------------------------------
# XLSX / CSV
# ------------------------------------------------------------
def _rows_to_units(sheet: str, rows: list[list[str]], res: ParseResult) -> None:
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return
    header, body = rows[0], rows[1:]
    res.units.append(Unit(
        f"sheet:{sheet}!summary",
        f"시트 '{sheet}' — {len(body)}행 × {len(header)}열\n열: {', '.join(h for h in header if h)}",
        sheet,
    ))
    for start in range(0, len(body), XLSX_ROWS):
        block = body[start:start + XLSX_ROWS]
        lines = [" | ".join(header)] + [" | ".join(r) for r in block]
        for part in _split("\n".join(lines)):
            res.units.append(Unit(f"sheet:{sheet}!R{start + 2}-R{start + 1 + len(block)}", part, sheet))


def parse_xlsx(data: bytes, filename: str) -> ParseResult:
    res = ParseResult()
    if filename.lower().endswith(".csv"):
        import csv

        text = data.decode("utf-8-sig", errors="replace")
        _rows_to_units("csv", [list(r) for r in csv.reader(io.StringIO(text))], res)
        return res
    if filename.lower().endswith(".xls"):
        res.warnings.append("구형 .xls 는 지원하지 않습니다. .xlsx 로 저장해 다시 올려주세요.")
        return res
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    res.pages = len(wb.sheetnames)
    for ws in wb.worksheets:
        rows = [["" if v is None else str(v).strip() for v in row] for row in ws.iter_rows(values_only=True)]
        _rows_to_units(ws.title, rows, res)
    return res


# ------------------------------------------------------------
# DOCX
# ------------------------------------------------------------
def parse_docx(data: bytes, filename: str) -> ParseResult:
    res = ParseResult()
    if filename.lower().endswith(".doc"):
        res.warnings.append("구형 .doc 는 지원하지 않습니다. .docx 로 저장해 다시 올려주세요.")
        return res
    import docx

    d = docx.Document(io.BytesIO(data))
    path: list[str] = []
    buf: list[str] = []

    def flush():
        text = "\n".join(buf).strip()
        if text:
            head = " > ".join(path)
            for part in _split(f"{head}\n{text}" if head else text):
                res.units.append(Unit(f"heading:{head or '(본문)'}", part, head or None))
        buf.clear()

    for p in d.paragraphs:
        style = (p.style.name or "").lower() if p.style is not None else ""
        if style.startswith("heading") or style.startswith("제목") or style == "title":
            flush()
            level = int(style.split()[-1]) if style.split()[-1].isdigit() else 1
            path[:] = path[: level - 1] + [p.text.strip()]
            if res.title is None and p.text.strip():
                res.title = p.text.strip()
        elif p.text.strip():
            buf.append(p.text.strip())
    flush()
    for ti, table in enumerate(d.tables, start=1):
        rows = [" | ".join(c.text.strip().replace("\n", " ") for c in r.cells) for r in table.rows]
        for part in _split("\n".join(rows)):
            res.units.append(Unit(f"table:{ti}", part, f"표 {ti}"))
    return res


# ------------------------------------------------------------
# PDF
# ------------------------------------------------------------
def parse_pdf(data: bytes) -> ParseResult:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    res = ParseResult(pages=len(reader.pages))
    if reader.metadata and reader.metadata.title:
        res.title = str(reader.metadata.title)
    empty = 0
    for n, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if len(text) < 30:
            empty += 1
            continue
        for i, part in enumerate(_split(text)):
            res.units.append(Unit(f"page:{n}" + (f"#{i + 1}" if i else ""), part))
    if reader.pages and empty / len(reader.pages) > 0.5:
        res.needs_vision = True
        res.warnings.append(f"{empty}/{len(reader.pages)}쪽에서 글자를 거의 못 읽었습니다 (스캔 PDF → Vision 필요).")
    return res


# ------------------------------------------------------------
# NOTE (.md/.txt) / IMAGE
# ------------------------------------------------------------
def parse_text(data: bytes) -> ParseResult:
    text = data.decode("utf-8-sig", errors="replace")
    res = ParseResult()
    first = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), None)
    res.title = first[:80] if first else None
    for i, part in enumerate(_split(text), start=1):
        res.units.append(Unit(f"para:{i}", part))
    return res


def parse(fmt: str, data: bytes, filename: str) -> ParseResult:
    try:
        if fmt == "PPTX":
            if filename.lower().endswith(".ppt"):
                return ParseResult(warnings=["구형 .ppt 는 지원하지 않습니다. .pptx 로 저장해 다시 올려주세요."])
            return parse_pptx(data)
        if fmt == "XLSX":
            return parse_xlsx(data, filename)
        if fmt == "DOCX":
            return parse_docx(data, filename)
        if fmt == "PDF":
            return parse_pdf(data)
        if fmt == "NOTE":
            return parse_text(data)
        if fmt == "IMAGE":
            return ParseResult(needs_vision=True, warnings=["이미지는 Claude Vision 연결 후 텍스트로 변환됩니다. 지금은 원본만 보관합니다."])
    except Exception as e:  # 손상 파일 등: 원본은 보관하고 경고만 남긴다
        return ParseResult(warnings=[f"내용을 읽지 못했습니다: {type(e).__name__}: {e}"])
    return ParseResult(warnings=[f"지원하지 않는 형식: {fmt}"])
