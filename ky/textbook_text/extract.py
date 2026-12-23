"""M48 text layer reading with pypdf; see contracts/textbook_text.md ("文字层判定").

Public to the package: :func:`inspect_page` (text plus the decided method) and the pure
:func:`decide_method` so the three-tier rule can be unit-tested without a PDF.

The three tiers, per page:
1. enough characters and few garbled ones -> use the text layer;
2. few characters and no image on the page -> still the text layer (blank page, chapter title
   page): it must not trigger OCR or need an installed engine;
3. otherwise -> OCR.
A page with an image is not necessarily without text: scanners often add a hidden text layer,
so an image alone never sends a page to OCR.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from pypdf import PdfReader

from .model import METHOD_OCR, METHOD_TEXT_LAYER

# Below this many non-blank characters a page counts as "almost empty". Real scanned textbook
# pages with a hidden layer carry hundreds of characters; title pages carry about ten.
TEXT_LAYER_MIN_CHARS = 30

# Replacement and private-use characters mean a font without a usable ToUnicode map. Past this
# share the text layer is noise and the page goes to OCR.
GARBLED_RATIO_MAX = 0.2

_SURROGATE_RE = re.compile("[\ud800-\udfff]")


@dataclass(frozen=True)
class PageInspection:
    text: str
    method: str


def _is_garbled(char: str) -> bool:
    return char == "�" or unicodedata.category(char) == "Co"


def garbled_ratio(text: str) -> float:
    stripped = text.strip()
    if not stripped:
        return 0.0
    return sum(1 for char in stripped if _is_garbled(char)) / len(stripped)


def decide_method(text: str, has_images: bool) -> str:
    """Return ``METHOD_TEXT_LAYER`` or ``METHOD_OCR`` for one page (the three tiers above)."""
    stripped = text.strip()
    if len(stripped) >= TEXT_LAYER_MIN_CHARS:
        if garbled_ratio(stripped) <= GARBLED_RATIO_MAX:
            return METHOD_TEXT_LAYER
        return METHOD_OCR
    return METHOD_OCR if has_images else METHOD_TEXT_LAYER


def inspect_page(reader: PdfReader, page_number: int) -> PageInspection:
    """Extract one page's text layer and decide how the page must be read (1-based page)."""
    page = reader.pages[page_number - 1]
    # Lone surrogates cannot be written as UTF-8; U+FFFD is the same "garbled" signal.
    text = _SURROGATE_RE.sub("�", page.extract_text() or "")
    # Images matter only for almost-empty pages, so a quirk in image listing can never fail a
    # page whose text layer is already good.
    short = len(text.strip()) < TEXT_LAYER_MIN_CHARS
    has_images = short and len(page.images) > 0
    return PageInspection(text=text, method=decide_method(text, has_images))
