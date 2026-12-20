"""An EDGAR filing's HTML as pages of raw text and data tables: a port of Graam harmony's
``graam.ingest.html_layer.html_pages`` (stdlib ``html.parser`` only), unchanged but for what the
card readers do not use, so the 10-D and 424B readers here see exactly the pages harmony's do.

* **Pages** come from the filing's own print page breaks (``page-break-before|after``); a file with
  none is cut into pages of about ``TEXT_PAGE_CHAR_TARGET`` characters.
* **raw**: one line per text line and one line per table cell, row by row.
* **tables**: one entry per data table, ``rows`` the cells as filed on the table's value columns,
  ``header_row_count`` the header rows above them.

Deterministic: no model is called anywhere.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

#: harmony's ``text_layer.TEXT_PAGE_CHAR_TARGET``.
TEXT_PAGE_CHAR_TARGET = 8000

_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9_\-]+)", re.I)
# An EDGAR archive document keeps the submission's SGML envelope (`<DOCUMENT><TYPE>424B2
# <SEQUENCE>1 <FILENAME>… <TEXT>`) around the HTML; its fields would otherwise read as body text.
_SEC_ENVELOPE_HEAD = re.compile(r"\A\s*<DOCUMENT>.*?<TEXT>", re.I | re.S)
_SEC_ENVELOPE_TAIL = re.compile(r"</TEXT>\s*</DOCUMENT>\s*\Z", re.I)


def decode_html(data: Union[bytes, str]) -> str:
    """Bytes → text: the declared charset, else UTF-8, else Windows-1252 (EDGAR's legacy default).

    The SEC submission envelope, when present, is removed."""
    if isinstance(data, str):
        text = data
    else:
        text = None
        declared = _META_CHARSET.search(data[:4096])
        candidates = [declared.group(1).decode("ascii", "ignore")] if declared else []
        for encoding in candidates + ["utf-8"]:
            try:
                text = data.decode(encoding)
                break
            except (LookupError, UnicodeDecodeError):
                continue
        if text is None:
            text = data.decode("cp1252", errors="replace")
    text = text.lstrip("﻿")
    if text.lstrip()[:10].upper() == "<DOCUMENT>":
        text = _SEC_ENVELOPE_HEAD.sub("", text, count=1)
        text = _SEC_ENVELOPE_TAIL.sub("", text)
    return text


_HEAD_OPEN = re.compile(r"<head(?:\s[^>]*)?>", re.I)



def chunk_text_into_pages(text: str, chars_per_page: int = TEXT_PAGE_CHAR_TARGET) -> list:
    """Split `text` into pages of at most `chars_per_page` chars each.

    Prefers a line boundary in the back half of each page so paragraphs
    don't get sliced mid-line. Always returns at least one entry, even
    for empty text (so `parsed_data["pages"]` is never empty — every
    downstream reader assumes `pages[0]` exists).
    """
    if not text:
        return [""]
    if len(text) <= chars_per_page:
        return [text]
    pages: list = []
    pos = 0
    n = len(text)
    # Don't shrink a page below this fraction of the target when seeking
    # a newline — otherwise a stretch of one-line text would balloon to
    # many tiny pages.
    min_break = int(chars_per_page * 0.5)
    while pos < n:
        end = min(pos + chars_per_page, n)
        if end < n:
            nl = text.rfind("\n", pos + min_break, end)
            if nl >= 0:
                end = nl + 1  # include the newline in the prior page
        pages.append(text[pos:end])
        pos = end
    return pages



# --------------------------------------------------------------------------- parsing

_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "body", "center", "dd", "div", "dl", "dt",
        "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header",
        "hr", "li", "main", "nav", "ol", "p", "pre", "section", "ul",
    }
)  # fmt: skip
_TABLE_TAGS = frozenset({"table", "tr", "td", "th", "thead", "tbody", "tfoot", "caption"})
_SKIP_TAGS = frozenset({"script", "style", "head", "title", "noscript", "template", "ix:header"})
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)
_BOLD_TAGS = frozenset({"b", "strong"})

_BREAK_BEFORE = re.compile(r"(?:page-)?break-before\s*:\s*(?:always|page)", re.I)
_BREAK_AFTER = re.compile(r"(?:page-)?break-after\s*:\s*(?:always|page)", re.I)
_BOLD_STYLE = re.compile(r"font-weight\s*:\s*(?:bold|[6-9]00)|font\s*:[^;\"]*\bbold\b", re.I)
_UNBOLD_STYLE = re.compile(r"font-weight\s*:\s*(?:normal|[1-4]00)", re.I)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.I)
_CASE_STYLE = re.compile(r"text-transform\s*:\s*(uppercase|lowercase|none)", re.I)
#: A left offset in a style — ``padding-left: 0.5in`` / ``margin-left: 30.25pt``. A TOC states an
#: entry's level only this way (EDGAR TOCs carry no anchors and no list markup).
_LEFT_OFFSET = re.compile(
    r"(?<![\w-])(?:padding|margin)-left\s*:\s*(-?[\d.]+)\s*(in|pt|px|em|cm|mm)?", re.I
)
_POINTS_PER = {"in": 72.0, "pt": 1.0, "px": 0.75, "em": 12.0, "cm": 72 / 2.54, "mm": 72 / 25.4}
_WS = re.compile(r"[ \t\r\n\f\v    ​]+")

#: A line break inside a text block (``<br>``, or a block element nested in a table cell).
_NEWLINE = "\n"


@dataclass
class _El:
    """An open element's inherited state. ``None`` = not set here, inherit from the parent."""

    tag: str
    bold: Optional[bool] = None
    upper: Optional[bool] = None
    hidden: bool = False
    break_after: bool = False


def _left_offset_pt(style: str) -> float:
    """The left padding + margin a style sets, in points (0 when it sets none)."""
    total = 0.0
    for value, unit in _LEFT_OFFSET.findall(style or ""):
        try:
            total += float(value) * _POINTS_PER.get((unit or "px").lower(), 0.75)
        except ValueError:
            continue
    return total


@dataclass
class _Cell:
    runs: List[Tuple[str, bool]] = field(default_factory=list)
    colspan: int = 1
    header: bool = False
    #: Left offset of the cell's text in points: the cell's own padding/margin plus that of the
    #: elements opened inside it before its first text. A TOC entry's level is this indent.
    indent: float = 0.0

    def lines(self) -> List[str]:
        return _lines_of(self.runs)


@dataclass
class _Table:
    rows: List[List[_Cell]] = field(default_factory=list)
    cell: Optional[_Cell] = None

    def start_row(self) -> None:
        self.cell = None
        self.rows.append([])

    def start_cell(self, colspan: int, header: bool, indent: float = 0.0) -> _Cell:
        if not self.rows:
            self.rows.append([])
        self.cell = _Cell(colspan=max(1, colspan), header=header, indent=indent)
        self.rows[-1].append(self.cell)
        return self.cell


@dataclass
class _Block:
    """One page element in reading order: a text block or a top-level table."""

    raw: List[str]
    markdown: str
    table: Optional[Dict[str, Any]] = None
    #: A layout segment of a ``<table>`` (read as text) — the title and the top header rows that
    #: ``_segments`` cut from the data below them, so its FIRST line is that table's title.
    table_head: bool = False


@dataclass
class HtmlPage:
    raw: str
    markdown: str
    tables: List[Dict[str, Any]]


def _norm(text: str) -> str:
    return _WS.sub(" ", text)


def _lines_of(runs: Sequence[Tuple[str, bool]]) -> List[str]:
    out: List[str] = []
    line = ""
    for text, _bold in runs:
        if text == _NEWLINE:
            out.append(line)
            line = ""
        else:
            line += text
    out.append(line)
    return [s for s in (" ".join(x.split()) for x in out) if s]


def _markdown_of(runs: Sequence[Tuple[str, bool]]) -> str:
    """Lines of a text block as markdown: contiguous bold runs wrapped ``**…**``."""
    lines: List[List[Tuple[str, bool]]] = [[]]
    for text, bold in runs:
        if text == _NEWLINE:
            lines.append([])
        else:
            lines[-1].append((text, bold))
    out: List[str] = []
    for line in lines:
        groups: List[Tuple[str, bool]] = []
        for text, bold in line:
            if groups and groups[-1][1] == bold:
                groups[-1] = (groups[-1][0] + text, bold)
            else:
                groups.append((text, bold))
        rendered = ""
        for text, bold in groups:
            if bold and text.strip():
                lead = " " if text[:1].isspace() else ""
                tail = " " if text[-1:].isspace() else ""
                rendered += f"{lead}**{' '.join(text.split())}**{tail}"
            else:
                rendered += text
        rendered = " ".join(rendered.split())
        if rendered:
            out.append(rendered)
    return "\n".join(out)


class _Reader(HTMLParser):
    """One pass over the document → pages of blocks. Tolerant of EDGAR's unclosed ``<P>`` /
    ``<FONT>`` tags: block boundaries come from the tags themselves, and the element stack is
    only consulted for inherited state (bold, hidden, a pending page-break-after)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pages: List[List[_Block]] = [[]]
        self.saw_break = False
        self._stack: List[_El] = []
        self._skip = 0
        self._runs: List[Tuple[str, bool]] = []
        self._tables: List[_Table] = []
        self._pending_break = False

    # -- inherited state ------------------------------------------------------------------
    def _bold(self) -> bool:
        return next((el.bold for el in reversed(self._stack) if el.bold is not None), False)

    def _upper(self) -> bool:
        return next((el.upper for el in reversed(self._stack) if el.upper is not None), False)

    def _hidden(self) -> bool:
        return self._skip > 0 or any(el.hidden for el in self._stack)

    # -- emitting -------------------------------------------------------------------------
    def _target(self) -> List[Tuple[str, bool]]:
        if self._tables and self._tables[-1].cell is not None:
            return self._tables[-1].cell.runs
        return self._runs

    def _newline(self) -> None:
        target = self._target()
        if target and target[-1][0] != _NEWLINE:
            target.append((_NEWLINE, False))

    def _flush_text(self) -> None:
        if self._tables:
            self._newline()
            return
        runs, self._runs = self._runs, []
        raw = _lines_of(runs)
        if raw:
            self.pages[-1].append(_Block(raw=raw, markdown=_markdown_of(runs)))

    def _new_page(self) -> None:
        if self._tables:
            self._pending_break = True  # a break inside a table lands after the table
            return
        self._flush_text()
        self.pages.append([])
        self.saw_break = True

    # -- HTMLParser hooks -----------------------------------------------------------------
    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            if tag not in _VOID_TAGS:
                self._skip += 1
            return
        attr = {k.lower(): (v or "") for k, v in attrs}
        style = attr.get("style", "")
        hidden = bool(_HIDDEN_STYLE.search(style)) or "hidden" in attr
        if not self._hidden() and _BREAK_BEFORE.search(style):
            self._new_page()
        break_after = bool(_BREAK_AFTER.search(style))

        if tag == "p" and self._stack and self._stack[-1].tag == "p":
            self._pop_to("p")
        if tag in _TABLE_TAGS and not self._hidden():
            self._table_start(tag, attr)
        else:
            cell = self._tables[-1].cell if self._tables else None
            if cell is not None and not cell.runs and style:
                # A <p style="margin-left: …"> inside a cell indents the cell's text as much as
                # the cell's own padding does.
                cell.indent += _left_offset_pt(style)
            if tag in _BLOCK_TAGS or tag == "br":
                if tag == "br" or (self._tables and tag != "hr"):
                    self._newline()
                else:
                    self._flush_text()

        if tag in _VOID_TAGS:
            if break_after and not self._hidden():
                self._new_page()
            return
        el = _El(tag, hidden=hidden, break_after=break_after)
        if tag in _BOLD_TAGS or _BOLD_STYLE.search(style):
            el.bold = True
        elif _UNBOLD_STYLE.search(style):
            el.bold = False
        case = _CASE_STYLE.search(style)
        if case:
            el.upper = case.group(1).lower() == "uppercase"
        self._stack.append(el)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if tag in _VOID_TAGS:
            return
        if not any(el.tag == tag for el in self._stack):
            return
        hidden_before = self._hidden()
        break_after = self._pop_to(tag)
        if tag in _TABLE_TAGS and not hidden_before:
            self._table_end(tag)
        elif tag in _BLOCK_TAGS:
            if self._tables:
                self._newline()
            else:
                self._flush_text()
        if break_after and not self._hidden():
            self._new_page()

    def handle_data(self, data: str) -> None:
        if self._hidden() or not data:
            return
        text = _norm(data)
        if text:
            self._target().append((text.upper() if self._upper() else text, self._bold()))

    # -- the element stack ----------------------------------------------------------------
    def _pop_to(self, tag: str) -> bool:
        """Pop through the innermost open ``tag``; True if any popped element breaks after."""
        brk = False
        while self._stack:
            el = self._stack.pop()
            brk = brk or el.break_after
            if el.tag == tag:
                break
        return brk

    # -- tables ---------------------------------------------------------------------------
    def _table_start(self, tag: str, attr: Dict[str, str]) -> None:
        if tag == "table":
            if not self._tables:
                self._flush_text()
            self._tables.append(_Table())
            return
        if not self._tables:
            return
        table = self._tables[-1]
        if tag == "tr":
            table.start_row()
        elif tag in ("td", "th"):
            try:
                span = int((attr.get("colspan") or "1").strip() or 1)
            except ValueError:
                span = 1
            table.start_cell(
                min(span, 50), header=(tag == "th"), indent=_left_offset_pt(attr.get("style", ""))
            )

    def _table_end(self, tag: str) -> None:
        if not self._tables:
            return
        if tag in ("td", "th"):
            self._tables[-1].cell = None
            return
        if tag != "table":
            return
        table = self._tables.pop()
        if self._tables:
            # A table nested in a cell reads as that cell's text, row by row.
            target = self._target()
            for row in table.rows:
                cells = [" ".join(c.lines()) for c in row]
                line = " ".join(c for c in cells if c)
                if line:
                    target.append((_NEWLINE, False))
                    target.append((line, False))
            target.append((_NEWLINE, False))
            return
        self.pages[-1].extend(_table_blocks(table))
        if self._pending_break:
            self._pending_break = False
            self._new_page()

    def finish(self) -> List[List[_Block]]:
        self.close()
        while self._tables:
            self._table_end("table")
        self._flush_text()
        return self.pages


# --------------------------------------------------------------------------- tables

# A numeric VALUE as filed: 1,234 · $14,278,000 · 2.222% · (1.5) · -3 · 0.000%.
_NUMERIC = re.compile(r"^[\$\(\-–−]*\d[\d,]*(?:\.\d+)?\s*%?\)?(?:\(\d+\))?$")
# Currency / sign fragments EDGAR files in a cell of their own, beside the number they belong to.
_LEADING_FRAGMENTS = {"$", "(", "$(", "($"}
_TRAILING_FRAGMENTS = {")", "%", ")%", "%)", "x", "bps"}
# A footnote reference filed in its own cell after a value — `$774,426,000` | `(4)`.
_FOOTNOTE_REF = re.compile(r"^(?:\(\d{1,2}\))+$")


def _is_numeric(text: str) -> bool:
    return bool(_NUMERIC.match(text.replace(" ", "")))


def _merge_fragments(cells: List[str]) -> List[str]:
    """Join ``$`` / ``(`` onto the next filled cell and ``%`` / ``)`` onto the previous one."""
    cells = list(cells)
    for i, text in enumerate(cells):
        if text in _LEADING_FRAGMENTS:
            for j in range(i + 1, len(cells)):
                if cells[j]:
                    cells[j] = text + cells[j]
                    cells[i] = ""
                    break
    for i, text in enumerate(cells):
        footnote = bool(_FOOTNOTE_REF.match(text))
        if text in _TRAILING_FRAGMENTS or footnote:
            for j in range(i - 1, -1, -1):
                if cells[j]:
                    # A footnote joins a VALUE only; after a label it is the label's own column.
                    if not footnote or _is_numeric(cells[j]):
                        cells[j] = cells[j] + text
                        cells[i] = ""
                    break
    return cells


@dataclass
class _Row:
    """One table row on the expanded grid (a ``colspan`` cell fills its first column)."""

    cells: List[str]
    #: ``(first, end, text)`` per filled cell — the grid columns the cell spans.
    spans: List[Tuple[int, int, str]]
    #: The filled cells' text lines, for the raw rendering.
    raw: List[List[str]]
    #: The first filled cell's left indent in points (``_Cell.indent``).
    indent: float = 0.0


def _expand(table: _Table) -> List[_Row]:
    rows: List[_Row] = []
    for row in table.rows:
        cells: List[str] = []
        lines: List[List[str]] = []
        for cell in row:
            cell_lines = cell.lines()
            cells.append(" ".join(cell_lines))
            lines.append(cell_lines)
            cells.extend([""] * (cell.colspan - 1))
        merged = _merge_fragments(cells)
        if not any(merged):
            continue
        spans: List[Tuple[int, int, str]] = []
        raw: List[List[str]] = []
        indent = next((c.indent for c, ls in zip(row, lines) if ls), 0.0)
        pos = 0
        for cell, cell_lines in zip(row, lines):
            text = merged[pos]
            if text:
                spans.append((pos, pos + cell.colspan, text))
                # A cell's own line breaks are kept unless a fragment was joined onto it.
                raw.append(cell_lines if " ".join(cell_lines) == text else [text])
            pos += cell.colspan
        rows.append(_Row(cells=merged, spans=spans, raw=raw, indent=indent))
    width = max((len(r.cells) for r in rows), default=0)
    for r in rows:
        r.cells.extend([""] * (width - len(r.cells)))
    return rows


def _is_label_row(row: _Row) -> bool:
    return not any(_is_numeric(c) for c in row.cells[1:] if c)


def _is_title_row(row: _Row) -> bool:
    """A lone label cell that names the table: it starts at the left edge or spans most of the
    grid. A lone cell over some of the columns is the top line of their header — WFCM 2025-5C3
    Annex A-2 prints "Percent by" over its share column and "Weighted Average" over the six to its
    right, and the first read as the caption named twelve tables "Percent by"."""
    if len(row.spans) != 1 or not _is_label_row(row):
        return False
    first, end, _text = row.spans[0]
    return first == 0 or 5 * (end - first) >= 4 * len(row.cells)


def _data_grid(rows: List[_Row]) -> Tuple[List[List[str]], int, Optional[str], List[float]]:
    """``(grid, header_row_count, caption, row_indents)`` for a data table, aligned on its VALUE
    columns. ``row_indents[i]`` is grid row ``i``'s first-cell indent (``_Row.indent``).

    EDGAR lays a table out on a fine grid: spacer columns between the real ones, ``$`` in a
    column of its own, and a header that spans (``colspan``) the columns its values sit in —
    so a label and its values rarely share a grid column. The columns that carry body values
    are the table's real columns; each header cell is placed on the value column(s) inside its
    own span, and every other column goes. A title filed as the table's first row (``Distribution
    of Loan Purpose``) is the table's caption, as the PDF clusterer reports it."""
    rows = list(rows)
    caption: List[str] = []
    while len(rows) > 2 and _is_title_row(rows[0]):
        caption.append(rows.pop(0).spans[0][2])
    headers = 0
    for row in rows:
        if not _is_label_row(row):
            break
        headers += 1
    if headers >= len(rows):
        headers = 1 if len(rows) > 1 else 0
    width = len(rows[0].cells)
    value_cols = sorted({j for r in rows[headers:] for j in range(width) if r.cells[j]})
    if not value_cols:
        value_cols = sorted({j for r in rows for j in range(width) if r.cells[j]})

    def _home(first: int, end: int) -> int:
        inside = [j for j in value_cols if first <= j < end]
        if inside:
            return inside[0]
        return min(value_cols, key=lambda j: (abs(j - first), -j))

    grid: List[List[str]] = []
    for row in rows[:headers]:
        placed = [""] * width
        for first, end, text in row.spans:
            j = _home(first, end)
            placed[j] = f"{placed[j]} {text}".strip()
        grid.append([placed[j] for j in value_cols])
    for row in rows[headers:]:
        grid.append([row.cells[j] for j in value_cols])
    return grid, headers, " ".join(caption) or None, [r.indent for r in rows]


def _is_data_table(grid: List[List[str]]) -> bool:
    """A grid of values, not layout: two-plus columns and two-plus rows carrying a number beyond
    the stub column — or ONE such row, with two-plus numbers, under a header row that labels every
    column it fills. GSMS 2017-GS6 prints its retained interest as a table of one class
    ("Retained Interest | $24,170,112 | 4.525% | …"); read as layout, the deal lost the class.
    Title rows of one label each may sit above that header: GSMS 2017-GS5 files the same table
    under a "Retained Interest Summary" row, and its $28,672,425 interest was lost the same way.
    Footnote and signature layout tables (``(1) | text``) fail it."""
    if len(grid) < 2 or not grid or len(grid[0]) < 2:
        return False
    numeric = [i for i, row in enumerate(grid) if any(_is_numeric(c) for c in row[1:] if c)]
    if len(numeric) >= 2:
        return True
    if numeric != [len(grid) - 1]:
        return False
    titles = grid[:-2]
    if any(sum(1 for c in r if c) != 1 or any(_is_numeric(c) for c in r if c) for r in titles):
        return False
    head, row = grid[-2:]
    filled = [j for j in range(1, len(row)) if row[j]]
    return sum(1 for j in filled if _is_numeric(row[j])) >= 2 and all(
        head[j] and not _is_numeric(head[j]) for j in filled
    )


def _cell_md(s: str) -> str:
    return " ".join((s or "").split()).replace("|", "/")


def _segments(rows: List[_Row]) -> List[List[_Row]]:
    """Split one ``<table>`` that files several tables in a row (GSMS 2017-GS8 Annex A-2 prints
    two distributions per ``<table>``, each closed by a two-column Min / Max / Weighted Average
    block). After a table's data, a new one starts at
      * a title row followed by header rows, or
      * a run of rows filling two cells or fewer (or the last row), under a row that filled
        four or more — the summary block, whose ``60 months`` cells would otherwise read as the
        count column's. A summary block may itself be followed by the next table's title."""

    def _narrow(j: int) -> bool:
        return j >= len(rows) or len(rows[j].spans) <= 2

    out: List[List[_Row]] = [[]]
    for i, row in enumerate(rows):
        current = out[-1]
        summary = bool(current) and all(len(r.spans) <= 2 for r in current)
        has_data = summary or any(not _is_label_row(r) for r in current)
        titled = (
            len(row.spans) == 1
            and _is_label_row(row)
            and i + 1 < len(rows)
            and _is_label_row(rows[i + 1])
            and len(rows[i + 1].spans) >= 2
        )
        narrowed = bool(current) and len(current[-1].spans) >= 4 and _narrow(i) and _narrow(i + 1)
        if has_data and (titled or narrowed):
            out.append([])
        out[-1].append(row)
    return [seg for seg in out if seg]


def _table_blocks(table: _Table) -> List[_Block]:
    return [b for seg in _segments(_expand(table)) for b in [_segment_block(seg)] if b]


def _segment_block(rows: List[_Row]) -> Optional[_Block]:
    raw = [line for row in rows for cell in row.raw for line in cell]
    width = len(rows[0].cells)
    keep = [j for j in range(width) if any(r.cells[j] for r in rows)]
    plain = [[r.cells[j] for j in keep] for r in rows]
    if not _is_data_table(plain):
        # Layout: read as text, a row per line.
        lines = [" ".join(c for c in row if c) for row in plain]
        return _Block(raw=raw, markdown="\n".join(line for line in lines if line), table_head=True)
    grid, headers, caption, indents = _data_grid(rows)
    width = len(grid[0])
    if headers > 1:
        head = [" ".join(row[j] for row in grid[:headers] if row[j]) for j in range(width)]
    else:
        head = grid[0]
    body = grid[max(headers, 1) :]
    md = [f"**{caption}**", ""] if caption else []
    md.append("| " + " | ".join(_cell_md(c) for c in head) + " |")
    md.append("|" + "|".join("---" for _ in head) + "|")
    md.extend("| " + " | ".join(_cell_md(c) for c in row) + " |" for row in body)
    entry = {
        "rows": grid,
        "header_row_count": headers,
        "column_x_centers": [float(j) for j in range(width)],
        "caption": caption,
        "source": "html",
    }
    if any(indents):
        # Only where the filing indents at all (a TOC's levels, a strat's sub-type rows).
        entry["row_indents"] = [round(x, 2) for x in indents]
    return _Block(raw=raw, markdown="\n".join(md), table=entry)


# --------------------------------------------------------------------------- public API


def html_pages(data: Union[bytes, str]) -> List[HtmlPage]:
    """The document's pages: raw text, markdown text and data tables, page by page."""
    reader = _Reader()
    reader.feed(decode_html(data))
    blocks_by_page = reader.finish()
    if not reader.saw_break:
        return _paginate_unbroken([b for page in blocks_by_page for b in page])
    return [_page_of(blocks, n) for n, blocks in enumerate(blocks_by_page, start=1)]


def _page_of(blocks: List[_Block], page_num: int) -> HtmlPage:
    tables: List[Dict[str, Any]] = []
    caption: Optional[str] = None
    for block in blocks:
        if block.table is not None:
            entry = dict(block.table, page=page_num)
            # A title filed inside the table wins; else the text line just above it.
            if not entry.get("caption") and caption:
                entry["caption"] = caption[:200]
            tables.append(entry)
        elif block.raw:
            # WFCM 2025-5C3 Annex A-2 files "Range of Mortgage Rates" / "Weighted Average" above
            # each table's data in the same <table>; the title is the first of those lines.
            caption = block.raw[0] if block.table_head else block.raw[-1]
    raw = "\n".join(line for block in blocks for line in block.raw)
    markdown = "\n\n".join(block.markdown for block in blocks if block.markdown)
    return HtmlPage(raw=raw + "\n" if raw else "", markdown=markdown, tables=tables)


def _paginate_unbroken(blocks: List[_Block]) -> List[HtmlPage]:
    """No print page breaks: cut whole blocks into pages of about ``TEXT_PAGE_CHAR_TARGET``."""
    pages: List[List[_Block]] = [[]]
    size = 0
    for block in blocks:
        if pages[-1] and size + len(block.markdown) > TEXT_PAGE_CHAR_TARGET:
            pages.append([])
            size = 0
        pages[-1].append(block)
        size += len(block.markdown) + 2
    out = [_page_of(page, n) for n, page in enumerate(pages, start=1)]
    if len(out) == 1 and len(out[0].markdown) > TEXT_PAGE_CHAR_TARGET:
        # One block larger than a page (a single giant <pre>): fall back to char chunking.
        chunks = chunk_text_into_pages(out[0].markdown)
        raw_chunks = chunk_text_into_pages(out[0].raw)
        return [
            HtmlPage(
                raw=raw_chunks[i] if i < len(raw_chunks) else "",
                markdown=chunk,
                tables=out[0].tables if i == 0 else [],
            )
            for i, chunk in enumerate(chunks)
        ]
    return out


