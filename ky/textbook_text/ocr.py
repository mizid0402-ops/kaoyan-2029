"""M48 OCR port; see contracts/textbook_text.md ("OCR 引擎").

Public to the package: the :class:`OcrEngine` protocol, the default :class:`RapidOcrEngine`,
the default page renderer, :func:`recognize_page` and :class:`OcrUnavailable`.

The OCR libraries are optional (``pip install rapidocr-onnxruntime pypdfium2``) and are imported
only when a page really needs OCR, so reading text-layer pages never requires them. Anything
that implements :class:`OcrEngine` can replace the default engine.
"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
from typing import Callable, Protocol

# Rendering scale for OCR: 2.0 (about 144 dpi) read an A4 textbook page with ~0.99 mean
# confidence in the 2026-11-09 trial; lower scales lose small print, higher ones only cost time.
RENDER_SCALE = 2.0

INSTALL_HINT = "pip install rapidocr-onnxruntime pypdfium2"

PageRenderer = Callable[[Path, int], object]


class OcrUnavailable(Exception):
    """An optional OCR library is not installed (the caller turns it into a contract error)."""


class OcrEngine(Protocol):
    """Recognise one rendered page image into ``(line text, confidence)`` pairs."""

    name: str

    def recognize(self, image: object) -> list[tuple[str, float]]: ...


class RapidOcrEngine:
    """Default engine: RapidOCR on onnxruntime (CPU), imported lazily."""

    def __init__(self) -> None:
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            raise OcrUnavailable("rapidocr-onnxruntime is not installed") from exc
        self._engine = RapidOCR()
        self.name = f"rapidocr-onnxruntime {metadata.version('rapidocr-onnxruntime')}"

    def recognize(self, image: object) -> list[tuple[str, float]]:
        import numpy

        # RapidOCR takes OpenCV-style (BGR ndarray) input; a PIL image is converted here so the
        # call does not depend on which input types a given RapidOCR release accepts.
        array = numpy.ascontiguousarray(numpy.asarray(image)[:, :, ::-1])
        result, _elapse = self._engine(array)
        if not result:
            return []
        return [(str(text), float(confidence)) for _box, text, confidence in result]


def pdfium_renderer() -> PageRenderer:
    """Default renderer (pypdfium2); checks the import now so a missing library fails early."""
    try:
        import pypdfium2
    except ImportError as exc:
        raise OcrUnavailable("pypdfium2 is not installed") from exc

    def render(path: Path, page_number: int) -> object:
        document = pypdfium2.PdfDocument(str(path))
        try:
            bitmap = document[page_number - 1].render(scale=RENDER_SCALE)
            return bitmap.to_pil().convert("RGB")
        finally:
            document.close()

    return render


def recognize_page(
    engine: OcrEngine, renderer: PageRenderer, path: Path, page_number: int,
) -> tuple[str, float | None]:
    """OCR one page: lines joined by newlines, nothing trimmed or corrected.

    ``confidence`` is the mean over recognised lines, ``None`` for a page without any line.
    """
    lines = engine.recognize(renderer(path, page_number))
    text = "\n".join(line for line, _ in lines)
    confidence = sum(score for _, score in lines) / len(lines) if lines else None
    return text, confidence
