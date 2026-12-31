"""Turn a PDF into paragraphs that know where they are on the page.

The whole app hangs off this module: every summary card in the margin is
anchored to a paragraph's rectangles, so paragraphs have to be both textually
correct and positionally correct.

Why this works at the *line* level rather than using PyMuPDF's blocks: blocks
are not paragraphs.  Probing real papers showed a single PNAS block holding two
paragraphs, and a line-numbered manuscript splitting one sentence across several
blocks.  Lines, by contrast, carry clean geometry (bbox, font size, direction)
that the paragraph boundaries can be recovered from.

The three signals that recover a paragraph break, measured on a real two-column
PNAS page whose justified lines all end at x = 551.3:

    indent       paragraph-initial lines start 10.0 pt right of the column edge
    short line   a paragraph's last line ended 110.9 pt short, against 0.1 pt
                 for every line that continues
    leading      the baseline-to-baseline distance jumps at a paragraph break

Leading is used rather than raw vertical gap because double-spaced manuscripts
have inter-line gaps as large as their line heights; the *ratio* to the document's
own median leading is what stays meaningful across layouts.

Body text is identified by font size, but a document can have more than one body
size -- PNAS sets Materials and Methods smaller than the rest, and one report
here sets its narrative in 11 pt among 9 pt evidence listings.  Picking a single
size silently dropped whole sections while still producing a plausible-looking
set of paragraphs, so `_body_sizes` returns a set, sampled from the opening
pages *and* from further in (Nature puts its 7.5 pt Methods on page 9).

Before any of that, the page has to be cut into regions, and the cut that
matters is at full-width lines.  A line crossing the column gutter belongs to
neither column: it is a horizontal separator.  Skip that step and a full-width
abstract sitting close above a two-column body hides the gutter entirely, so the
columns interleave and every "paragraph" is one line of column 1 welded to one
line of column 2.  Region width is then also what limits stitching: a paragraph
continues into a column of the *same measure*, never into a table cell or a
full-width caption that merely came next in reading order.  Those get stepped
over instead: a paragraph interrupted by a figure resumes on the far side of it.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

# --- tunables ---------------------------------------------------------------

SIZE_TOL = 0.7          # keep lines within this many points of the body size
LEADING_BREAK = 1.35    # leading > this * median leading starts a paragraph
INDENT_MIN = 4.0        # points of first-line indent that counts as a break
SHORT_FRAC = 0.12       # last line ending this fraction of column width short
JUSTIFIED_FRAC = 0.55   # fraction of flush-right lines that means "justified"
STRETCH_MAX = 2.0       # word gaps up to this many times the type size are one line
COL_GAP_MIN_PT = 8.0    # a column gutter is at least this many points wide
SPANNER_MAX_FRAC = 0.35  # above this share, full-width lines are the body itself
DROP_CAP_RATIO = 1.8    # an initial this many times body size is a drop cap
IMG_OVERLAP = 0.6       # drop a line this covered by an image (figure interior)
STITCH_MEASURE = 0.7    # a continuation's column is this close in width
SAME_TYPE = 0.3         # sizes this close are one style: 9.5 pt body, 10 pt heading
RESUME_MIN_FRAC = 0.2   # columns narrower than this share of the page hold no prose
MEASURE_RUN = 3         # lines sharing both edges that make a block of its own measure
EDGE_TOL = 2.0          # edges this close, in points, are the same edge
HEAD_FONT_SHARE = 0.05  # a font holding less of the text than this is a display font
MIN_PARA_CHARS = 180    # below this a paragraph is shown but not summarized
MIN_BODY_LINES = 25     # fewer than this in a whole document means "no text layer"
BODY_SHARE = 0.25       # a second body size must hold this share of the text
BODY_SPAN = 0.25        # ...and sit within this fraction of the larger of the two
BODY_LINE_RATIO = 0.6   # ...and have lines about as long (rejects table cells)
LEAD_PAGES = 8          # opening pages that decide the dominant body size
SAMPLE_PAGES = 32       # further pages sampled when looking for a second one

_SECTION_WORDS = (r"abstract|introduction|background|methods?|materials|results?|"
                  r"discussion|conclusions?|references|bibliography|acknowledge?ments?|"
                  r"appendix|supplementary|data availability|significance")
# What separates a section number from its title.  A period or paren is the
# usual case ("1. Introduction"), but Wiley journals set a vertical bar padded
# with narrow no-break spaces ("3 | The Process of Scenario Planning"), and an
# unrecognized separator is not a harmless miss: no heading after the abstract
# is ever seen, so the running label never advances and every paragraph in the
# paper is tagged "Abstract".  Dashes must be spaced on both sides, since an
# unspaced one is far more likely a range ("1-2") than a heading.
_DASHES = r"‒-―\-"
_NUM_SEP = rf"(?:\s*[.)]\s+|\s*\|\s*|\s+[{_DASHES}]\s+)"
# A standalone section name, optionally numbered: "Introduction", "3. Methods".
# Anchored at both ends so a sentence merely *starting* with "Results ..." is not
# mistaken for a heading -- that misfire put a Significance-box sentence in the
# section slot, which would then have been fed to the model as false context.
_SECTION_RE = re.compile(
    rf"^\s*(\d{{1,2}}(\.\d{{1,2}})*\s*[.)|{_DASHES}]?\s*)?({_SECTION_WORDS})\s*[:.]?\s*$",
    re.I)
# A numbered run-in heading: "1.2. Inequality of Impacts Across Subpopulations."
# Two digits max: section numbers are 1-99, so a citation year like "2019)"
# cannot masquerade as a numbered heading.
_NUM_PREFIX_RE = re.compile(rf"^\s*\d{{1,2}}(\.\d{{1,2}})*{_NUM_SEP}")
_NUMBERED_RE = re.compile(rf"^\s*\d{{1,2}}(\.\d{{1,2}})*{_NUM_SEP}\S")
_HEADING_RE = re.compile(
    rf"^\s*((\d{{1,2}}(\.\d{{1,2}})*\s*[.)|{_DASHES}]?\s*)?({_SECTION_WORDS})\s*[:.]?\s*$"
    rf"|\s*\d{{1,2}}(\.\d{{1,2}})*{_NUM_SEP}\S)", re.I)
_STOP_RE = re.compile(
    r"^\s*(references|bibliography|works cited|literature cited|"
    r"acknowledge?ments?|supporting information)\s*$", re.I)
_LINENUM_RE = re.compile(r"\s+\d{1,4}\s*$")
_COUNTER_RE = re.compile(r"^\d{1,4}$")
_SENT_END_RE = re.compile(r"[.!?][\"'’”)\]]*\s*$")
_LETTERED_RE = re.compile(r"[a-z][.)]\s")     # "b. Model description"
# How a font's name says bold when it does not spell the word: "AdvPSTIM10-B".
_BOLD_SUFFIX_RE = re.compile(r"[-.](B|Bd|BI)$")
_WORD_RE = re.compile(r"[^\W\d_]{2}")          # a word, not "1.", "(a)" or a bullet
# A caption's label with nothing after it: "Fig. 2.", "Table S1".
_LABEL_RE = re.compile(r"^\s*(fig(ure)?|table|box|scheme)\b\.?\s*[a-z]?\d+[a-z]?\s*[.:|]?\s*$",
                       re.I)


def _clean_heading(text: str) -> str:
    """Trim a run-in heading back to the heading itself.

    Journals set subsection titles inline with the paragraph that follows, so
    the extracted line reads "1.2. Inequality of Impacts. To investigate ...".
    Keep the title, drop the prose that follows it.
    """
    text = re.sub(r"\s+", " ", text).strip()
    if _NUMBERED_RE.match(text):
        head = _NUM_PREFIX_RE.match(text)
        rest = text[head.end():]
        cut = re.search(r"\.\s+\S", rest)
        if cut:
            rest = rest[:cut.start() + 1]
        text = (head.group(0) + rest).strip()
    return text[:90].strip()


@dataclass
class Line:
    page: int
    bbox: list          # [x0, y0, x1, y1] in PDF points
    text: str
    size: float
    bold: bool
    opens: bool = False     # carries a caption's label, so nothing precedes it
    font: str = ""          # the font most of it is set in
    leads_bold: bool = False    # its first word is bold, not just some later one

    @property
    def x0(self): return self.bbox[0]
    @property
    def y0(self): return self.bbox[1]
    @property
    def x1(self): return self.bbox[2]
    @property
    def y1(self): return self.bbox[3]


@dataclass
class Paragraph:
    id: int
    text: str
    page: int
    rects: list = field(default_factory=list)   # [{"page": n, "bbox": [...]}, ...]
    section: str = ""
    kind: str = "body"                          # body | heading | tail
    anchor: dict = field(default_factory=dict)

    @property
    def summarizable(self) -> bool:
        return self.kind == "body" and len(self.text) >= MIN_PARA_CHARS

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "page": self.page,
            "rects": self.rects,
            "section": self.section,
            "kind": self.kind,
            "anchor": self.anchor,
            "chars": len(self.text),
            "summarizable": self.summarizable,
        }


class NoTextLayer(Exception):
    """Raised for scanned/image-only PDFs, which we cannot summarize."""


# --- page scanning ----------------------------------------------------------

def _ratio(part, whole):
    return part / whole if whole else 0.0


def _inked(spans):
    """The spans of a line that actually put marks on the page.

    Elsevier justifies by stretching the spaces rather than the words, and
    stores each stretched space as its own span at a *larger* font size: in one
    Energy paper the words are set at 7.97 pt and every space between them at
    9.96 pt.  A line's size taken over all its spans is then the space's size,
    not the text's, so every multi-word line in the document -- 1657 of 2460 --
    missed the body size by 2 pt and was filtered out as furniture.  What
    survived was the lines with no spaces in them: table cells and lone
    citations, none long enough to summarize, so the reader came up with pages
    but not one margin note.

    Whitespace has no size worth reading, so measure the line by its glyphs.
    """
    return [s for s in spans if s["text"].strip()] or list(spans)


def _line_size(spans) -> float:
    """The font size a line reads as: the largest of its inked spans."""
    return max(round(s["size"], 1) for s in _inked(spans))


def _is_bold(span) -> bool:
    """True when a span is set in bold, however the PDF lets that be known.

    PyMuPDF's bold flag comes from the font's descriptor, and publishers'
    subset fonts often leave it unset.  The Journal of Climate's headings are in
    "AdvPSTIM10-B", flagged as plain, so not one of its numbered headings was
    recognized and no card in the paper carried a section.
    """
    font = span["font"]
    return bool(span["flags"] & 16 or "bold" in font.lower()
                or _BOLD_SUFFIX_RE.search(font))


def _line_font(spans) -> str:
    """The font most of a line is set in."""
    chars = Counter()
    for span in _inked(spans):
        chars[span["font"]] += len(span["text"].strip())
    return chars.most_common(1)[0][0] if chars else ""


def _sampled_pages(doc):
    """Page numbers to measure font sizes on: the opening, then a spread.

    The opening pages decide the dominant size, and reading only those is what
    keeps a long reference list from outvoting the body it belongs to.  But they
    cannot be the whole sample: Nature sets its Methods at 7.5 pt against a
    9.3 pt body and puts it on page 9, so a document-opening sample never sees
    that size and the entire Methods section is filtered away as furniture.
    """
    n = doc.page_count
    lead = list(range(min(LEAD_PAGES, n)))
    rest = list(range(len(lead), n))
    if len(rest) > SAMPLE_PAGES:
        step = len(rest) / SAMPLE_PAGES
        rest = [rest[int(i * step)] for i in range(SAMPLE_PAGES)]
    return lead, lead + rest


def _body_sizes(doc):
    """Every font size that carries body prose in this document.

    One size is usually right, but not always: a report here sets its narrative
    in 11 pt while carrying so many 9 pt evidence listings that 9 pt wins the
    document-wide count.  Filtering to 9 pt alone discarded every word of the
    prose while still yielding a plausible-looking set of paragraphs -- which is
    why the tests now check extraction coverage, not just paragraph counts.

    A second size qualifies on three counts: it holds a real share of the text,
    it sits close to the dominant size, and -- the one that does the real work --
    its lines are about as long as the dominant size's.  That last test is what
    separates a second column of prose from a big multi-page table, whose cells
    are set at a similar size but wrap after a couple of words.

    Close is measured against the larger of the two sizes, so that it does not
    matter which one won the count.  Nature Communications sets 9.5 pt text and
    7.5 pt Methods, and in a nine-page paper the Methods and references hold
    more characters than the text does.  Measured against 7.5 pt, the text was
    an eighth of a point too far away to be body, and every paragraph of the
    article proper was dropped: the reader showed the pages with cards for the
    captions and nothing else.  The same two sizes pass when 9.5 pt wins.
    """
    lead_pages, sample = _sampled_pages(doc)
    lead_pages = set(lead_pages)
    chars, lead, lengths = Counter(), Counter(), {}
    for number in sample:
        page = doc[number]
        for block in page.get_text("dict")["blocks"]:
            if block["type"]:
                continue
            for line in block["lines"]:
                if tuple(round(v, 2) for v in line["dir"]) != (1.0, 0.0):
                    continue
                spans = line["spans"]
                text = "".join(s["text"] for s in spans).strip()
                if not text or not spans:
                    continue
                size = _line_size(spans)
                lengths.setdefault(size, []).append(len(text))
                # Weight by span rather than by line so a line mixing sizes is
                # attributed to each.
                for span in spans:
                    length = len(span["text"].strip())
                    chars[round(span["size"], 1)] += length
                    if number in lead_pages:
                        lead[round(span["size"], 1)] += length
    if not chars:
        raise NoTextLayer("no text spans found")

    dominant = (lead or chars).most_common(1)[0][0]
    if dominant not in lengths:
        lengths[dominant] = [1]
    reference = statistics.median(lengths[dominant])
    sizes = {dominant}
    for size, count in chars.items():
        if size == dominant:
            continue
        # Measured against the opening pages *and* against the whole sample,
        # because a second body size need only be substantial somewhere.  The
        # Wildfire report's 11 pt narrative is 40% of the opening but 19% of the
        # document, and Nature's 7.5 pt Methods is 0% of the opening and 82% of
        # the document; one scope alone throws away one of the two.
        share = max(_ratio(lead[size], lead[dominant]),
                    _ratio(count, chars[dominant]))
        if (share >= BODY_SHARE
                and abs(size - dominant) <= BODY_SPAN * max(size, dominant)
                and size in lengths
                and statistics.median(lengths[size]) >= BODY_LINE_RATIO * reference):
            sizes.add(size)
    return sizes


class _ImageIndex:
    """Which lines sit inside a figure, fast even when a figure is 100,000 images.

    A vector figure can be stored as one image block per tile -- one page of a
    real paper held 103,332 -- and testing every line against every image with
    pymupdf Rects took two minutes for that one page.  Plain tuples, bucketed
    into a coarse grid so a line is only compared with the images near it.
    """
    CELL = 36.0

    def __init__(self, boxes):
        self.cells = {}
        for box in boxes:
            x0, y0, x1, y1 = box
            if x1 <= x0 or y1 <= y0:
                continue
            for key in self._keys(x0, y0, x1, y1):
                self.cells.setdefault(key, []).append((x0, y0, x1, y1))

    def _keys(self, x0, y0, x1, y1):
        c = self.CELL
        for i in range(int(x0 // c), int(x1 // c) + 1):
            for j in range(int(y0 // c), int(y1 // c) + 1):
                yield i, j

    def covers(self, bbox) -> bool:
        """True when one image covers more than IMG_OVERLAP of the line."""
        if not self.cells:
            return False
        x0, y0, x1, y1 = bbox
        area = (x1 - x0) * (y1 - y0)
        if area <= 0:
            return False
        seen = set()
        for key in self._keys(x0, y0, x1, y1):
            for img in self.cells.get(key, ()):
                if id(img) in seen:
                    continue
                seen.add(id(img))
                w = min(x1, img[2]) - max(x0, img[0])
                h = min(y1, img[3]) - max(y0, img[1])
                if w > 0 and h > 0 and w * h > IMG_OVERLAP * area:
                    return True
        return False


def _raw_lines(page):
    """Every horizontal text line on a page, with geometry. No filtering yet."""
    data = page.get_text("dict")
    covered = _ImageIndex([b["bbox"] for b in data["blocks"] if b["type"] == 1])
    out = []
    for block in data["blocks"]:
        if block["type"]:
            continue
        for line in block["lines"]:
            # Rotated text is running headers, watermarks and axis labels --
            # never body copy.  ("Downloaded from ..." sidebars are caught here.)
            if tuple(round(v, 2) for v in line["dir"]) != (1.0, 0.0):
                continue
            text = "".join(s["text"] for s in line["spans"])
            if not text.strip():
                continue
            if covered.covers(line["bbox"]):
                continue
            spans = _inked(line["spans"])
            out.append(Line(
                page=page.number,
                bbox=list(line["bbox"]),
                text=text,
                size=_line_size(spans),
                bold=any(_is_bold(s) for s in spans),
                font=_line_font(spans),
                leads_bold=_is_bold(spans[0]),
            ))
    out.sort(key=lambda l: (round(l.y0, 1), l.x0))
    return out


def _strip_line_numbers(lines) -> None:
    """Line-numbered manuscripts carry a counter at the end of every line.

    Detected per page: if most lines end in a small number, that suffix is
    editorial furniture, not prose, so drop it in place.
    """
    by_page = {}
    for line in lines:
        by_page.setdefault(line.page, []).append(line)
    for page_lines in by_page.values():
        if len(page_lines) < 5:
            continue
        hits = [l for l in page_lines if _LINENUM_RE.search(l.text)]
        if len(hits) / len(page_lines) < 0.6:
            continue
        for line in hits:
            line.text = _LINENUM_RE.sub("", line.text)


def _line_number_spans(spans) -> set:
    """Which spans are a manuscript's line counter rather than its text.

    `_strip_line_numbers` above takes the counter off a line of prose, where it
    arrives welded to the end of the text.  The reader's text layer works in
    spans, where the counter is a span of its own, and a reader dragging across
    a paragraph should not come away with 24, 25, 26 threaded through the quote.

    Two things together identify them, and neither would do alone: they share a
    right edge, and they count.  A column of figures in a table shares an edge
    too, which is why the run of consecutive integers is what decides.
    """
    digits = [s for s in spans if _COUNTER_RE.match(s["text"].strip())]
    if len(digits) < 5:
        return set()
    digits.sort(key=lambda s: s["x1"])
    columns, run = [], [digits[0]]
    for span in digits[1:]:
        if span["x1"] - run[-1]["x1"] <= 2.0:
            run.append(span)
        else:
            columns.append(run)
            run = [span]
    columns.append(run)

    drop = set()
    for column in columns:
        if len(column) < 5:
            continue
        column.sort(key=lambda s: s["y0"])
        values = [int(s["text"].strip()) for s in column]
        steps = [b - a for a, b in zip(values, values[1:])]
        if sum(1 for step in steps if step == 1) >= 0.8 * len(steps):
            drop.update(id(s) for s in column)
    return drop


def page_spans(page) -> list:
    """Every horizontal text span on a page, positioned, in PDF points.

    This is what the reader lays over the page image, transparently, so that
    text can be selected and copied: the image carries the appearance and these
    carry the words.  Spans rather than lines, because a span is a run set in
    one font, and a font is what a width can be matched against.

    They come out in reading order, and on a two-column page that is not the
    order the PDF stores them in.  Sorting by column and then by y -- the key
    `extract` sorts paragraphs by, from the same `_regions` -- is what keeps a
    selection dragged down one column from coming back interleaved with the
    other.  `line` numbers the lines within the page, so the reader can tell a
    span that continues a line from one that starts the next.
    """
    held = {}
    for block in page.get_text("dict")["blocks"]:
        if block["type"]:
            continue
        for line in block["lines"]:
            held[tuple(round(v, 2) for v in line["bbox"])] = line["spans"]

    # _raw_lines has already dropped what should not be selectable: rotated
    # running heads, and text that turns out to be part of a figure.
    lines = _raw_lines(page)
    labelled = _label_rows(lines)
    labels = {id(label) for label, _ in labelled}
    columns = _regions([l for l in lines if id(l) not in labels],
                       page.rect.width) if lines else []
    order = {}
    for index, column in enumerate(columns):
        for line in column:
            order[id(line)] = (index, round(line.y0, 1), line.x0)
        # A symbol can lift one piece of a line a hair above the rest, which
        # would put it first.
        for row in _stretched_rows(column):
            for line in row:
                order[id(line)] = (index, round(row[0].y0, 1), line.x0)
    for label, line in labelled:
        order[id(label)] = (*order[id(line)][:2], label.x0)
    lines.sort(key=lambda l: order.get(id(l),
                                       (len(columns), round(l.y0, 1), l.x0)))

    spans, number = [], 0
    for line in lines:
        started = len(spans)
        for span in held.get(tuple(round(v, 2) for v in line.bbox), ()):
            # Whitespace between two spans is a span of its own, and it is the
            # only thing holding two words apart -- dropping it welds
            # "extremes." to "Unlike" in anything copied.  A tab is squared off
            # to a space: the browser advances it to its own tab stop, which no
            # measurement of the PDF's width can predict.
            if not span["text"]:
                continue
            x0, y0, x1, y1 = (round(v, 2) for v in span["bbox"])
            spans.append({"text": span["text"].replace("\t", " "),
                          "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                          "flags": span["flags"], "line": number})
        if len(spans) > started:
            number += 1
    drop = _line_number_spans(spans)
    return [s for s in spans if id(s) not in drop]


def _attach_drop_caps(lines, caps) -> None:
    """Fold an oversized opening initial back into the paragraph it belongs to.

    A journal opens a section with a drop cap -- Nature Energy sets a 41.6 pt
    'T' beside 9.3 pt text -- and indents the first few lines to clear it.  The
    initial is not body-sized, so it is filtered out and the paragraph opens
    "o cost-effectively decarbonize".  The subtler damage is geometric: the
    lines set beside it look indented, and a first-line indent is exactly how a
    new paragraph announces itself, so the opening also shatters into fragments.

    Give the letter back to the first line beside it, and record those lines as
    starting at the initial's own left edge so they group as one paragraph.
    """
    by_page = {}
    for line in lines:
        by_page.setdefault(line.page, []).append(line)
    for cap in caps:
        beside = [l for l in by_page.get(cap.page, [])
                  if l.y0 < cap.y1 and l.y1 > cap.y0
                  and cap.x1 - 2 <= l.x0 <= cap.x1 + 12]
        if len(beside) < 2:
            continue            # a real drop cap is at least two lines deep
        beside.sort(key=lambda l: l.y0)
        beside[0].text = cap.text.strip() + beside[0].text
        for line in beside:
            line.bbox[0] = cap.x0


def _join_wrapped_headings(heads, spare) -> None:
    """Fold a heading's later lines back onto its first.

    A long section title set over a narrow column wraps, and only the first
    line carries the number that identifies it as a heading, so "2 | The
    Construction and Characteristics of" and "Scenarios" arrive here as a
    heading and an orphan.  The orphan is otherwise discarded -- it is neither
    body-sized nor heading-shaped -- and every card in the section is then
    labelled with half a title.

    A continuation is recognized by geometry rather than by reading order:
    same size and weight, sitting directly beneath with no room for a blank
    line, and set to the same alignment.  Anything else at that size is a
    display element of its own and is left alone.  Both lists hold one page.
    """
    heads.sort(key=lambda l: l.y0)
    for head in heads:
        while True:
            height = max(head.y1 - head.y0, 1.0)
            width = max(head.x1 - head.x0, 1.0)
            below = [l for l in spare
                     if abs(l.size - head.size) <= SIZE_TOL
                     and l.bold == head.bold
                     and -0.25 * height <= l.y0 - head.y1 <= 0.6 * height
                     and (abs(l.x0 - head.x0) <= 0.1 * width
                          or abs((l.x0 + l.x1) / 2 - (head.x0 + head.x1) / 2)
                          <= 0.1 * width)]
            if not below:
                break
            line = min(below, key=lambda l: l.y0)
            head.text = head.text.rstrip() + " " + line.text.strip()
            head.bbox = [min(head.x0, line.x0), head.y0,
                         max(head.x1, line.x1), line.y1]
            spare.remove(line)


def _repeating_furniture(lines, n_pages) -> set:
    """Text that recurs near the top or bottom edge across pages: running heads."""
    if n_pages < 3:
        return set()
    seen = {}
    for line in lines:
        seen.setdefault(line.page, []).append(line)
    counter = Counter()
    for page_lines in seen.values():
        if not page_lines:
            continue
        top = min(l.y0 for l in page_lines)
        bottom = max(l.y1 for l in page_lines)
        span = max(bottom - top, 1)
        for line in page_lines:
            near_edge = (line.y0 - top) / span < 0.06 or (bottom - line.y1) / span < 0.06
            if near_edge:
                counter[re.sub(r"\d+", "#", line.text.strip())] += 1
    threshold = max(3, int(0.3 * n_pages))
    return {t for t, c in counter.items() if c >= threshold and len(t) < 200}


# --- geometry ---------------------------------------------------------------

def _gutter_scan(lines, page_width):
    """Find the cleanest vertical cut through a region: (x, lines it crosses).

    Sweeps candidate x positions across the middle of the page and counts how
    many lines each one would cut through, preferring the fewest crossings and
    then the widest clear gap.  Counting crossings rather than looking for a
    fully empty band means one full-width line (a spanning heading, a wide
    equation) cannot hide a genuine two-column layout -- and real gutters are
    narrow: the papers here run 10-15 pt on a 585 pt page, under 3% of the width.

    How many crossings are tolerable is the caller's decision, not this
    function's: `_split_columns` wants almost none, while `_split_at_spanners`
    wants the crossing lines themselves.
    """
    best = None
    x = 0.25 * page_width
    while x <= 0.75 * page_width:
        crossers = [l for l in lines if l.x0 < x - 1 and l.x1 > x + 1]
        left = [l for l in lines if l.x1 <= x]
        right = [l for l in lines if l.x0 >= x]
        if len(left) >= 3 and len(right) >= 3:
            gutter = min(l.x0 for l in right) - max(l.x1 for l in left)
            if gutter >= COL_GAP_MIN_PT:
                score = (len(crossers), -gutter)
                if best is None or score < best[0]:
                    best = (score, x, crossers)
        x += 2.0
    return (best[1], best[2]) if best else None


def _split_columns(lines, page_width):
    """Split a region's lines into columns, recursing so three columns work."""
    if len(lines) < 6:
        return [lines]
    found = _gutter_scan(lines, page_width)
    if found is None:
        return [lines]
    split, crossers = found
    if len(crossers) > max(1, int(0.05 * len(lines))):
        return [lines]
    left = [l for l in lines if (l.x0 + l.x1) / 2 < split]
    right = [l for l in lines if (l.x0 + l.x1) / 2 >= split]
    if len(left) < 3 or len(right) < 3:
        return [lines]
    return _split_columns(left, page_width) + _split_columns(right, page_width)


def _same_row(a, b) -> bool:
    """True when two lines sit side by side rather than one above the other."""
    shared = min(a.y1, b.y1) - max(a.y0, b.y0)
    return shared > 0.6 * min(a.y1 - a.y0, b.y1 - b.y0)


def _rows(lines) -> list:
    """`lines` as rows from the top down, each a list of the pieces level with it."""
    rows = []
    for line in sorted(lines, key=lambda l: l.y0 + l.y1):
        if rows and _same_row(rows[-1][0], line):
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


def _closing_lines(ordered, spanning) -> set:
    """The short last lines of full-width paragraphs, which cross no gutter.

    The last line of a full-width caption can stop well short of the middle of
    the page.  By its own geometry it is then the first line of the left-hand
    column, and the caption loses its ending.  It gives itself away by sitting
    tight under a full-width line, in the same type and on the same left edge,
    with nothing beside it: a real first line of a column has the other column's
    first line for company.
    """
    closing = set()
    for above, line in zip(ordered, ordered[1:]):
        if (id(above) in spanning and id(line) not in spanning
                and abs(line.x0 - above.x0) <= 2.0
                and abs(line.size - above.size) <= SAME_TYPE
                and line.y0 - above.y1 <= 0.5 * (above.y1 - above.y0)
                and not any(_same_row(line, other)
                            for other in ordered if other is not line)):
            closing.add(id(line))
    return closing


def _split_at_spanners(lines, page_width):
    """Cut a region at the lines that run across its full width.

    `_split_bands` only cuts where there is whitespace, and a journal will not
    always leave enough: Nature Energy sets a full-width abstract 19.6 pt above
    a two-column body, which is less than two body line heights.  The two
    regions then arrive here as one, the abstract's lines cross the gutter, and
    the column sweep gives up -- so the two columns interleave line by line and
    every "paragraph" is one line of column 1 welded to one line of column 2.

    A line that crosses the gutter is a horizontal separator in XY-cut terms:
    nothing above it can share a column with anything below it.  So cut the
    region into runs of consecutive lines that either all cross or all do not.

    Only done when it actually reveals columns.  Single-column text is all
    full-width, so the crossing lines there are not separators but the body
    itself, and slicing at them would shred it.
    """
    found = _gutter_scan(lines, page_width)
    if found is None:
        return [lines]
    crossers = found[1]
    if not crossers or len(crossers) > SPANNER_MAX_FRAC * len(lines):
        return [lines]
    spanning = {id(l) for l in crossers}
    rest = [l for l in lines if id(l) not in spanning]
    if len(_split_columns(rest, page_width)) < 2:
        return [lines]

    ordered = sorted(lines, key=lambda l: (round(l.y0, 1), l.x0))
    spanning |= _closing_lines(ordered, spanning)
    runs, current, was = [], [], None
    for line in ordered:
        crosses = id(line) in spanning
        if was is not None and crosses != was:
            runs.append(current)
            current = []
        current.append(line)
        was = crosses
    runs.append(current)
    return runs if len(runs) > 1 else [lines]


def _split_bands(lines):
    """Split lines into horizontal bands separated by full-width whitespace.

    A journal front page stacks regions: title across the full width, then the
    abstract beside a Significance box, then the two-column body.  Splitting the
    page into columns in one go interleaves those regions, which is how a
    sidebar heading ended up labelling the introduction.
    """
    if len(lines) < 6:
        return [lines]
    ordered = sorted(lines, key=lambda l: l.y0)
    heights = [l.y1 - l.y0 for l in ordered if l.y1 > l.y0]
    threshold = max(1.8 * statistics.median(heights), 12.0) if heights else 12.0
    bands, current, bottom = [], [ordered[0]], ordered[0].y1
    for line in ordered[1:]:
        if line.y0 - bottom > threshold:
            bands.append(current)
            current, bottom = [line], line.y1
        else:
            current.append(line)
            bottom = max(bottom, line.y1)
    bands.append(current)
    return bands


def _segment(lines, page_width, depth=0):
    """Recursive XY-cut: horizontal bands, then columns inside each band.

    Returns regions already in reading order.  Bands are cut before columns so a
    full-width element (a spanning title, a wide figure) ends a region instead of
    silently bridging two columns.
    """
    if len(lines) < 6 or depth > 5:
        return [lines]
    bands = _split_bands(lines)
    if len(bands) > 1:
        out = []
        for band in bands:
            out.extend(_segment(band, page_width, depth + 1))
        return out
    # Cut at any full-width line still inside this band.  A line that crosses
    # the gutter belongs to neither column, and the column split would file it
    # under whichever one its midpoint fell in -- which is how a full-width
    # table caption ended up welded to the end of a left-column paragraph.
    stripes = _split_at_spanners(lines, page_width)
    if len(stripes) > 1:
        out = []
        for stripe in stripes:
            out.extend(_segment(stripe, page_width, depth + 1))
        return out
    # Now split into columns.  Inside a single column reading order is just
    # top-to-bottom, and cutting further would leave regions too small to
    # measure indent and justification reliably -- unless what came out as one
    # column is not one, which `_restack` looks for.
    columns = _split_columns(lines, page_width)
    if len(columns) < 2:
        return columns
    out = []
    for column in columns:
        out.extend(_restack(column, page_width, depth))
    return out


def _box(lines):
    """The (x0, x1, y0, y1) a region's lines occupy."""
    return (min(l.x0 for l in lines), max(l.x1 for l in lines),
            min(l.y0 for l in lines), max(l.y1 for l in lines))


def _restack(column, page_width, depth):
    """A "column" that is really a stack of regions, cut into them.

    Science sets three columns and lets an abstract, or a figure and its
    caption, run across two of them.  The first cut such a page admits is the
    one that frees the third column, because the wide element crosses the other
    gutter.  What is left is then filed as a single column twice the proper
    width, and its two real columns interleave: a paragraph in the first lost
    its opening lines and picked up a line from the second, and the last line
    above a figure was welded to the caption below it.

    So each column is segmented again as if it were a page.  The result is kept
    only when it finds text set side by side.  A true column comes back as
    nothing more than slices of itself, and is better left whole.
    """
    regions = _segment(column, page_width, depth + 1)
    boxes = [_box(r) for r in regions if r]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            apart = a[1] <= b[0] or b[1] <= a[0]
            level = min(a[3], b[3]) > max(a[2], b[2])
            if apart and level:
                return regions
    return [column]


def _split_measures(column):
    """Cut a column around each run of lines set to a narrower measure of its own.

    Science stands a caption beside its figure, in a strip less than half the
    column wide, with what is left of the column's own text right above it.
    Every line of the caption then reads as indented, so the caption shatters
    into one-line paragraphs, and the first of them is welded onto the
    unfinished sentence above.  A caption can also begin beside its figure and
    finish beneath it at the full width, and then the wide lines set the right
    margin that the narrow ones are judged against.

    Lines that share both edges, at well under the column's measure, are a
    block of their own.  The block takes in the indented first lines and short
    last lines of its own paragraphs.  What it must not be confused with is a
    hanging indent, whose first line starts further left, in the same type, and
    sits tight above the rest.
    """
    rows = _rows(column)
    if len(rows) <= MEASURE_RUN:
        return [column]
    left = _percentile([l.x0 for l in column], 0.15)
    right = _percentile([l.x1 for l in column], 0.9)
    narrow = STITCH_MEASURE * (right - left)
    edges = [(min(l.x0 for l in row), max(l.x1 for l in row)) for row in rows]
    tops = [min(l.y0 for l in row) for row in rows]

    def hangs(i, j):
        """True when rows i..j carry on from the row above them."""
        if i == 0 or edges[i - 1][0] >= edges[i][0] - EDGE_TOL:
            return False
        block = [l for row in rows[i:j] for l in row]
        step = statistics.median(b - a for a, b in zip(tops[i:j], tops[i + 1:j]))
        return (abs(_type_size(rows[i - 1]) - _type_size(block)) <= SAME_TYPE
                and tops[i] - tops[i - 1] <= LEADING_BREAK * step + 1)

    runs, i = [], 0
    while i < len(rows):
        x0, x1 = edges[i]
        j = i + 1
        while (j < len(rows) and abs(edges[j][0] - x0) <= EDGE_TOL
               and abs(edges[j][1] - x1) <= EDGE_TOL):
            j += 1
        if j - i >= MEASURE_RUN and x1 - x0 < narrow and not hangs(i, j):
            start, floor = i, runs[-1][1] if runs else 0
            # An indented first line above: inside the block, on its right edge.
            while (start > floor and edges[start - 1][0] >= x0 - EDGE_TOL
                   and abs(edges[start - 1][1] - x1) <= EDGE_TOL):
                start -= 1
            # Below, anything inside the block that keeps to one of its edges.
            while (j < len(rows) and edges[j][0] >= x0 - EDGE_TOL
                   and edges[j][1] <= x1 + EDGE_TOL
                   and (abs(edges[j][0] - x0) <= EDGE_TOL
                        or abs(edges[j][1] - x1) <= EDGE_TOL)):
                j += 1
            runs.append((start, j))
        i = j
    if not runs:
        return [column]

    cuts = sorted({0, len(rows)} | {k for run in runs for k in run})
    return [[l for row in rows[a:b] for l in row] for a, b in zip(cuts, cuts[1:])]


def _regions(lines, page_width):
    """A page's lines as regions in reading order, each set to one measure."""
    out = []
    for column in _segment(lines, page_width):
        out.extend(_split_measures(column))
    return out


def _home(line, boxes) -> int:
    """The index of the region a heading belongs to, given every region's box.

    That is the first region it stands over.  But regions can be stacked -- an
    abstract over the two columns it spans, or the two halves of a column that
    a band of white cuts across the page -- and a heading halfway down the page
    would then be filed under whatever is at the top, ahead of everything above
    it in its own column.  One paper had its Methods labelled "References",
    and so left unsummarized, by a heading at the foot of the other column.

    So the region it sits inside comes first, then the one that starts just
    beneath it, since a heading introduces what follows, then the one that ends
    just above.
    """
    mid, y = (line.x0 + line.x1) / 2, line.y0
    over = [i for i, box in enumerate(boxes) if box[0] - 2 <= mid <= box[1] + 2]
    if not over:
        return min(range(len(boxes)),
                   key=lambda i: abs(mid - (boxes[i][0] + boxes[i][1]) / 2))
    slack = 2 * (line.y1 - line.y0)
    inside = [i for i in over if boxes[i][2] <= y <= boxes[i][3]]
    below = [i for i in over if 0 < boxes[i][2] - y <= slack]
    above = [i for i in over if 0 < y - boxes[i][3] <= slack]
    return (inside or below or above or over)[0]


def _percentile(values, q):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


def _is_justified(lines) -> bool:
    """True when most lines reach the same right margin."""
    if len(lines) < 4:
        return False
    right = _percentile([l.x1 for l in lines], 0.9)
    flush = sum(1 for l in lines if abs(l.x1 - right) <= 2.0)
    return flush / len(lines) >= JUSTIFIED_FRAC


def _median_leading(lines) -> float:
    """Median baseline-to-baseline distance; robust to double spacing."""
    steps = [b.y0 - a.y0 for a, b in zip(lines, lines[1:]) if b.y0 - a.y0 > 0.5]
    if not steps:
        return max((l.y1 - l.y0) for l in lines) if lines else 12.0
    return statistics.median(steps)


def _stretched_rows(column) -> list:
    """The lines of a column that arrive in pieces, each as its pieces in order.

    Justifying a line with few words in it opens gaps wide enough that PyMuPDF
    takes every word for a line of its own.  Left like that, each word stands to
    the right of the column edge and so reads as an indented new paragraph: one
    PNAS sentence came out as six, the longest starting "and SST+DUST+CROP),
    however".

    What sets such a line apart from a row of a table is that justification
    shares the slack out evenly.  The pieces run from one edge of the column to
    the other, and the gaps between them are the same to a fraction of a point.
    A single gap has nothing to be compared with, and is as likely to follow a
    bullet or a run-in heading, so there the first piece has to be most of the
    line -- or a word that carries on a sentence the line above left unfinished,
    which is all a caption 73 pt wide has room for: "Mean", a gap, and
    "precipitation".
    """
    if len(column) < 2:
        return []
    left = _percentile([l.x0 for l in column], 0.15)
    right = _percentile([l.x1 for l in column], 0.9)
    width = max(right - left, 1.0)

    def carries_on(k, row):
        """True when the row runs on from a full, unfinished line above it."""
        if not k or not _WORD_RE.search(row[0].text):
            return False
        above = max(rows[k - 1], key=lambda l: l.x1)
        return above.x1 >= right - 3.0 and not _SENT_END_RE.search(above.text)

    rows, found = _rows(column), []
    for k, row in enumerate(rows):
        if len(row) < 2:
            continue
        row.sort(key=lambda l: l.x0)
        gaps = [b.x0 - a.x1 for a, b in zip(row, row[1:])]
        if (row[0].x0 <= left + SHORT_FRAC * width and row[-1].x1 >= right - 3.0
                and min(gaps) > 0 and max(gaps) - min(gaps) <= 0.5
                and max(gaps) <= STRETCH_MAX * max(l.size for l in row)
                and (len(row) > 2 or row[0].x1 - row[0].x0 >= 0.5 * width
                     or carries_on(k, row))):
            found.append(row)
    return found


def _label_rows(lines) -> list:
    """Each caption label that stands apart from its caption, as [label, line].

    PNAS sets "Fig. 2." in bold with a wide space after it, and PyMuPDF returns
    the label as a line of its own.  A hair lower than the text beside it, it
    then sorts after the caption's first line, ends short, and so cuts the
    caption in two.  This has to be put right before the page is cut into
    columns, because a label alone does not look like part of a full-width line.
    """
    found = []
    for label in lines:
        if not _LABEL_RE.match(label.text):
            continue
        beside = [l for l in lines if l is not label and _same_row(label, l)
                  and 0 < l.x0 - label.x1 <= STRETCH_MAX * label.size
                  and abs(l.size - label.size) <= SIZE_TOL]
        if beside:
            found.append([label, min(beside, key=lambda l: l.x0)])
    return found


def _mend(lines, rows, opens=False) -> list:
    """`lines`, with the pieces listed in each of `rows` made one line."""
    lines = list(lines)
    for row in rows:
        pieces = {id(l) for l in row}
        lines = [l for l in lines if id(l) not in pieces]
        lines.append(Line(
            page=row[0].page,
            bbox=[row[0].x0, min(l.y0 for l in row),
                  row[-1].x1, max(l.y1 for l in row)],
            text=" ".join(l.text.strip() for l in row),
            size=max(l.size for l in row),
            bold=all(l.bold for l in row),
            opens=opens or row[0].opens,
            font=row[0].font,
            leads_bold=row[0].leads_bold,
        ))
    return lines


def _group_paragraphs(column):
    """Group one column's lines into paragraphs using indent / short / leading."""
    if not column:
        return []
    column = sorted(_mend(column, _stretched_rows(column)),
                    key=lambda l: (round(l.y0, 1), l.x0))
    leading = _median_leading(column)
    left = _percentile([l.x0 for l in column], 0.15)
    right = _percentile([l.x1 for l in column], 0.9)
    width = max(right - left, 1.0)
    justified = _is_justified(column)

    groups, current = [], []
    for line in column:
        brk = line.opens
        if current:
            prev = current[-1]
            if line.y0 - prev.y0 > LEADING_BREAK * leading + 1:
                brk = True                                   # extra vertical space
            if line.x0 - left > INDENT_MIN:
                brk = True                                   # first-line indent
            if justified and prev.x1 < right - SHORT_FRAC * width:
                brk = True                                   # previous line ran short
            elif not justified and _SENT_END_RE.search(prev.text) and \
                    prev.x1 < right - 0.25 * width:
                # Ragged-right text has no reliable right margin, so only treat a
                # very short line as terminal, and only if it ends a sentence.
                brk = True
        if brk and current:
            groups.append(current)
            current = []
        current.append(line)
    if current:
        groups.append(current)
    return groups


def _join(lines) -> str:
    """Join a paragraph's lines, repairing words hyphenated across line ends."""
    out = ""
    for line in lines:
        text = line.text.strip()
        if not text:
            continue
        if out.endswith(("-", "­")) and not out.endswith("--") and text[:1].islower():
            out = out[:-1] + text                       # word split across lines
        elif out.endswith("–") and text[:1].islower():
            out = out + text                            # compound broken at an en dash
        elif out:
            out = out + " " + text
        else:
            out = text
    return re.sub(r"\s+", " ", out).strip()


def _merge_rects(lines):
    """One rectangle per run of lines that sit together, as a highlight band."""
    rects = []
    for line in lines:
        box = [line.x0, line.y0, line.x1, line.y1]
        if rects and rects[-1]["page"] == line.page:
            x0, y0, x1, y1 = rects[-1]["bbox"]
            # Extend a band only downwards, and only while the lines still
            # overlap horizontally.  A paragraph stitched across a column break
            # jumps back to the top of the next column: the y test alone reads
            # that jump as "not far below", so one rectangle ended up drawn
            # across both columns and everything between them.
            below = -0.5 * (line.y1 - line.y0) <= line.y0 - y1 < 6
            overlaps = min(x1, line.x1) > max(x0, line.x0)
            if below and overlaps:
                rects[-1]["bbox"] = [min(x0, box[0]), min(y0, box[1]),
                                     max(x1, box[2]), max(y1, box[3])]
                continue
        rects.append({"page": line.page, "bbox": box})
    return rects


def _content_right(page) -> float:
    """The x of the rightmost thing drawn on a page, in PDF points.

    The summary margin is placed against this rather than against the edge of
    the paper.  A journal page carries most of an inch of white on the right,
    and a card parked beyond it sits a long way from the sentence it explains.

    Text and image blocks are what a reader sees, so they are what is measured;
    loose vector art is rare at the outer edge and expensive to walk.  A page
    with nothing on it falls back to its own width, which keeps the margin where
    it was.
    """
    right = 0.0
    for block in page.get_text("dict")["blocks"]:
        x1 = block["bbox"][2]
        if x1 <= page.rect.width + 1:      # ignore anything hanging off-page
            right = max(right, x1)
    return right or page.rect.width


# --- stitching --------------------------------------------------------------

def _type_size(lines) -> float:
    """The size a run of lines is set in, whatever symbols one of them holds."""
    return statistics.median(l.size for l in lines)


def _same_measure(a, b) -> bool:
    return STITCH_MEASURE * a <= b <= a / STITCH_MEASURE


def _starts_flush(group) -> bool:
    """True unless the first line announces a new paragraph.

    It does so by being indented, or by carrying the label of a caption.
    """
    return not group[0].opens and (
        len(group) == 1
        or group[0].x0 <= min(l.x0 for l in group[1:]) + INDENT_MIN)


def _runs_on(tail, group) -> bool:
    """True when `group` is set straight on beneath `tail`, whatever its width.

    A caption can begin in a strip beside its figure and finish beneath it at
    the full width.  The measure changes there and the paragraph does not: the
    next line keeps the left edge, the type and the leading.
    """
    if len(tail) < 2:
        return False
    last, first = tail[-1], group[0]
    step = last.y0 - tail[-2].y0
    return (first.page == last.page and abs(first.x0 - last.x0) <= EDGE_TOL
            and abs(first.size - last.size) <= SAME_TYPE
            and 0 < first.y0 - last.y0 <= 1.15 * step)


def _left_open(lines, tail) -> bool:
    """True when a paragraph fills its last line without finishing its sentence.

    `tail` is the lines it has in the column it last ran into, and only those
    say what a full line is there.
    """
    return (lines[-1].x1 >= max(l.x1 for l in tail) - 1.0
            and not _SENT_END_RE.search(lines[-1].text))


def _interrupted(stitched, recent, key, group, measure, page_width):
    """The index of the paragraph `group` resumes from beyond a figure, or None.

    A figure at the top of a page puts its labels and its caption, in reading
    order, between the two halves of a paragraph that runs over the page break.
    Neither belongs to the paragraph, so the one to compare with is not whatever
    came last but the last thing set in the same style: same size, same measure.
    `recent` lists the paragraphs by when each was last added to.

    Guessing across a gap needs more evidence than carrying on from one column
    to the next.  The text has to have really moved to another column or page;
    within a column, what comes between is usually an equation, and lines pulled
    from either side of one would read out of order.  And it has to open in
    lowercase, because a capital there is far more often a new paragraph or a
    caption.  That leaves apart the odd sentence that resumes on a proper noun,
    which costs a second card rather than a false sentence.
    """
    opening = group[0].text.strip()
    if (measure < RESUME_MIN_FRAC * page_width
            or not opening[:1].islower() or _LETTERED_RE.match(opening)
            or not _starts_flush(group)):
        return None
    size = _type_size(group)
    for i in reversed(recent):
        _, lines, prev_measure, where, tail = stitched[i]
        if where[0] < key[0] - 1:
            return None
        if (abs(_type_size(tail) - size) > SAME_TYPE
                or not _same_measure(prev_measure, measure)):
            continue
        moved = (key[0] != where[0]
                 or min(l.x0 for l in group) > max(l.x1 for l in tail))
        # The last line has to span its column too.  A row of figure labels ends
        # flush with its own rightmost label, and so looks full without it.
        spans = lines[-1].x1 - lines[-1].x0 >= STITCH_MEASURE * prev_measure
        return i if moved and spans and _left_open(lines, tail) else None
    return None


# --- top level --------------------------------------------------------------

def extract(path: str) -> dict:
    """Extract positioned paragraphs from a PDF.

    Raises NoTextLayer when the document has (almost) no extractable text, which
    means a scan; the caller should tell the user rather than show an empty reader.
    """
    doc = pymupdf.open(path)
    try:
        sizes = _body_sizes(doc)
    except NoTextLayer:
        raise NoTextLayer("This PDF has no selectable text (likely scanned).")
    body, largest = min(sizes), max(sizes)

    pages = [{"number": p.number, "width": p.rect.width, "height": p.rect.height,
              "content_right": _content_right(p)}
             for p in doc]

    all_lines, heading_lines, drop_caps = [], [], []
    for page in doc:
        page_heads, page_spare = [], []
        for line in _raw_lines(page):
            if any(abs(line.size - s) <= SIZE_TOL for s in sizes):
                all_lines.append(line)
            elif line.size >= DROP_CAP_RATIO * largest and len(line.text.strip()) <= 2:
                drop_caps.append(line)
            elif line.size > largest + SIZE_TOL and len(line.text.strip()) < 120:
                # Requiring the heading pattern keeps title blocks and pull
                # quotes out; a wrong section label is worse than none, since
                # it becomes misleading context in the summarization prompt.
                # What fails the pattern is kept aside rather than dropped
                # outright, because a heading's own second line fails it too.
                if _HEADING_RE.match(line.text):
                    page_heads.append(line)
                else:
                    page_spare.append(line)
        _join_wrapped_headings(page_heads, page_spare)
        heading_lines.extend(page_heads)

    if len(all_lines) < MIN_BODY_LINES:
        raise NoTextLayer("This PDF has no selectable text (likely scanned).")

    _strip_line_numbers(all_lines)
    furniture = _repeating_furniture(all_lines, len(pages))
    all_lines = [l for l in all_lines
                 if re.sub(r"\d+", "#", l.text.strip()) not in furniture
                 and l.text.strip()]
    _attach_drop_caps(all_lines, drop_caps)

    # Run-in headings ("1.2. Inequality of Impacts...") are body-sized but bold,
    # so they are picked up here rather than by the size test above.  Those stay
    # in the body stream, because the paragraph they introduce continues on the
    # same line.  A line that is *only* a section name is different: it is set
    # apart from the prose, and leaving it in would splice a stray word into
    # whichever paragraph happens to share its vertical position.
    #
    # The bold has to start the line.  A list item with a bold term after a
    # plain number -- "1) HWN: the total number of heat waves" -- is numbered
    # like a heading, and labelled the next seven paragraphs of one paper.
    #
    # Bold is not always there to be read.  Nature's fonts carry made-up names
    # and no bold flag, so "Results" and "References" look like any other line
    # of 9.5 pt text.  What still marks them is the font itself: a section name
    # alone on its line, in a font that sets almost none of the document, is a
    # heading.  Missing "References" is the costly one, since every entry in the
    # list is then offered for summary.
    fonts = Counter()
    for line in all_lines:
        fonts[line.font] += len(line.text.strip())
    display = HEAD_FONT_SHARE * sum(fonts.values())
    standalone = []
    for line in all_lines:
        if len(line.text.strip()) >= 120:
            continue
        named = _SECTION_RE.match(line.text) or _STOP_RE.match(line.text)
        if (line.leads_bold and _HEADING_RE.match(line.text)) or (
                named and fonts[line.font] < display):
            heading_lines.append(line)
            if named:
                standalone.append(id(line))
    if standalone:
        drop = set(standalone)
        all_lines = [l for l in all_lines if id(l) not in drop]
    heading_lines.sort(key=lambda l: (l.page, l.y0))

    by_page, heads_by_page = {}, {}
    for line in all_lines:
        by_page.setdefault(line.page, []).append(line)
    for line in heading_lines:
        heads_by_page.setdefault(line.page, []).append(line)

    # Paragraphs and headings both get a reading-order key of
    # (page, column index, y).  Sorting headings by (page, y) alone would be
    # wrong on a two-column page: a heading partway down the right column would
    # capture every left-column paragraph below its y.
    groups, heads = [], []
    for page in pages:
        page_lines = by_page.get(page["number"], [])
        if not page_lines:
            continue
        page_lines = _mend(page_lines, _label_rows(page_lines), opens=True)
        columns = _regions(page_lines, page["width"])
        boxes = [_box(c) for c in columns]
        for ci, column in enumerate(columns):
            measure = boxes[ci][1] - boxes[ci][0]
            for group in _group_paragraphs(column):
                groups.append(((page["number"], ci, group[0].y0), group, measure))
        for line in heads_by_page.get(page["number"], []):
            mid = (line.x0 + line.x1) / 2
            ci = _home(line, boxes)
            lo, hi = boxes[ci][:2]
            width = max(hi - lo, 1.0)
            # A real section heading is set flush with its column, or centred
            # over it.  One floating far to the right belongs to a sidebar whose
            # body text was filtered out as non-body -- adopting it would label
            # the whole rest of the document with a pull-quote's title.
            flush = line.x0 <= lo + 0.35 * width
            centred = abs(mid - (lo + hi) / 2) <= 0.12 * width
            if not (flush or centred):
                continue
            heads.append(((page["number"], ci, line.y0), line))

    groups.sort(key=lambda g: g[0])
    heads.sort(key=lambda h: h[0])

    # A paragraph that fills its column to the right margin continues into the
    # next column or page; stitch those halves back together.
    #
    # Whether it filled its column is judged against the lines it has in the
    # column it last ran into, which is what `where` and `tail` keep.  Measured
    # against every line stitched so far, a paragraph that began in a right-hand
    # column could never leave the left-hand one it ran into next: that column's
    # full lines all look short beside the first one's.
    #
    # `recent` puts the paragraph most recently added to at the end.  That is
    # what the next text is read after, and it is not always the newest one: a
    # paragraph that has just resumed below a table is older than the table.
    stitched, recent = [], []
    for key, group, measure in groups:
        # Never stitch across an intervening heading: a new section always
        # starts a new paragraph, however full the previous column looked.
        # Intervening means after the paragraph's last line, not its first.  A
        # run-in heading that was not seen as a break is already inside the
        # paragraph, and must not cut it off from its own next line.
        def divided(i):
            where, tail = stitched[i][3:]
            end = (*where, tail[-1].y0)
            return any(end < hk <= key for hk, _ in heads)

        onto = None
        if recent:
            prev_key, prev_lines, prev_measure, where, tail = stitched[recent[-1]]
            # Text set to a different measure, or in a different size, is a
            # different element, not the rest of this paragraph.  Without this,
            # a paragraph that happened to end its column full and unpunctuated
            # adopted whatever came next in reading order: a two-word table cell
            # in one paper, a full-width table caption spliced mid-sentence in
            # another, and in a third a whole table as wide as its column.
            if (_left_open(prev_lines, tail) and _starts_flush(group)
                    and (_same_measure(prev_measure, measure)
                         or _runs_on(tail, group))
                    and abs(_type_size(tail) - _type_size(group)) <= SIZE_TOL
                    and not divided(recent[-1])):
                onto = recent[-1]
            else:
                onto = _interrupted(stitched, recent, key, group, measure,
                                    pages[key[0]]["width"])
                if onto is not None and divided(onto):
                    onto = None
        if onto is None:
            recent.append(len(stitched))
            stitched.append((key, group, measure, key[:2], group))
            continue
        recent.remove(onto)
        recent.append(onto)
        prev_key, prev_lines, prev_measure, where, tail = stitched[onto]
        tail = tail + group if key[:2] == where else group
        stitched[onto] = (prev_key, prev_lines + group, prev_measure, key[:2], tail)

    pending = list(heads)
    paragraphs, section, stop = [], "", False
    for key, group, *_ in stitched:
        text = _join(group)
        if not text:
            continue
        first = group[0]
        while pending and pending[0][0] <= key:
            head_text = _clean_heading(pending.pop(0)[1].text)
            if head_text:
                section = head_text
                if _STOP_RE.match(head_text):
                    stop = True
        rects = _merge_rects(group)
        paragraphs.append(Paragraph(
            id=len(paragraphs),
            text=text,
            page=first.page,
            rects=rects,
            section=section,
            kind="tail" if stop else "body",
            anchor={"page": first.page, "x": first.x0, "y": first.y0},
        ))

    return {
        "pages": pages,
        "body_size": body,
        "paragraphs": [p.as_dict() for p in paragraphs],
        "full_text": "\n\n".join(p.text for p in paragraphs),
    }
