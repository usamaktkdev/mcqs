#!/usr/bin/env python3
r"""
ETEA Multi-Subject MCQ Bank PDF -> JSON Converter
=================================================

Converts ETEA MCQ Bank PDFs (Maths, Science, English, Islamiyat, Pak Studies,
Drawing Master, Health Education, Pedagogy, Computer Science — single or combined
chapters) into clean JSON files matching the 3-level web app schema:
[
  {
    "id": "c4_maths_ch1_q1",
    "qNum": 1,
    "question": "...",
    "options": ["Option A", "Option B", "Option C", "Option D"],
    "answerIndex": 0,
    "reason": "Shortest Method / One-Line Reason"
  }
]

Features:
- Supports PyMuPDF (`fitz`) and `pdfplumber` automatically.
- Coordinate-aware 2-column option layout extraction (`A)` / `C)` top, `B)` / `D)` bottom,
  plus `A)` / `B)` top, `C)` / `D)` bottom, 1-column vertical, and 4-column single-row).
- Works across all 9 ETEA subjects and combined-chapter PDFs (handles varied section
  headers, Chapter/Unit/Lesson/Part/Rule/Coverage banners, and multi-column Answer Keys).
- Strips metadata tags: [BOOK-ORIG, options added], [BOOK-Q→MCQ], [RULE], [VARIANT],
  [NEW], [STANDARD], [CONCEPT], [FACT], [GRAMMAR], P1-v1, PR1-v1, verify, and page refs.
- Parses Answer Key tables (bordered, zebra-striped, and borderless/text layouts) to
  match each Q# with its Key (A/B/C/D) and Shortest Method / One-Line Reason / Explanation.
- Runs a strict verification suite at the end so no Q# is ever silently skipped.

Usage:
  python scripts/pdf_to_json.py pdfs/class4/maths/ch1.pdf data/class4/maths/ch1.json
  python scripts/pdf_to_json.py pdfs/class5/science/ch1.pdf data/class5/science/ch1.json \
      --update-manifest --chapter-title "Unit 1: Classification of Living Things"

Dependencies (install one or both):
  pip install pdfplumber
  pip install pymupdf
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


LETTERS = ("A", "B", "C", "D")
LETTER_TO_INDEX = {"A": 0, "B": 1, "C": 2, "D": 3}

SUBJECT_DISPLAY_NAMES: Dict[str, str] = {
    "maths": "Maths",
    "science": "Science",
    "english": "English",
    "islamiyat": "Islamiyat",
    "pak_studies": "Pak Studies",
    "drawing_master": "Drawing Master",
    "health_education": "Health Education",
    "pedagogy": "Pedagogy",
    "computer_science": "Computer Science",
}


# ============================================================================
# Data Models
# ============================================================================

@dataclass
class WordBox:
    page: int
    x0: float
    top: float
    x1: float
    bottom: float
    text: str
    page_width: float
    page_height: float


@dataclass
class LineBox:
    page: int
    top: float
    bottom: float
    x0: float
    x1: float
    page_width: float
    page_height: float
    words: List[WordBox]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


@dataclass
class RawQuestion:
    q_num: int
    stem: str
    options: Dict[str, str] = field(default_factory=dict)
    duplicate: bool = False


@dataclass
class AnswerEntry:
    q_num: int
    key_letter: str
    reason: str = ""


# ============================================================================
# Text Cleaning & Metadata Tag Stripping
# ============================================================================

# Matches bracketed metadata tags across all subjects (Maths, Science, English, Islamiyat, Pak Studies, etc.)
_BRACKET_META_RE = re.compile(
    r"\[\s*(?:"
    r"BOOK[^\]]*"
    r"|(?:RULE|VARIANT|NEW|STANDARD|VERIFY|VERIFIED|MODIFIED|ADAPTED|ORIGINAL|ORIG|CONCEPT"
    r"|FACT|DEF|DEFINITION|GRAMMAR|VOCAB|VOCABULARY|COMPREHENSION|PEDAGOGY|SLO|BLOOM"
    r"|QURAN|HADITH|AYAH|HISTORY|DIAGRAM|ACTIVITY|PRACTICAL|OBJECTIVE"
    r"|ETEA|PAST|TEXTBOOK|EXERCISE|EXAMPLE|REVIEW|CHECK|MCQ|EASY|MEDIUM|HARD|SRC|SOURCE|REF|NOTE)"
    r"(?:[\s,:\-–—/|][^\]]*)?"
    r"|P[R]?\d+\s*[-_]\s*v\d+[^\]]*"
    r"|(?:p\.?|pg\.?|page)\s*\d+(?:\s*[-–—]\s*\d+)?[^\]]*"
    r"|[^\]]*\b(?:BOOK|ORIG|options\s+added|Q\s*(?:→|->)\s*MCQ|P[R]?\d+[-_]v\d+)\b[^\]]*"
    r")\s*\]",
    re.IGNORECASE,
)

# Trailing metadata block anchored by a primary source tag after the question stem:
# e.g. "...divisible by 3? [BOOK-ORIG, options added] p. 37, Try Yourself (B2) · P4-v1 · verify"
# or   "...months.[RULE] R7 — p. 128 Review Q5f · PR7-v2" (with or without a space before '[')
_SOURCE_TAG_START_RE = re.compile(
    r"\s*(\[\s*(?:BOOK[^\]]*|RULE|VARIANT|NEW|STANDARD|ORIG[^\]]*|CONCEPT|FACT|DEF(?:INITION)?|GRAMMAR|VOCAB(?:ULARY)?|SLO[^\]]*|ETEA[^\]]*|PAST[^\]]*)\s*\])(.*)$",
    re.IGNORECASE,
)
_META_TAIL_HINT_RE = re.compile(
    r"(?:^\s*$|P[R]?\d+\s*[-_]\s*v\d+|\bverify\b|\([BCRGT]\d+\)|\b[RGT]\d+\b|\bpp?\.\s*\d+|\[STANDARD\]|[·|•]|\bETEA\b)",
    re.IGNORECASE,
)

# Matches parenthesized tags like (p. 12), (pp. 25–26), (pp. 27, 30), (p. 20 Opening Bubble), (P1-v1), (verify), (BOOK-ORIG)
_PAREN_META_RE = re.compile(
    r"\(\s*(?:"
    r"(?:pp?\.?|pg\.?|page)\s*\d+(?:\s*[-–—,]\s*\d+)*(?:[^)]*)?"
    r"|P[R]?\d+\s*[-_]\s*v\d+[^)]*"
    r"|(?:verify|verified|new|rule|variant|book[^)]*)"
    r")\s*\)",
    re.IGNORECASE,
)

# Matches variant codes like P1-v1, PR1-v1, P12-v3, PR2_v1
_VARIANT_CODE_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\[|•·—–,;:/]))P[R]?\d+\s*[-_]\s*v\d+(?=$|[\s)\]|•·—–,;:/])",
    re.IGNORECASE,
)

# Matches edge or separator-bounded page refs (avoids deleting "on p. 39" inside genuine question prose)
_ABBREV_PAGE_RE = re.compile(
    r"(?:^\s*(?:pp?\.|pg\.)\s*\d+(?:\s*[-–—]\s*\d+)?(?=\s|$)"
    r"|(?<=[\s|•·—–])(?:pp?\.|pg\.)\s*\d+(?:\s*[-–—]\s*\d+)?\s*$)",
    re.IGNORECASE,
)
_SEP_PAGE_RE = re.compile(
    r"(?:[|•·—–]\s*)(?:page|pg\.?|pp?\.)\s*\d+(?:\s*[-–—]\s*\d+)?\s*(?=[|•·—–]|$)",
    re.IGNORECASE,
)

# Matches metadata "verify" (avoids stripping sentence verb "Verify that ...")
_SEP_VERIFY_RE = re.compile(
    r"(?:[|•·—–]\s*verify\b|\bverify\s*[|•·—–])",
    re.IGNORECASE,
)
_EDGE_VERIFY_RE = re.compile(
    r"(?:^\s*verify\b(?=\s+[A-Z0-9])|(?<=[?.!])\s*verify\s*$|\s+verify\s*$)",
)

# Suspicious residual metadata detector for post-parse verification
_RESIDUAL_TAG_RE = re.compile(
    r"\[(?:BOOK|RULE|VARIANT|NEW|STANDARD|VERIFY)[^\]]*\]|\bP[R]?\d+[-_]v\d+\b",
    re.IGNORECASE,
)


def normalize_whitespace(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "").replace("\u00ad", "")
    # Preserve compound hyphenated words split across PDF line wraps (e.g., "ten-\nthousands" -> "ten-thousands")
    text = re.sub(r"([A-Za-z0-9])-\s*\r?\n\s*([a-z])", r"\1-\2", text)
    text = re.sub(r"[ \t\r\n]+", " ", text)
    return text.strip()


def join_wrapped_lines(line_texts: Sequence[str]) -> str:
    """Join wrapped PDF lines while preserving compound hyphenated words like 'ninety-six'."""
    out = ""
    for seg in line_texts:
        seg = normalize_whitespace(seg)
        if not seg:
            continue
        if not out:
            out = seg
        elif re.search(r"[A-Za-z0-9]-$", out) and re.match(r"^[A-Za-z0-9]", seg):
            out = out + seg
        else:
            out = out + " " + seg
    return out.strip()


def normalize_science_subscripts(text: str) -> str:
    """Rejoin common chemical subscripts split by PDF extraction (e.g., 'O 2' -> 'O₂', 'CO 2' -> 'CO₂', 'H 2 O' -> 'H₂O')."""
    if not text:
        return ""
    text = re.sub(r"\bH\s*2\s*O\b", "H₂O", text)
    text = re.sub(r"\bCO\s*2\b", "CO₂", text)
    text = re.sub(r"\bO\s*2\b", "O₂", text)
    text = re.sub(r"\bN\s*2\b", "N₂", text)
    text = re.sub(r"\bH\s*2\b", "H₂", text)
    return text


def clean_question_text(raw: str) -> str:
    text = normalize_whitespace(raw)
    if not text:
        return ""

    # Strip leading Q# prefix if still attached
    text = re.sub(r"^Q\.?\s*\d+\s*[\.\):\-]?\s*", "", text, flags=re.IGNORECASE)

    # Strip trailing metadata block starting with a primary source tag after the question body
    # (e.g. "...divisible by 3? [BOOK-ORIG, options added] p. 37, Try Yourself (B2) · P4-v1")
    m_src = _SOURCE_TAG_START_RE.search(text)
    if m_src:
        prefix = text[: m_src.start()].strip()
        tail = m_src.group(2)
        prefix_non_tag = normalize_whitespace(_BRACKET_META_RE.sub(" ", prefix))
        if len(prefix_non_tag) >= 10 and "?" not in tail and _META_TAIL_HINT_RE.search(tail):
            text = prefix

    # Iteratively strip bracket/paren/inline metadata tags until stable
    for _ in range(3):
        prev = text
        text = _BRACKET_META_RE.sub(" ", text)
        text = _PAREN_META_RE.sub(" ", text)
        text = _VARIANT_CODE_RE.sub(" ", text)
        text = _ABBREV_PAGE_RE.sub(" ", text)
        text = _SEP_PAGE_RE.sub(" ", text)
        text = _SEP_VERIFY_RE.sub(" ", text)
        text = _EDGE_VERIFY_RE.sub(" ", text)
        # Remove empty brackets/parens left behind
        text = re.sub(r"\[\s*[,;:|•·\-–—]*\s*\]", " ", text)
        text = re.sub(r"\(\s*[,;:|•·\-–—]*\s*\)", " ", text)
        text = normalize_whitespace(text)
        # Remove stray leading separators left after stripping prefix tags
        text = re.sub(r"^(?:[|•·—–\-:,;]+)\s*", "", text)
        # Remove stray trailing separators (keep ? ! . ) ] %)
        text = re.sub(r"\s*[|•·—–]+$", "", text)
        text = normalize_whitespace(text)
        if text == prev:
            break

    # Tidy spacing before punctuation (keep "..." ellipses and leading decimals like ".5" intact)
    text = normalize_science_subscripts(text)
    text = re.sub(r"\s+([?,;:])", r"\1", text)
    text = re.sub(r"(?<!\.)\s+\.(?![.\d])", ".", text)
    return text.strip()


def clean_option_text(raw: str) -> str:
    text = normalize_whitespace(raw)
    # Strip leading option label if any slipped through
    text = re.sub(r"^(?:\([A-D]\)|[A-D]\s*[\)\.])\s*", "", text)
    # Strip any stray bracketed verify/page tag on an option
    text = _BRACKET_META_RE.sub(" ", text)
    text = _PAREN_META_RE.sub(" ", text)
    text = normalize_whitespace(text)
    text = normalize_science_subscripts(text)
    text = re.sub(r"\s+([,;:])", r"\1", text)
    return text.strip()


def clean_reason_text(raw: str) -> str:
    text = normalize_whitespace(raw)
    text = _BRACKET_META_RE.sub(" ", text)
    text = _VARIANT_CODE_RE.sub(" ", text)
    text = re.sub(r"^(?:[|•·—–\-:]+)\s*", "", text)
    text = normalize_whitespace(text)
    text = normalize_science_subscripts(text)
    text = re.sub(r"\s+([?,;:])", r"\1", text)
    text = re.sub(r"(?<!\.)\s+\.(?![.\d])", ".", text)
    return text.strip()


# ============================================================================
# PDF Backend Loading (PyMuPDF `fitz` or `pdfplumber`)
# ============================================================================

def detect_backend(requested: str) -> str:
    has_fitz = importlib.util.find_spec("fitz") is not None
    has_pdfium = importlib.util.find_spec("pypdfium2") is not None
    has_plumber = importlib.util.find_spec("pdfplumber") is not None

    if requested == "fitz":
        if not has_fitz:
            raise RuntimeError("PyMuPDF (fitz) is not installed. Run: pip install pymupdf")
        return "fitz"
    if requested == "pypdfium2":
        if not has_pdfium:
            raise RuntimeError("pypdfium2 is not installed. Run: pip install pypdfium2")
        return "pypdfium2"
    if requested == "pdfplumber":
        if not has_plumber:
            raise RuntimeError("pdfplumber is not installed. Run: pip install pdfplumber")
        return "pdfplumber"

    if has_fitz:
        return "fitz"
    if has_pdfium:
        return "pypdfium2"
    if has_plumber:
        return "pdfplumber"
    raise RuntimeError(
        "No PDF library found. Install pypdfium2, PyMuPDF, or pdfplumber:\n"
        "  pip install pypdfium2\n"
        "  # or: pip install pymupdf\n"
        "  # or: pip install pdfplumber"
    )


def extract_pdf_pages_fitz(pdf_path: Path) -> Tuple[List[List[WordBox]], List[List[List[List[str]]]]]:
    """Return (words_per_page, tables_per_page) using PyMuPDF."""
    fitz: Any = importlib.import_module("fitz")

    words_per_page: List[List[WordBox]] = []
    tables_per_page: List[List[List[List[str]]]] = []

    with fitz.open(str(pdf_path)) as doc:
        for p_idx, page in enumerate(doc):
            pw = float(page.rect.width)
            ph = float(page.rect.height)

            raw_words = page.get_text("words") or []
            p_words: List[WordBox] = []
            for w in raw_words:
                x0, y0, x1, y1, text = float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])
                text = normalize_whitespace(text)
                if text:
                    p_words.append(WordBox(p_idx, x0, y0, x1, y1, text, pw, ph))
            words_per_page.append(p_words)

            p_tables: List[List[List[str]]] = []
            if hasattr(page, "find_tables"):
                try:
                    found = page.find_tables()
                    for tbl in getattr(found, "tables", []) or []:
                        extracted = tbl.extract() or []
                        cleaned = [
                            [normalize_whitespace(cell or "") for cell in row]
                            for row in extracted
                            if row and any(normalize_whitespace(c or "") for c in row)
                        ]
                        if cleaned:
                            p_tables.append(cleaned)
                except Exception:
                    pass
            tables_per_page.append(p_tables)

    return words_per_page, tables_per_page


def extract_pdf_pages_pypdfium2(pdf_path: Path) -> Tuple[List[List[WordBox]], List[List[List[List[str]]]]]:
    """
    Ultra-fast native C++ PDFium word-box extractor (~50-70x faster than pdfplumber).
    Uses exact character boxes and vertical overlap so punctuation ('.', '—', subscripts)
    stays attached cleanly while column jumps split cleanly into separate WordBoxes.
    """
    pdfium: Any = importlib.import_module("pypdfium2")
    raw: Any = importlib.import_module("pypdfium2.raw")

    words_per_page: List[List[WordBox]] = []
    tables_per_page: List[List[List[List[str]]]] = []

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        for p_idx in range(len(doc)):
            page = doc[p_idx]
            pw, ph = page.get_size()
            pw, ph = float(pw), float(ph)
            tp = page.get_textpage()
            n_chars = tp.count_chars()

            p_words: List[WordBox] = []
            cur_chars: List[str] = []
            wx0 = wtop = 1e9
            wx1 = wbot = -1e9
            prev_left: Optional[float] = None
            prev_right: Optional[float] = None

            def flush_word() -> None:
                nonlocal cur_chars, wx0, wtop, wx1, wbot
                if cur_chars:
                    txt = normalize_whitespace("".join(cur_chars))
                    if txt:
                        p_words.append(WordBox(p_idx, wx0, wtop, wx1, wbot, txt, pw, ph))
                cur_chars = []
                wx0 = wtop = 1e9
                wx1 = wbot = -1e9

            for i in range(n_chars):
                cp = int(raw.FPDFText_GetUnicode(tp, i))
                if cp in (0, 0xFFFE, 0xFFFF):
                    flush_word()
                    prev_left = None
                    prev_right = None
                    continue
                # PDFium encodes wrapped line-end hyphens as U+0002 (kGeneratedHyphen)
                if cp == 0x0002:
                    ch = "-"
                else:
                    ch = chr(cp)
                    if ch.isspace():
                        flush_word()
                        prev_left = None
                        prev_right = None
                        continue
                    if cp < 32:
                        continue

                left, bottom_pdf, right, top_pdf = tp.get_charbox(i)
                y_top = ph - float(top_pdf)
                y_bot = ph - float(bottom_pdf)
                left_f = float(left)
                right_f = float(right)

                if cur_chars and prev_right is not None:
                    # Same visual line if bounding boxes vertically overlap within 2.5pt tolerance
                    same_line = not (y_bot < wtop - 2.5 or y_top > wbot + 2.5)
                    word_h = max(wbot - wtop, y_bot - y_top, 6.0)
                    horiz_gap = left_f - prev_right
                    # PDFium decomposes ligature glyphs (fi, fl, ff, ffi, ffl) into multiple
                    # characters sharing the exact same charbox — never split them mid-word.
                    is_same_ligature_box = (
                        prev_left is not None
                        and abs(left_f - prev_left) < 0.5
                        and abs(right_f - prev_right) < 0.5
                    )
                    # Split on line change, backward horizontal jump (non-ligature), or column/space gap
                    if (not same_line) or ((not is_same_ligature_box) and horiz_gap < -3.0) or horiz_gap > max(2.2, word_h * 0.26):
                        flush_word()

                cur_chars.append(ch)
                if left_f < wx0:
                    wx0 = left_f
                if right_f > wx1:
                    wx1 = right_f
                if y_top < wtop:
                    wtop = y_top
                if y_bot > wbot:
                    wbot = y_bot
                prev_left = left_f
                prev_right = right_f

            flush_word()
            tp.close()
            page.close()
            words_per_page.append(p_words)
            tables_per_page.append([])
    finally:
        doc.close()

    return words_per_page, tables_per_page


def extract_pdf_pages_plumber(pdf_path: Path) -> Tuple[List[List[WordBox]], List[List[List[List[str]]]]]:
    """Return (words_per_page, tables_per_page) using pdfplumber."""
    pdfplumber: Any = importlib.import_module("pdfplumber")

    words_per_page: List[List[WordBox]] = []
    tables_per_page: List[List[List[List[str]]]] = []

    with pdfplumber.open(str(pdf_path)) as pdf:
        for p_idx, page in enumerate(pdf.pages):
            pw = float(page.width)
            ph = float(page.height)

            raw_words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
            p_words: List[WordBox] = []
            for w in raw_words:
                text = normalize_whitespace(str(w.get("text", "")))
                if text:
                    p_words.append(
                        WordBox(
                            p_idx,
                            float(w["x0"]),
                            float(w["top"]),
                            float(w["x1"]),
                            float(w["bottom"]),
                            text,
                            pw,
                            ph,
                        )
                    )
            words_per_page.append(p_words)

            p_tables: List[List[List[str]]] = []
            try:
                for extracted in page.extract_tables() or []:
                    cleaned = [
                        [normalize_whitespace(cell or "") for cell in row]
                        for row in extracted
                        if row and any(normalize_whitespace(c or "") for c in row)
                    ]
                    if cleaned:
                        p_tables.append(cleaned)
            except Exception:
                pass
            tables_per_page.append(p_tables)

    return words_per_page, tables_per_page


# ============================================================================
# Line Grouping, Header/Footer Filtering & Section Splitting
# ============================================================================

_PAGE_FOOTER_RE = re.compile(
    r"^(?:[-–—]\s*)?(?:page\s*)?\d+(?:\s*(?:of|/)\s*\d+)?(?:\s*[-–—])?$",
    re.IGNORECASE,
)

_ANSWER_KEY_HEADING_RE = re.compile(
    r"^\s*(?:(?:section\s*)?(?:\d+|[IVX]+)\s*[\.\):\-–—]\s*)?"
    r"(?:complete\s+|full\s+|combined\s+)?"
    r"(?:answer\s*keys?|correct\s+answers?"
    r"|answers?\s*(?:&|and)\s*(?:solutions?|reasons?|explanations?|shortest\s*methods?|rationales?)"
    r"|solutions?\s*(?:&|and)\s*(?:answer\s*)?keys?"
    r"|key\s*(?:&|and)\s*(?:shortest\s*methods?|one[\-\s]?line\s*reasons?|reasons?|explanations?|solutions?))\b",
    re.IGNORECASE,
)

_POST_ANSWER_KEY_HEADING_RE = re.compile(
    r"^\s*(?:(?:section\s*)?(?:\d+|[IVX]+)\s*[\.\):\-–—]\s*)?"
    r"(?:final\s+(?:[\w&/\-]+\s+){0,4}audit|audit\s+summary|completeness\s+(?:audit|verification)|summary\s*(?:&|and)\s*audit"
    r"|verification\s+summary|quality\s+(?:audit|check)|coverage\s+(?:audit|summary|table)|appendix|verify\s+notes?)\b",
    re.IGNORECASE,
)

# Primary group banners (C1:, C2 (pp. 3–4):, C5 :, R8 [RULE]:, G1:, T1:, Coverage Item ...) always flush cleanly.
_COVERAGE_BANNER_RE = re.compile(
    r"^(?:[CRGT]\d+(?:\s*\([^)]+\))?(?:\s*\[[^\]]+\])?\s*:|Coverage\s+Item\s+C?\d+\b|Rule\s+\d+\s*:|Topic\s+\d+\s*:)",
    re.IGNORECASE,
)

# Standalone metadata badge lines placed ABOVE each Q#. in Science/other-subject PDFs:
# e.g., "[BOOK-ORIG] p. 2, Point to Ponder! (options added) · C1 · B2 · P11-v1"
# or    "[NEW] p. 13, Brain (Past-Paper Link) · C10 · P8-v11"
_PRE_QUESTION_META_LINE_RE = re.compile(
    r"^\[\s*(?:BOOK[^\]]*|RULE|VARIANT|NEW|STANDARD|ORIG[^\]]*|CONCEPT|FACT|DEF(?:INITION)?|GRAMMAR|VOCAB(?:ULARY)?|SLO[^\]]*|ETEA[^\]]*|PAST[^\]]*)\s*\]",
    re.IGNORECASE,
)

# Combined-chapter / multi-subject section dividers (e.g., "Unit 2: Ecosystems", "Chapter 3: Grammar", "Part B: ...").
# Only flushed when no question is open or after options A)-D) have already started in the current question
# so quoted headings inside a comprehension/reading stem are never falsely split.
_SECTION_DIVIDER_BANNER_RE = re.compile(
    r"^(?:(?:Chapter|Unit|Lesson|Module|Theme|Section|Part)\s+(?:\d+|[IVX]+|[A-Z])(?:\s*\([^)]+\))?(?:\s*\[[^\]]+\])?\s*:)",
    re.IGNORECASE,
)

_QUESTION_START_RE = re.compile(
    r"^Q\.?\s*(\d+)\s*[\.\):](?:\s|$)",
    re.IGNORECASE,
)

_MCQ_BANK_HEADING_RE = re.compile(
    r"^\s*(?:(?:section\s*)?(?:\d+|[IVX]+)\s*[\.\):\-–—]\s*)?"
    r"(?:complete\s+|full\s+|combined\s+)?(?:etea\s+)?(?:mcqs?\s*bank|multiple\s+choice\s+questions?)\b",
    re.IGNORECASE,
)

_ANSWER_TABLE_HEADER_RE = re.compile(
    r"^\s*(?:Q\.?\s*#(?=\s|$)|Q\.?\s*No\.?\b|Sr\.?\s*No\.?\b|No\.(?=\s|$)).*\b(?:Key|Correct|Ans(?:wer)?)\b",
    re.IGNORECASE,
)


def group_words_into_lines(words: List[WordBox], y_tolerance: float = 3.8) -> List[LineBox]:
    if not words:
        return []

    sorted_words = sorted(words, key=lambda w: (w.top, w.x0))
    clusters: List[List[WordBox]] = []

    for w in sorted_words:
        placed = False
        w_mid = (w.top + w.bottom) / 2.0
        w_h = w.bottom - w.top
        for cluster in reversed(clusters[-5:]):
            c_top = min(cw.top for cw in cluster)
            c_bot = max(cw.bottom for cw in cluster)
            c_mid = (c_top + c_bot) / 2.0
            # Baseline-aligned low-profile glyphs (e.g., "____" blanks, commas, dots) sit near c_bot
            # rather than c_top/c_mid, so match them against the line's baseline too.
            is_baseline_glyph = (
                w_h <= 3.5
                and (c_top - 1.0) <= w.top <= (c_bot + 2.5)
                and abs(w.bottom - c_bot) <= 3.2
            )
            if abs(w.top - c_top) <= y_tolerance or abs(w_mid - c_mid) <= y_tolerance or is_baseline_glyph:
                cluster.append(w)
                placed = True
                break
        if not placed:
            clusters.append([w])

    lines: List[LineBox] = []
    for cluster in clusters:
        cluster.sort(key=lambda w: w.x0)
        lines.append(
            LineBox(
                page=cluster[0].page,
                top=min(w.top for w in cluster),
                bottom=max(w.bottom for w in cluster),
                x0=min(w.x0 for w in cluster),
                x1=max(w.x1 for w in cluster),
                page_width=cluster[0].page_width,
                page_height=cluster[0].page_height,
                words=cluster,
            )
        )

    lines.sort(key=lambda ln: (ln.top, ln.x0))
    return lines


def _header_footer_signature(text: str) -> str:
    return re.sub(r"\d+", "#", normalize_whitespace(text)).lower()


def detect_running_headers_footers(lines_per_page: List[List[LineBox]]) -> Set[str]:
    """
    Detect repeated running page headers and footers automatically (works across any Class 4-10 PDF).
    Any line in the top 10% or bottom 10% whose digit-normalized text repeats across >= 3 pages
    is treated as a running header/footer.
    """
    page_counts: Dict[str, int] = {}
    for lines in lines_per_page:
        seen_on_page: Set[str] = set()
        for ln in lines:
            near_top = ln.bottom < ln.page_height * 0.11
            near_bottom = ln.top > ln.page_height * 0.89
            if not (near_top or near_bottom):
                continue
            txt = ln.text.strip()
            if not txt or _QUESTION_START_RE.match(txt) or _COVERAGE_BANNER_RE.match(txt):
                continue
            sig = _header_footer_signature(txt)
            if sig:
                seen_on_page.add(sig)
        for sig in seen_on_page:
            page_counts[sig] = page_counts.get(sig, 0) + 1

    min_pages = max(3, int(len(lines_per_page) * 0.2)) if len(lines_per_page) >= 5 else 3
    return {sig for sig, cnt in page_counts.items() if cnt >= min_pages}


def is_running_footer_or_header(line: LineBox, repeated_sigs: Optional[Set[str]] = None) -> bool:
    txt = line.text.strip()
    if not txt:
        return True
    near_bottom = line.top > line.page_height * 0.89
    near_top = line.bottom < line.page_height * 0.11
    if (near_bottom or near_top) and _PAGE_FOOTER_RE.match(txt):
        return True
    if repeated_sigs and (near_bottom or near_top):
        if _header_footer_signature(txt) in repeated_sigs:
            return True
    return False


def find_mcq_bank_start_boundary(
    lines_per_page: List[List[LineBox]],
    repeated_sigs: Optional[Set[str]] = None,
) -> Optional[Tuple[int, float]]:
    """
    Find (page_idx, bottom_y) of the explicit MCQ Bank section heading (e.g.,
    '5. Complete ETEA MCQ Bank (Q1–Q353)'), skipping Table-of-Contents entries on Page 1.
    Prevents earlier short-answer 'Quick Test' Q1:/Q2: items in Mastery Checklists from
    polluting the MCQ Bank.
    """
    page0_candidate: Optional[Tuple[int, float]] = None
    for p_idx, lines in enumerate(lines_per_page):
        for ln in lines:
            if is_running_footer_or_header(ln, repeated_sigs):
                continue
            txt = ln.text.strip()
            if not _MCQ_BANK_HEADING_RE.match(txt):
                continue
            # Skip TOC summary bullets (e.g., "5. Complete MCQ Bank (Q1–Q353) — Grouped by C#..." or ".... 20")
            if re.search(r"—\s*\S.{10,}|\.{3,}\s*\d+\s*$", txt):
                continue
            if p_idx >= 1:
                return (p_idx, ln.bottom)
            if page0_candidate is None:
                page0_candidate = (p_idx, ln.bottom)
    return page0_candidate


def find_answer_key_boundary(
    lines_per_page: List[List[LineBox]],
    repeated_sigs: Optional[Set[str]] = None,
    start_boundary: Optional[Tuple[int, float]] = None,
) -> Optional[Tuple[int, float]]:
    """
    Find (page_idx, top_y) where the Answer Key section starts.
    Requires having seen at least one real MCQ (Q# plus option marker) first so
    Table-of-Contents entries and pre-bank Quick Tests never trigger false matches.
    """
    seen_question = False
    seen_option = False
    for p_idx, lines in enumerate(lines_per_page):
        if start_boundary and p_idx < start_boundary[0]:
            continue
        for ln in lines:
            if start_boundary and p_idx == start_boundary[0] and ln.top < start_boundary[1] - 2.0:
                continue
            if is_running_footer_or_header(ln, repeated_sigs):
                continue
            txt = ln.text.strip()
            if _QUESTION_START_RE.match(txt) and ln.x0 < ln.page_width * 0.25:
                seen_question = True
                continue
            if seen_question and not seen_option:
                if re.search(r"(?:^|\s)\(?[A-D]\)\s*\S", txt):
                    seen_option = True
            if seen_question and seen_option:
                # Real section headings never start lowercase or end with '?' (avoids wrapped stems like 'correct answer?')
                if not txt.endswith("?") and not txt[0].islower() and _ANSWER_KEY_HEADING_RE.match(txt):
                    return (p_idx, ln.top)
                if _ANSWER_TABLE_HEADER_RE.search(txt):
                    return (p_idx, ln.top)
    return None


def find_answer_key_end_boundary(
    lines_per_page: List[List[LineBox]],
    start_boundary: Tuple[int, float],
    repeated_sigs: Optional[Set[str]] = None,
) -> Optional[Tuple[int, float]]:
    """Find (page_idx, top_y) where a post-Answer-Key section (e.g., '5. Final Audit') begins."""
    start_p, start_y = start_boundary
    for p_idx in range(start_p, len(lines_per_page)):
        for ln in lines_per_page[p_idx]:
            if p_idx == start_p and ln.top <= start_y + 2.0:
                continue
            if is_running_footer_or_header(ln, repeated_sigs):
                continue
            if _POST_ANSWER_KEY_HEADING_RE.match(ln.text.strip()):
                return (p_idx, ln.top)
    return None


# ============================================================================
# Coordinate-Aware MCQ & 2-Column Option Extractor
# ============================================================================

# Matches glued or standalone option markers like "A)", "A)7,000", "(A)", "(A)7,000"
_OPT_TOKEN_PRIMARY_RE = re.compile(r"^(\(?([A-D])\))(.*)$")
_OPT_TOKEN_DOT_RE = re.compile(r"^([A-D]\.)(.*)$")


def split_glued_option_tokens(words: List[WordBox]) -> List[WordBox]:
    """
    Split glued tokens like 'A)7,000' into 'A)' + '7,000' with proportional x coords
    so option marker detection always sees clean marker tokens.
    """
    out: List[WordBox] = []
    for w in words:
        m = _OPT_TOKEN_PRIMARY_RE.match(w.text)
        if m and m.group(3):
            marker_str = m.group(1)
            rest_str = m.group(3).strip()
            width = max(w.x1 - w.x0, 1.0)
            frac = min(len(marker_str) / max(len(w.text), 1), 0.5)
            split_x = w.x0 + width * frac
            out.append(WordBox(w.page, w.x0, w.top, split_x, w.bottom, marker_str, w.page_width, w.page_height))
            if rest_str:
                out.append(WordBox(w.page, split_x + 0.5, w.top, w.x1, w.bottom, rest_str, w.page_width, w.page_height))
        else:
            out.append(w)
    return out


def match_option_marker(token: str, mode: str = "paren_right") -> Optional[str]:
    if mode == "paren_right":
        m = re.match(r"^([A-D])\)$", token)
        return m.group(1) if m else None
    if mode == "paren_both":
        m = re.match(r"^\(([A-D])\)$", token)
        return m.group(1) if m else None
    if mode == "primary":
        m = _OPT_TOKEN_PRIMARY_RE.match(token)
        if m and not m.group(3):
            return m.group(2)
        return None
    if mode == "dot":
        m2 = _OPT_TOKEN_DOT_RE.match(token)
        if m2 and not m2.group(2):
            return m2.group(1)[0]
    return None


def find_option_markers(words: List[WordBox]) -> List[Tuple[int, str, WordBox]]:
    """
    Locate the 4 option markers A, B, C, D within a question's WordBox list.
    Tries strict A) style first (prevents SI units like 'Ampere (A)' or 'Coulomb (C)'
    from hijacking markers), then strict (A), then mixed A)/(A), then A. style.
    """
    for mode in ("paren_right", "paren_both", "primary", "dot"):
        candidates: Dict[str, List[Tuple[int, WordBox]]] = {k: [] for k in LETTERS}
        for idx, w in enumerate(words):
            letter = match_option_marker(w.text, mode=mode)
            if letter:
                candidates[letter].append((idx, w))

        # Prefer the LAST valid sequence of A..D (in case a stem ever mentions "A)")
        if all(candidates[k] for k in LETTERS):
            chosen: List[Tuple[int, str, WordBox]] = []
            # Pick the last A that still has B, C, D appearing at or after A's y-position (minus small tolerance)
            # and never strictly to the left of A on the same visual line.
            best_a = None
            for a_idx, a_w in reversed(candidates["A"]):
                others_ok = True
                for k in ("B", "C", "D"):
                    if not any(
                        (ow.page > a_w.page)
                        or (
                            ow.page == a_w.page
                            and ow.top >= a_w.top - 6.0
                            and not (abs(ow.top - a_w.top) <= 6.0 and ow.x0 < a_w.x0 - 4.0)
                        )
                        for _, ow in candidates[k]
                    ):
                        others_ok = False
                        break
                if others_ok:
                    best_a = (a_idx, a_w)
                    break

            if best_a is None:
                best_a = candidates["A"][-1]

            a_idx, a_w = best_a
            chosen.append((a_idx, "A", a_w))
            for k in ("B", "C", "D"):
                valid = [
                    (idx, ow)
                    for idx, ow in candidates[k]
                    if (ow.page > a_w.page)
                    or (
                        ow.page == a_w.page
                        and ow.top >= a_w.top - 6.0
                        and not (abs(ow.top - a_w.top) <= 6.0 and ow.x0 < a_w.x0 - 4.0)
                    )
                ]
                pick = valid[0] if valid else candidates[k][-1]
                chosen.append((pick[0], k, pick[1]))
            return chosen

        # If not all 4 found with earlier passes, return partial matches only on final pass
        if mode == "dot":
            partial: List[Tuple[int, str, WordBox]] = []
            for k in LETTERS:
                if candidates[k]:
                    idx, w = candidates[k][-1]
                    partial.append((idx, k, w))
            if partial:
                return partial

    return []


def words_to_ordered_text(words: List[WordBox]) -> str:
    if not words:
        return ""
    by_page: Dict[int, List[WordBox]] = {}
    for w in words:
        by_page.setdefault(w.page, []).append(w)

    parts: List[str] = []
    for p in sorted(by_page):
        lines = group_words_into_lines(by_page[p])
        for ln in lines:
            parts.append(ln.text)
    return join_wrapped_lines(parts)


def extract_column_options(
    col_words: List[WordBox],
    col_markers: List[Tuple[str, WordBox]],
) -> Dict[str, str]:
    """
    Given words belonging to a single vertical column and the markers inside that column,
    slice text top-to-bottom per marker while preserving compound hyphenated line wraps.
    """
    if not col_markers:
        return {}

    markers_sorted = sorted(col_markers, key=lambda item: (item[1].page, item[1].top, item[1].x0))
    marker_ids = {id(m[1]) for m in markers_sorted}
    id_to_letter = {id(mw): letter for letter, mw in markers_sorted}

    by_page: Dict[int, List[WordBox]] = {}
    for w in col_words:
        by_page.setdefault(w.page, []).append(w)

    result_lines: Dict[str, List[str]] = {letter: [] for letter, _ in markers_sorted}
    current_letter: Optional[str] = None

    for p in sorted(by_page):
        for ln in group_words_into_lines(by_page[p]):
            line_buf: List[str] = []
            for w in ln.words:
                if id(w) in marker_ids:
                    if current_letter is not None and line_buf:
                        result_lines[current_letter].append(" ".join(line_buf))
                        line_buf = []
                    current_letter = id_to_letter[id(w)]
                    continue
                if current_letter is not None:
                    line_buf.append(w.text)
            if current_letter is not None and line_buf:
                result_lines[current_letter].append(" ".join(line_buf))

    return {k: clean_option_text(join_wrapped_lines(v)) for k, v in result_lines.items()}


def parse_single_question_boxes(q_num: int, raw_words: List[WordBox]) -> RawQuestion:
    words = split_glued_option_tokens(raw_words)
    markers = find_option_markers(words)

    if not markers:
        return RawQuestion(q_num=q_num, stem=clean_question_text(words_to_ordered_text(words)), options={})

    # Determine where the options block begins (earliest marker by page, top)
    first_marker_box = min((m[2] for m in markers), key=lambda b: (b.page, b.top, b.x0))
    first_page = first_marker_box.page
    first_top = first_marker_box.top

    stem_words: List[WordBox] = []
    option_words: List[WordBox] = []

    for w in words:
        if w.page < first_page:
            stem_words.append(w)
        elif w.page == first_page and w.top < first_top - 4.0:
            stem_words.append(w)
        elif (
            w.page == first_page
            and abs(w.top - first_top) <= 4.0
            and w.x1 < first_marker_box.x0 - 4.0
        ):
            # Stem ended on the same line right before A)
            stem_words.append(w)
        else:
            option_words.append(w)

    stem = clean_question_text(words_to_ordered_text(stem_words))

    # Inspect marker geometry to choose 4-col / 2-col / 1-col extraction
    marker_pairs = [(letter, box) for _, letter, box in markers]
    page_w = first_marker_box.page_width or 600.0
    xs = [b.x0 for _, b in marker_pairs]
    pages = {b.page for _, b in marker_pairs}
    tops = [b.top for _, b in marker_pairs]

    options: Dict[str, str] = {}

    # Case 1: Single horizontal row (all 4 markers on same page & same line)
    if len(marker_pairs) >= 2 and len(pages) == 1 and (max(tops) - min(tops) <= 6.0):
        ordered_m = sorted(marker_pairs, key=lambda item: item[1].x0)
        marker_id_map = {id(b): l for l, b in ordered_m}
        # Assign each word to the nearest marker to its left
        buckets: Dict[str, List[WordBox]] = {l: [] for l, _ in ordered_m}
        for w in option_words:
            if id(w) in marker_id_map:
                continue
            chosen_l = ordered_m[0][0]
            for l, b in ordered_m:
                if w.x0 >= b.x0 - 4.0:
                    chosen_l = l
            buckets[chosen_l].append(w)
        options = {l: clean_option_text(words_to_ordered_text(ws)) for l, ws in buckets.items()}

    # Case 2: 2-column layout (e.g., A/C top & B/D bottom, OR A/B top & C/D bottom)
    elif len(marker_pairs) >= 2 and (max(xs) - min(xs) > page_w * 0.14):
        min_x = min(xs)
        max_x = max(xs)
        midpoint = (min_x + max_x) / 2.0

        left_markers = [(l, b) for l, b in marker_pairs if b.x0 < midpoint]
        right_markers = [(l, b) for l, b in marker_pairs if b.x0 >= midpoint]

        if left_markers and right_markers:
            # Place column split just left of the right column's markers
            right_min_x = min(b.x0 for _, b in right_markers)
            split_x = right_min_x - 8.0

            left_words = [w for w in option_words if w.x0 < split_x]
            right_words = [w for w in option_words if w.x0 >= split_x]

            options.update(extract_column_options(left_words, left_markers))
            options.update(extract_column_options(right_words, right_markers))
        else:
            options = extract_column_options(option_words, marker_pairs)

    # Case 3: 1-column vertical layout
    else:
        options = extract_column_options(option_words, marker_pairs)

    # Fallback: if coordinate slicing missed any option, try regex on options text
    if len([k for k in LETTERS if options.get(k)]) < 4:
        fallback = parse_options_from_plain_text(words_to_ordered_text(option_words))
        for k in LETTERS:
            if not options.get(k) and fallback.get(k):
                options[k] = fallback[k]

    return RawQuestion(q_num=q_num, stem=stem, options=options)


def extract_questions_from_lines(
    lines_per_page: List[List[LineBox]],
    boundary: Optional[Tuple[int, float]],
    repeated_sigs: Optional[Set[str]] = None,
    start_boundary: Optional[Tuple[int, float]] = None,
) -> List[RawQuestion]:
    questions: List[RawQuestion] = []
    current_q_num: Optional[int] = None
    current_words: List[WordBox] = []

    for p_idx, lines in enumerate(lines_per_page):
        if start_boundary and p_idx < start_boundary[0]:
            continue
        if boundary and p_idx > boundary[0]:
            break

        for ln in lines:
            if start_boundary and p_idx == start_boundary[0] and ln.top < start_boundary[1] - 2.0:
                continue
            if boundary and p_idx == boundary[0] and ln.top >= boundary[1] - 2.0:
                break
            if is_running_footer_or_header(ln, repeated_sigs):
                continue

            txt = ln.text.strip()

            m = _QUESTION_START_RE.match(txt)
            is_q_start = bool(m and ln.x0 < ln.page_width * 0.28)
            if is_q_start and m is not None:
                # Guard against wrapped parenthetical citations like "(... Ex. A\nQ2)" inside a stem/option
                if re.match(r"^Q\.?\s*\d+\)\s*$", txt, re.IGNORECASE):
                    is_q_start = False
                elif current_q_num is not None and txt[m.end() - 1 : m.end()] == ")":
                    prev_txt = " ".join(w.text for w in current_words)
                    if prev_txt.count("(") > prev_txt.count(")"):
                        is_q_start = False

            if is_q_start:
                if current_q_num is not None:
                    questions.append(parse_single_question_boxes(current_q_num, current_words))
                current_q_num = int(m.group(1))
                current_words = list(ln.words)
                continue

            # Coverage/Rule/Topic banners (e.g., "C2 (pp. 3–4): ...", "R12 [STANDARD]: ..."),
            # combined-chapter section dividers ("Unit 2: ..."), and pre-question metadata badge lines
            # ("[BOOK-ORIG] p. 2 ... · C1 · B2 · P11-v1" appearing right before the next Q#.)
            # end the preceding question cleanly and skip wrapped lines until the next Q#. begins.
            is_primary_banner = bool(ln.x0 < ln.page_width * 0.25 and _COVERAGE_BANNER_RE.match(txt))
            is_post_opt_boundary = False
            if not is_primary_banner and ln.x0 < ln.page_width * 0.25 and (
                _SECTION_DIVIDER_BANNER_RE.match(txt) or _PRE_QUESTION_META_LINE_RE.match(txt)
            ):
                has_opts = any(
                    match_option_marker(w.text, mode="primary") is not None
                    for w in split_glued_option_tokens(current_words)
                )
                is_post_opt_boundary = current_q_num is None or has_opts

            if is_primary_banner or is_post_opt_boundary:
                if current_q_num is not None:
                    questions.append(parse_single_question_boxes(current_q_num, current_words))
                    current_q_num = None
                    current_words = []
                continue

            if current_q_num is not None:
                current_words.extend(ln.words)

    if current_q_num is not None:
        questions.append(parse_single_question_boxes(current_q_num, current_words))

    return questions


# ============================================================================
# Plain-Text MCQ & Option Parser (Used for --from-text & Fallback)
# ============================================================================

_INLINE_OPT_SPLIT_RE = re.compile(
    r"(?:^|(?<=\s))(\(?([A-D])\))\s*",
)


def parse_options_from_plain_text(text: str) -> Dict[str, str]:
    """
    Parse options from plain text, supporting both:
      A) 7,000    C) 700,000
      B) 70,000   D) 700
    and 1-column vertical layouts, mapping cleanly into {'A':..., 'B':..., 'C':..., 'D':...}.
    """
    matches = list(_INLINE_OPT_SPLIT_RE.finditer(text))
    if not matches:
        return {}

    opts: Dict[str, str] = {}
    for i, m in enumerate(matches):
        letter = m.group(2)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        val = clean_option_text(text[start:end])
        if val and letter not in opts:
            opts[letter] = val
    return opts


def parse_plain_text_document(full_text: str) -> Tuple[List[RawQuestion], Dict[int, AnswerEntry]]:
    """Parse an entire plain-text dump (MCQ Bank + Answer Key)."""
    lines = full_text.splitlines()
    split_idx = len(lines)
    seen_q = False

    for i, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if _QUESTION_START_RE.match(stripped):
            seen_q = True
            continue
        if seen_q and (_ANSWER_KEY_HEADING_RE.match(stripped) or _ANSWER_TABLE_HEADER_RE.search(stripped)):
            split_idx = i
            break

    mcq_lines = lines[:split_idx]
    key_lines = lines[split_idx:]

    # Group MCQ lines by Q#
    questions: List[RawQuestion] = []
    cur_q: Optional[int] = None
    cur_buf: List[str] = []

    def flush_q(q_num: int, buf: List[str]) -> RawQuestion:
        stem_lines: List[str] = []
        opt_lines: List[str] = []
        in_opts = False
        for line in buf:
            if not in_opts and re.search(r"(?:^|\s)\(?A\)", line):
                # Check if stem precedes A) on same line
                m_a = re.search(r"(?:^|\s)(\(?A\))", line)
                if m_a and m_a.start() > 0:
                    stem_lines.append(line[: m_a.start()])
                    opt_lines.append(line[m_a.start() :])
                else:
                    opt_lines.append(line)
                in_opts = True
            elif in_opts:
                opt_lines.append(line)
            else:
                stem_lines.append(line)

        stem = clean_question_text(" ".join(stem_lines))
        # Handle two-column text lines like "A) foo    C) bar"
        opts = parse_options_from_plain_text("\n".join(opt_lines))
        return RawQuestion(q_num=q_num, stem=stem, options=opts)

    for line in mcq_lines:
        stripped = line.strip()
        if not stripped or _PAGE_FOOTER_RE.match(stripped):
            continue
        m = _QUESTION_START_RE.match(stripped)
        if m:
            if cur_q is not None:
                questions.append(flush_q(cur_q, cur_buf))
            cur_q = int(m.group(1))
            cur_buf = [stripped]
            continue
        if _COVERAGE_BANNER_RE.match(stripped) or (
            (_SECTION_DIVIDER_BANNER_RE.match(stripped) or _PRE_QUESTION_META_LINE_RE.match(stripped))
            and (cur_q is None or any(re.search(r"(?:^|\s)\(?[A-D]\)", b) for b in cur_buf))
        ):
            if cur_q is not None:
                questions.append(flush_q(cur_q, cur_buf))
                cur_q = None
                cur_buf = []
            continue
        if cur_q is not None:
            cur_buf.append(stripped)

    if cur_q is not None:
        questions.append(flush_q(cur_q, cur_buf))

    answers = parse_answer_key_lines(key_lines)
    return questions, answers


# ============================================================================
# Answer Key Table & Fallback Line Parser
# ============================================================================

_Q_CELL_RE = re.compile(r"^\s*Q?\.?\s*(\d+)\s*\.?\s*$", re.IGNORECASE)
_KEY_CELL_RE = re.compile(r"^\s*\(?([A-D])\)?\.?\s*$", re.IGNORECASE)


def _is_q_header(cell: str) -> bool:
    return bool(re.search(r"^(?:q\.?\s*#?|q\.?\s*no\.?|no\.?|sr\.?\s*no\.?|#)$", cell.strip(), re.IGNORECASE))


def _is_key_header(cell: str) -> bool:
    compact = re.sub(r"\s+", "", cell.strip())
    return bool(re.search(r"\b(?:key|correct|ans(?:wer)?|opt(?:ion)?)\b", compact, re.IGNORECASE))


def _is_reason_header(cell: str) -> bool:
    return bool(
        re.search(
            r"\b(?:reason|method|shortest|one[\-\s]?line|explanation|solution|rationale"
            r"|justification|reference|concept|proof|hint|working|remark|note|summary)\b",
            cell.strip(),
            re.IGNORECASE,
        )
    )


def detect_table_column_groups(
    rows: List[List[str]],
    prev_groups: Optional[List[Tuple[int, int, int, Optional[int], int]]] = None,
) -> Tuple[List[Tuple[int, int, int, Optional[int], int]], int]:
    """
    Detect (q_col, key_col, key_end_col, reason_col, reason_end_col) groups in a table.
    Supports side-by-side repeated groups AND merged/pill sub-columns (empty header cells
    immediately after 'Key' or 'Reason' caused by colored badge boxes in PDF tables).
    Returns (groups, start_row_index).
    """
    if not rows:
        return [], 0

    def next_nonempty_col(header: List[str], start_col: int, limit: int) -> int:
        c = start_col + 1
        while c < limit and not header[c].strip():
            c += 1
        return c

    # 1. Inspect first 2 rows for explicit header labels
    for r_idx in range(min(2, len(rows))):
        header = rows[r_idx]
        groups: List[Tuple[int, int, int, Optional[int], int]] = []
        q_cols = [i for i, c in enumerate(header) if _is_q_header(c)]
        key_cols = [i for i, c in enumerate(header) if _is_key_header(c)]
        reason_cols = [i for i, c in enumerate(header) if _is_reason_header(c)]

        if q_cols and key_cols:
            for idx, q_col in enumerate(q_cols):
                next_q_col = q_cols[idx + 1] if idx + 1 < len(q_cols) else len(header)
                k_candidates = [k for k in key_cols if q_col < k < next_q_col]
                if not k_candidates:
                    continue
                k_col = k_candidates[0]
                k_end = next_nonempty_col(header, k_col, next_q_col)
                r_candidates = [r for r in reason_cols if k_col < r < next_q_col]
                r_col = r_candidates[0] if r_candidates else None
                if r_col is None and k_end < next_q_col:
                    r_col = k_end
                r_end = next_nonempty_col(header, r_col, next_q_col) if r_col is not None else next_q_col
                groups.append((q_col, k_col, k_end, r_col, r_end))
            if groups:
                return groups, r_idx + 1

    # 2. If table continues from previous page with same width, reuse prev_groups
    ncols = max(len(r) for r in rows)
    if prev_groups and all(
        (r is None or r < ncols) and q < ncols and k < ncols
        for q, k, _ke, r, _re in prev_groups
    ):
        for row in rows[:5]:
            q_col, k_col, k_end, _, _ = prev_groups[0]
            if q_col < len(row) and _Q_CELL_RE.match(row[q_col]):
                if any(
                    c < len(row) and _KEY_CELL_RE.match(row[c])
                    for c in range(k_col, min(k_end, len(row)))
                ):
                    return prev_groups, 0

    # 3. Content-based heuristic detection
    q_scores = [0] * ncols
    key_scores = [0] * ncols
    text_lens = [0] * ncols

    for row in rows[:25]:
        for c_idx, cell in enumerate(row):
            if _Q_CELL_RE.match(cell):
                q_scores[c_idx] += 1
            elif _KEY_CELL_RE.match(cell):
                key_scores[c_idx] += 1
            text_lens[c_idx] += len(cell)

    groups = []
    c = 0
    while c < ncols - 1:
        if q_scores[c] >= 2:
            k_col = None
            for offset in (1, 2):
                if c + offset < ncols and key_scores[c + offset] >= 2:
                    k_col = c + offset
                    break
            if k_col is not None:
                k_end = k_col + 1
                while k_end < ncols and key_scores[k_end] >= 1 and q_scores[k_end] == 0:
                    k_end += 1
                r_col = None
                if k_end < ncols and q_scores[k_end] < 2 and text_lens[k_end] > 0:
                    r_col = k_end
                r_end = (r_col + 1) if r_col is not None else k_end
                groups.append((c, k_col, k_end, r_col, r_end))
                c = r_end
                continue
        c += 1

    return groups, 0


def parse_answer_key_tables(
    tables_per_page: List[List[List[List[str]]]],
    start_page: int,
    end_page: Optional[int] = None,
) -> Dict[int, AnswerEntry]:
    answers: Dict[int, AnswerEntry] = {}
    prev_groups: Optional[List[Tuple[int, int, int, Optional[int], int]]] = None
    last_q_by_group: Dict[int, int] = {}

    stop_page = min(end_page, len(tables_per_page)) if end_page is not None else len(tables_per_page)
    for p_idx in range(start_page, stop_page):
        for table in tables_per_page[p_idx]:
            groups, start_row = detect_table_column_groups(table, prev_groups)
            if not groups:
                continue
            prev_groups = groups

            for row in table[start_row:]:
                for g_idx, (q_col, k_col, k_end, r_col, r_end) in enumerate(groups):
                    q_val = row[q_col].strip() if q_col < len(row) else ""

                    # Scan the full Key column span (handles pill/merged sub-columns)
                    k_val = ""
                    for kc in range(k_col, min(k_end, len(row))):
                        cand = row[kc].strip()
                        if cand and _KEY_CELL_RE.match(cand):
                            k_val = cand
                            break
                    if not k_val and k_col < len(row):
                        k_val = row[k_col].strip()

                    r_val = ""
                    if r_col is not None:
                        r_parts = [
                            row[rc].strip()
                            for rc in range(r_col, min(r_end, len(row)))
                            if row[rc].strip()
                        ]
                        r_val = normalize_whitespace(" ".join(r_parts))

                    # Skip repeated header rows inside merged multi-page tables
                    if _is_q_header(q_val) or _is_key_header(k_val):
                        continue

                    # Rejoin Q# digits split across lines inside narrow cells (e.g., "Q10 9" -> "Q109")
                    q_compact = re.sub(r"\s+", "", q_val)
                    m_q = _Q_CELL_RE.match(q_compact)
                    m_k = _KEY_CELL_RE.match(k_val)

                    if m_q and m_k:
                        q_num = int(m_q.group(1))
                        key_letter = m_k.group(1).upper()
                        answers[q_num] = AnswerEntry(
                            q_num=q_num,
                            key_letter=key_letter,
                            reason=clean_reason_text(r_val),
                        )
                        last_q_by_group[g_idx] = q_num
                    elif not q_val and not k_val and r_val and g_idx in last_q_by_group:
                        # Continuation row for wrapped reason text
                        prev_q = last_q_by_group[g_idx]
                        if prev_q in answers:
                            combined = f"{answers[prev_q].reason} {clean_reason_text(r_val)}".strip()
                            answers[prev_q].reason = normalize_whitespace(combined)

    return answers


# Matches lines like:
#   Q1 | B | 7 x 10,000 = 70,000
#   Q1. B  7 x 10,000 = 70,000
#   1. (B) 7 x 10,000 = 70,000
#   Q1   B   Reason
_KEY_LINE_PIPE_RE = re.compile(
    r"^\s*\|?\s*Q?\.?\s*(\d+)\s*\.?\s*\|\s*\(?([A-D])\)?\s*(?:\|\s*(.*?)\s*)?\|?\s*$",
    re.IGNORECASE,
)
_KEY_LINE_SPACE_RE = re.compile(
    r"^\s*Q\.?\s*(\d+)\s*[\.\):\-]?\s+\(?([A-D])\)?(?:[\.\):\-])?(?:\s+(.*))?$",
    re.IGNORECASE,
)
_KEY_LINE_NUM_RE = re.compile(
    r"^\s*(\d+)\s*[\.\):]\s+\(?([A-D])\)?(?:[\.\):\-])?(?:\s+(.*))?$",
    re.IGNORECASE,
)
_KEY_LINE_TABULAR_RE = re.compile(
    r"^\s*(\d+)\s{2,}\(?([A-D])\)?(?:\s{2,}(.*))?$",
    re.IGNORECASE,
)


def parse_answer_key_word_columns(
    lines_per_page: List[List[LineBox]],
    start_boundary: Tuple[int, float],
    end_boundary: Optional[Tuple[int, float]],
    repeated_sigs: Optional[Set[str]] = None,
) -> Dict[int, AnswerEntry]:
    """
    Coordinate-aware Answer Key parser using the header row's word X-positions.
    Cleanly handles BOTH bordered and zebra-striped/borderless tables where pdfplumber
    only detects shaded rows, keeping Source Tag / C/B/R / Pattern columns completely
    isolated from the 'Shortest Method / One-Line Reason' column.
    """
    start_p, start_y = start_boundary
    last_p = end_boundary[0] + 1 if end_boundary else len(lines_per_page)

    answers: Dict[int, AnswerEntry] = {}
    # Active column X-boundaries: (q_x0, key_x0, key_x1, reason_x0)
    col_bounds: Optional[Tuple[float, float, float, float]] = None

    # Buffered active row so narrow-column wrapped Q# digits (e.g. "Q10" on line 1 + "9" on line 2 -> Q109)
    # are concatenated BEFORE committing and never overwrite an earlier Q10..Q17 entry.
    buf_q: Optional[str] = None
    buf_key: Optional[str] = None
    buf_reasons: List[str] = []
    buf_q_page: int = -1
    buf_q_top: float = -1e9

    def flush_buffered_row() -> None:
        nonlocal buf_q, buf_key, buf_reasons, buf_q_page, buf_q_top
        if buf_q is not None and buf_key is not None:
            m_q = _Q_CELL_RE.match(re.sub(r"\s+", "", buf_q))
            m_k = _KEY_CELL_RE.match(buf_key)
            if m_q and m_k:
                q_num = int(m_q.group(1))
                key_letter = m_k.group(1).upper()
                reason_text = clean_reason_text(join_wrapped_lines(buf_reasons))
                answers[q_num] = AnswerEntry(q_num=q_num, key_letter=key_letter, reason=reason_text)
        buf_q = None
        buf_key = None
        buf_reasons = []
        buf_q_page = -1
        buf_q_top = -1e9

    def extract_header_bounds(
        ln: LineBox,
        prev_ln: Optional[LineBox] = None,
    ) -> Optional[Tuple[float, float, float, float]]:
        q_w = None
        key_w = None
        after_key_w = None
        reason_w = None

        for idx, w in enumerate(ln.words):
            low = w.text.lower().strip(":")
            if q_w is None and re.match(r"^(?:q\.?#?|q\.?no\.?|no\.?|#)$", low):
                q_w = w
            elif q_w is not None and key_w is None and re.match(r"^(?:key|correct|ans(?:wer)?|ke)$", low):
                key_w = w
                if idx + 1 < len(ln.words):
                    after_key_w = ln.words[idx + 1]
            elif q_w is not None and reason_w is None and re.match(
                r"^(?:shortest|reason|method|explanation|solution|one[\-\s]?line|rationale|justification|reference|concept|proof|notes?|remarks?)$",
                low,
            ):
                reason_w = w
                break

        if q_w is None or reason_w is None:
            return None

        # Handle wrapped narrow "Key" column header (e.g. "Ke" on prev line, "y" on next line)
        if key_w is None:
            # Find first word on the header line strictly to the right of Q#
            next_after_q = next((w for w in ln.words if w.x0 > q_w.x1 + 2.0), None)
            if prev_ln is not None and abs(ln.top - prev_ln.bottom) <= 16.0:
                key_w = next(
                    (
                        w
                        for w in prev_ln.words
                        if w.x0 > q_w.x0
                        and (next_after_q is None or w.x0 < next_after_q.x0)
                        and re.match(r"^(?:key|ke|ans|correct)$", w.text.lower().strip(":"))
                    ),
                    None,
                )
            if key_w is not None:
                key_x0 = key_w.x0
                key_x1 = next_after_q.x0 if next_after_q is not None else reason_w.x0
            elif next_after_q is not None and next_after_q.x0 - q_w.x1 > 16.0:
                key_x0 = q_w.x1 + 6.0
                key_x1 = next_after_q.x0
            else:
                return None
            return (q_w.x0, key_x0, key_x1, reason_w.x0)

        key_x1 = after_key_w.x0 if after_key_w is not None else reason_w.x0
        return (q_w.x0, key_w.x0, key_x1, reason_w.x0)

    _WRAPPED_HDR_FRAG_RE = re.compile(
        r"^(?:[yn]|ke|patter|key|pattern)(?:\s+(?:[yn]|ke|patter|key|pattern))*$",
        re.IGNORECASE,
    )

    for p_idx in range(start_p, min(last_p, len(lines_per_page))):
        prev_ln: Optional[LineBox] = None
        last_header_bottom: Optional[float] = None
        for ln in lines_per_page[p_idx]:
            if p_idx == start_p and ln.top < start_y - 2.0:
                prev_ln = ln
                continue
            if end_boundary and p_idx == end_boundary[0] and ln.top >= end_boundary[1] - 2.0:
                break
            txt = ln.text.strip()
            # Never drop a wrapped trailing Q# digit (e.g., "0" under "Q18" -> Q180)
            # when it falls in the bottom 11% margin and looks like a bare page number.
            is_wrapped_q_digit = (
                buf_q is not None
                and col_bounds is not None
                and buf_q_page == p_idx
                and 0.0 <= (ln.top - buf_q_top) <= 24.0
                and bool(re.match(r"^\d{1,2}$", txt))
                and all(w.x0 < col_bounds[1] - 4.0 for w in ln.words)
            )
            if not is_wrapped_q_digit and is_running_footer_or_header(ln, repeated_sigs):
                continue

            if _ANSWER_KEY_HEADING_RE.match(txt):
                prev_ln = ln
                continue

            # Match standard Answer Key table headers OR headers where "Key" wrapped onto adjacent lines
            is_table_header = bool(
                _ANSWER_TABLE_HEADER_RE.search(txt)
                or (
                    re.match(r"^Q\.?\s*#(?=\s|$)", txt, re.IGNORECASE)
                    and re.search(
                        r"\b(?:shortest|one[\-\s]?line|reason|explanation|method|solution)\b",
                        txt,
                        re.IGNORECASE,
                    )
                )
            )
            if is_table_header:
                new_bounds = extract_header_bounds(ln, prev_ln=prev_ln)
                if new_bounds is not None:
                    col_bounds = new_bounds
                    last_header_bottom = ln.bottom
                    # Preserve buffered row across repeated page-break headers so split rows attach cleanly.
                prev_ln = ln
                continue

            # Skip wrapped narrow-column header fragments like "Ke Patter" / "y n"
            if _WRAPPED_HDR_FRAG_RE.match(txt) and (
                last_header_bottom is None or abs(ln.top - last_header_bottom) <= 18.0
            ):
                prev_ln = ln
                continue

            prev_ln = ln

            if col_bounds is None:
                continue

            q_x0, key_x0, key_x1, reason_x0 = col_bounds
            q_tokens = [w.text for w in ln.words if w.x0 < key_x0 - 4.0]
            key_tokens = [w.text for w in ln.words if (key_x0 - 4.0) <= w.x0 < (key_x1 - 4.0)]
            reason_tokens = [w.text for w in ln.words if w.x0 >= reason_x0 - 6.0]

            q_str = " ".join(q_tokens).strip()
            key_str = " ".join(key_tokens).strip()
            reason_str = " ".join(reason_tokens).strip()

            m_q = _Q_CELL_RE.match(re.sub(r"\s+", "", q_str))
            m_k = _KEY_CELL_RE.match(key_str)

            if m_q and m_k:
                flush_buffered_row()
                buf_q = q_str
                buf_key = key_str
                buf_reasons = [reason_str] if reason_str else []
                buf_q_page = p_idx
                buf_q_top = ln.top
            elif buf_q is not None:
                # Wrapped trailing digit(s) of a 3- or 4-digit Q# (e.g., "Q10" + "9" -> "Q109")
                if q_str and re.match(r"^\d+$", q_str) and not key_str:
                    buf_q = buf_q + q_str
                if reason_str and not key_str:
                    buf_reasons.append(reason_str)

    flush_buffered_row()
    return answers


def parse_answer_key_lines(raw_lines: Sequence[str]) -> Dict[int, AnswerEntry]:
    answers: Dict[int, AnswerEntry] = {}
    last_q: Optional[int] = None

    for raw in raw_lines:
        line = normalize_whitespace(raw)
        if not line or _PAGE_FOOTER_RE.match(line):
            continue
        if _ANSWER_KEY_HEADING_RE.match(line) or _ANSWER_TABLE_HEADER_RE.search(line):
            continue
        # Skip markdown/ASCII table dividers like ---|---|---
        if re.match(r"^[\-\=\|\+\s]+$", line):
            continue

        # Handle two entries on the same line (e.g., compact 2-column text key)
        sub_chunks = re.split(r"(?<=\S)\s{2,}(?=Q\d+[\.\):\s])", raw)
        if len(sub_chunks) > 1:
            for chunk in sub_chunks:
                sub_ans = parse_answer_key_lines([chunk])
                answers.update(sub_ans)
            last_q = None
            continue

        matched = None
        for pattern in (_KEY_LINE_PIPE_RE, _KEY_LINE_SPACE_RE, _KEY_LINE_NUM_RE, _KEY_LINE_TABULAR_RE):
            m = pattern.match(raw.strip())
            if m:
                matched = m
                break

        if matched:
            q_num = int(matched.group(1))
            key_letter = matched.group(2).upper()
            reason = clean_reason_text(matched.group(3) or "")
            answers[q_num] = AnswerEntry(q_num=q_num, key_letter=key_letter, reason=reason)
            last_q = q_num
        elif last_q is not None and last_q in answers:
            # Multi-line wrapped reason continuation
            answers[last_q].reason = normalize_whitespace(f"{answers[last_q].reason} {clean_reason_text(line)}")

    return answers


# ============================================================================
# Assembly, Verification & Optional Manifest Update
# ============================================================================

def infer_class_id(output_path: Path) -> str:
    """Infer class ID like 'class4' from path like 'data/class4/maths/ch1.json'."""
    for part in output_path.parts:
        m = re.match(r"class[\-_]?(\d+)$", part, re.IGNORECASE)
        if m:
            return f"class{m.group(1)}"
    m_any = re.search(r"class[\-_]?(\d+)", str(output_path), re.IGNORECASE)
    return f"class{m_any.group(1)}" if m_any else "class4"


def infer_subject_id(output_path: Path) -> str:
    """Infer subject ID like 'maths' or 'pak_studies' from path like 'data/class4/maths/ch1.json'."""
    for part in output_path.parts:
        key = re.sub(r"[^a-z0-9_]+", "_", part.lower()).strip("_")
        if key in SUBJECT_DISPLAY_NAMES:
            return key
    return "maths"


def infer_prefix(output_path: Path) -> str:
    """Infer prefix like 'c4_maths_ch1' from path like 'data/class4/maths/ch1.json'."""
    parts = [p.lower() for p in output_path.parts]
    cls_part = None
    subj_part = None
    for part in parts:
        m = re.match(r"class[\-_]?(\d+)$", part)
        if m:
            cls_part = f"c{m.group(1)}"
            continue
        norm = re.sub(r"[^a-z0-9_]+", "_", part).strip("_")
        if norm in SUBJECT_DISPLAY_NAMES:
            subj_part = norm
    stem = re.sub(r"[^a-z0-9_]+", "_", output_path.stem.lower()).strip("_")
    tokens = [t for t in (cls_part, subj_part, stem) if t]
    return "_".join(tokens) if tokens else "mcq"


def build_json_records(
    raw_questions: List[RawQuestion],
    answers: Dict[int, AnswerEntry],
    prefix: str,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Merge extracted questions + Answer Key into final schema records and run full verification.
    """
    seen_q_nums: Dict[int, int] = {}
    duplicates: List[int] = []
    unique_questions: List[RawQuestion] = []

    for rq in raw_questions:
        seen_q_nums[rq.q_num] = seen_q_nums.get(rq.q_num, 0) + 1
        if seen_q_nums[rq.q_num] > 1:
            duplicates.append(rq.q_num)
            continue
        unique_questions.append(rq)

    unique_questions.sort(key=lambda q: q.q_num)

    records: List[Dict[str, Any]] = []
    empty_stem_qs: List[int] = []
    bad_options_qs: List[Tuple[int, List[str]]] = []
    missing_key_qs: List[int] = []
    missing_reason_qs: List[int] = []
    residual_tag_qs: List[Tuple[int, str]] = []

    for rq in unique_questions:
        if not rq.stem:
            empty_stem_qs.append(rq.q_num)

        missing_letters = [k for k in LETTERS if not rq.options.get(k)]
        if missing_letters:
            bad_options_qs.append((rq.q_num, missing_letters))

        options_list = [rq.options.get(k, "") for k in LETTERS]

        ans = answers.get(rq.q_num)
        if ans and ans.key_letter in LETTER_TO_INDEX:
            answer_index: Optional[int] = LETTER_TO_INDEX[ans.key_letter]
            reason = ans.reason
        else:
            answer_index = None
            reason = ans.reason if ans else ""
            missing_key_qs.append(rq.q_num)

        if not reason:
            missing_reason_qs.append(rq.q_num)

        m_res = _RESIDUAL_TAG_RE.search(rq.stem)
        if m_res:
            residual_tag_qs.append((rq.q_num, m_res.group(0)))

        records.append(
            {
                "id": f"{prefix}_q{rq.q_num}",
                "qNum": rq.q_num,
                "question": rq.stem,
                "options": options_list,
                "answerIndex": answer_index if answer_index is not None else -1,
                "reason": reason,
            }
        )

    extracted_nums = {rq.q_num for rq in unique_questions}
    max_q = max(extracted_nums | set(answers.keys()), default=0)
    missing_in_sequence = [n for n in range(1, max_q + 1) if n not in extracted_nums]
    orphan_keys = sorted(set(answers.keys()) - extracted_nums)

    report = {
        "total_extracted": len(records),
        "total_answer_keys": len(answers),
        "max_q_num": max_q,
        "missing_in_sequence": missing_in_sequence,
        "duplicates": sorted(set(duplicates)),
        "empty_stem_qs": empty_stem_qs,
        "bad_options_qs": bad_options_qs,
        "missing_key_qs": missing_key_qs,
        "missing_reason_qs": missing_reason_qs,
        "orphan_keys": orphan_keys,
        "residual_tag_qs": residual_tag_qs,
    }
    return records, report


def print_verification_report(report: Dict[str, Any]) -> bool:
    """Print detailed verification check. Returns True if 100% clean (no critical errors)."""
    total = report["total_extracted"]
    max_q = report["max_q_num"]
    ok = True

    print("\n" + "=" * 64)
    print("  ETEA PDF-TO-JSON VERIFICATION REPORT")
    print("=" * 64)
    print(f"  Total Questions Extracted : {total}")
    print(f"  Total Answer Keys Parsed  : {report['total_answer_keys']}")
    print(f"  Expected Sequence Range   : Q1 .. Q{max_q}")
    print("-" * 64)

    def status_line(label: str, passed: bool, detail: str = "") -> None:
        nonlocal ok
        badge = "PASS" if passed else "FAIL"
        if not passed:
            ok = False
        suffix = f" — {detail}" if detail else ""
        print(f"  [{badge}] {label}{suffix}")

    status_line("Non-empty question bank", total > 0, "" if total > 0 else "No questions extracted")

    missing_seq = report["missing_in_sequence"]
    status_line(
        "Contiguous Q# sequence (no skipped Q#)",
        len(missing_seq) == 0,
        f"Missing Q#: {missing_seq}" if missing_seq else f"All Q1..Q{max_q} present",
    )

    dups = report["duplicates"]
    status_line(
        "No duplicate Q# entries",
        len(dups) == 0,
        f"Duplicates: {dups}" if dups else "Unique Q#s",
    )

    empty_stems = report["empty_stem_qs"]
    status_line(
        "100% have non-empty question text",
        len(empty_stems) == 0,
        f"Empty stem at Q#: {empty_stems}" if empty_stems else f"{total}/{total}",
    )

    bad_opts = report["bad_options_qs"]
    valid_opts_count = total - len(bad_opts)
    status_line(
        "100% have 4 non-empty options [A, B, C, D]",
        len(bad_opts) == 0,
        f"{valid_opts_count}/{total} valid; Malformed: "
        + ", ".join(f"Q{q}(missing {','.join(m)})" for q, m in bad_opts[:15])
        + (" ..." if len(bad_opts) > 15 else "")
        if bad_opts
        else f"{total}/{total}",
    )

    missing_keys = report["missing_key_qs"]
    valid_key_count = total - len(missing_keys)
    status_line(
        "100% have a valid Answer Key (A/B/C/D)",
        len(missing_keys) == 0,
        f"{valid_key_count}/{total} matched; Missing key for Q#: {missing_keys[:20]}"
        + (" ..." if len(missing_keys) > 20 else "")
        if missing_keys
        else f"{total}/{total}",
    )

    # Warnings (informational / non-fatal unless you want strict reasons)
    missing_reasons = report["missing_reason_qs"]
    if missing_reasons:
        print(
            f"  [WARN] Missing Shortest Method / Reason for {len(missing_reasons)} Q#: "
            f"{missing_reasons[:20]}{' ...' if len(missing_reasons) > 20 else ''}"
        )
    else:
        print(f"  [PASS] 100% have Shortest Method / Reason — {total}/{total}")

    orphans = report["orphan_keys"]
    if orphans:
        print(f"  [WARN] Orphan Answer Keys with no matching question: {orphans[:20]}")

    residuals = report["residual_tag_qs"]
    if residuals:
        print(
            "  [WARN] Possible residual metadata tags found: "
            + ", ".join(f"Q{q}({t})" for q, t in residuals[:10])
        )

    print("=" * 64)
    if ok:
        print("  RESULT: ALL CRITICAL CHECKS PASSED (100% VERIFIED)")
    else:
        print("  RESULT: ISSUES FLAGGED — Inspect flagged Q# above before publishing.")
    print("=" * 64 + "\n")
    return ok


def update_manifest_file(
    manifest_path: Path,
    class_id: str,
    class_name: str,
    subject_id: str,
    subject_name: str,
    chapter_id: str,
    chapter_title: str,
    chapter_rel_file: str,
    count: int,
) -> None:
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"classes": []}

    classes = manifest.setdefault("classes", [])
    cls_obj = next((c for c in classes if c.get("id") == class_id), None)
    if cls_obj is None:
        cls_obj = {"id": class_id, "name": class_name, "subjects": []}
        classes.append(cls_obj)
    elif class_name:
        cls_obj["name"] = class_name

    # Ensure 3-level subjects list exists
    subjects = cls_obj.setdefault("subjects", [])
    subj_obj = next((s for s in subjects if s.get("id") == subject_id), None)
    if subj_obj is None:
        subj_obj = {"id": subject_id, "name": subject_name, "chapters": []}
        subjects.append(subj_obj)
    elif subject_name:
        subj_obj["name"] = subject_name

    chapters = subj_obj.setdefault("chapters", [])
    ch_entry = {
        "id": chapter_id,
        "title": chapter_title,
        "file": chapter_rel_file.replace("\\", "/"),
        "count": count,
    }
    existing_idx = next((i for i, ch in enumerate(chapters) if ch.get("id") == chapter_id), None)
    if existing_idx is not None:
        chapters[existing_idx] = ch_entry
    else:
        chapters.append(ch_entry)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated manifest: {manifest_path} ({class_id} -> {subject_id} -> {chapter_id}, count={count})")


# ============================================================================
# Main Pipeline & CLI
# ============================================================================

def convert_pdf(
    input_path: Path,
    engine: str = "auto",
    from_text: bool = False,
) -> Tuple[List[RawQuestion], Dict[int, AnswerEntry]]:
    if from_text:
        content = input_path.read_text(encoding="utf-8")
        return parse_plain_text_document(content)

    backend = detect_backend(engine)
    if backend == "fitz":
        words_per_page, tables_per_page = extract_pdf_pages_fitz(input_path)
    elif backend == "pypdfium2":
        words_per_page, tables_per_page = extract_pdf_pages_pypdfium2(input_path)
    else:
        words_per_page, tables_per_page = extract_pdf_pages_plumber(input_path)

    lines_per_page = [group_words_into_lines(ws) for ws in words_per_page]
    repeated_sigs = detect_running_headers_footers(lines_per_page)
    mcq_start = find_mcq_bank_start_boundary(lines_per_page, repeated_sigs)
    boundary = find_answer_key_boundary(lines_per_page, repeated_sigs, start_boundary=mcq_start)

    questions = extract_questions_from_lines(
        lines_per_page, boundary, repeated_sigs, start_boundary=mcq_start
    )

    # Extract Answer Key (tables first, then merge any borderless/line entries)
    answers: Dict[int, AnswerEntry] = {}
    if boundary is not None:
        start_page, start_y = boundary
        end_boundary = find_answer_key_end_boundary(lines_per_page, boundary, repeated_sigs)
        # If post-key section starts near the top of a page, exclude that page's tables
        table_end_page = None
        if end_boundary is not None:
            end_p, end_y = end_boundary
            table_end_page = end_p if end_y < 200.0 else end_p + 1

        answers = parse_answer_key_tables(tables_per_page, start_page, end_page=table_end_page)

        # Supplement with coordinate-column Answer Key extraction (cleanly captures
        # zebra-striped/borderless rows missed by table line detection without column leaks)
        coord_answers = parse_answer_key_word_columns(
            lines_per_page, boundary, end_boundary, repeated_sigs
        )
        for q_num, entry in coord_answers.items():
            if q_num not in answers:
                answers[q_num] = entry
            elif not answers[q_num].reason and entry.reason:
                answers[q_num].reason = entry.reason

        # Final plain-text line fallback only if table + coordinate column extraction missed any extracted Q#
        extracted_q_nums = {q.q_num for q in questions}
        needs_line_fallback = (not extracted_q_nums) or any(
            (q_num not in answers) or (not answers[q_num].reason) for q_num in extracted_q_nums
        )
        if needs_line_fallback:
            key_text_lines: List[str] = []
            last_line_page = end_boundary[0] + 1 if end_boundary else len(lines_per_page)
            for p_idx in range(start_page, min(last_line_page, len(lines_per_page))):
                for ln in lines_per_page[p_idx]:
                    if p_idx == start_page and ln.top < start_y - 2.0:
                        continue
                    if end_boundary and p_idx == end_boundary[0] and ln.top >= end_boundary[1] - 2.0:
                        break
                    if is_running_footer_or_header(ln, repeated_sigs):
                        continue
                    key_text_lines.append(ln.text)

            line_answers = parse_answer_key_lines(key_text_lines)
            structured_hit = bool(answers)
            for q_num, entry in line_answers.items():
                if structured_hit and extracted_q_nums and q_num not in extracted_q_nums:
                    continue
                if q_num not in answers:
                    answers[q_num] = entry
                elif not answers[q_num].reason and entry.reason:
                    answers[q_num].reason = entry.reason

    return questions, answers


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Convert ETEA MCQ Bank PDF (any subject) into clean verified JSON for the web app."
    )
    p.add_argument("input", type=Path, help="Input PDF path (or .txt path with --from-text)")
    p.add_argument("output", type=Path, help="Output JSON path (e.g., data/class4/maths/ch1.json)")
    p.add_argument(
        "--prefix",
        type=str,
        default=None,
        help="Question ID prefix (e.g., c4_maths_ch1). Auto-inferred from output path if omitted.",
    )
    p.add_argument(
        "--engine",
        choices=("auto", "fitz", "pypdfium2", "pdfplumber"),
        default="auto",
        help="PDF extraction library to use (default: auto).",
    )
    p.add_argument(
        "--from-text",
        action="store_true",
        help="Parse a UTF-8 text file instead of a PDF (useful for testing/debugging).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Run extraction and verification without writing the JSON file.",
    )
    p.add_argument(
        "--update-manifest",
        action="store_true",
        help="Also add or update this chapter in data/manifest.json (3-level Class -> Subject -> Chapter).",
    )
    p.add_argument("--manifest", type=Path, default=Path("data/manifest.json"), help="Path to manifest.json")
    p.add_argument("--class-id", type=str, default=None, help="Class ID for manifest (e.g., class4)")
    p.add_argument("--class-name", type=str, default=None, help='Class display name (e.g., "Class 4")')
    p.add_argument("--subject-id", type=str, default=None, help="Subject ID for manifest (e.g., maths, science)")
    p.add_argument("--subject-name", type=str, default=None, help='Subject display name (e.g., "Maths", "Science")')
    p.add_argument("--chapter-title", type=str, default=None, help='Chapter title (e.g., "Unit 1: Whole Numbers")')
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if not args.input.exists():
        print(f"Error: Input file not found: {args.input}", file=sys.stderr)
        return 1

    prefix = args.prefix or infer_prefix(args.output)

    try:
        raw_questions, answers = convert_pdf(
            args.input,
            engine=args.engine,
            from_text=args.from_text,
        )
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    records, report = build_json_records(raw_questions, answers, prefix=prefix)
    passed = print_verification_report(report)

    if not args.dry_run:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {len(records)} MCQs -> {args.output}")

        if args.update_manifest:
            class_id = args.class_id or infer_class_id(args.output)
            class_name = args.class_name or re.sub(r"class(\d+)", r"Class \1", class_id, flags=re.IGNORECASE)
            subject_id = args.subject_id or infer_subject_id(args.output)
            subject_name = args.subject_name or SUBJECT_DISPLAY_NAMES.get(
                subject_id, subject_id.replace("_", " ").title()
            )
            chapter_title = args.chapter_title or args.output.stem
            update_manifest_file(
                manifest_path=args.manifest,
                class_id=class_id,
                class_name=class_name,
                subject_id=subject_id,
                subject_name=subject_name,
                chapter_id=prefix,
                chapter_title=chapter_title,
                chapter_rel_file=str(args.output),
                count=len(records),
            )

    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
