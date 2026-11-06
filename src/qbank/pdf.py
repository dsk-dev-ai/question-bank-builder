from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from .config import OCRConfig
from .models import PageText

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, int, str], None]


class PDFToolError(RuntimeError):
    pass


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise PDFToolError(
            f"Required tool '{name}' was not found on PATH. "
            "Install Poppler and Tesseract before running OCR."
        )
    return path


def page_count(pdf_path: Path) -> int:
    info = _require_tool("pdfinfo")
    result = subprocess.run(
        [info, str(pdf_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PDFToolError(result.stderr.strip() or f"pdfinfo failed for {pdf_path}")
    for line in result.stdout.splitlines():
        if line.lower().startswith("pages:"):
            return int(line.split(":", 1)[1].strip())
    raise PDFToolError(f"Could not read page count from {pdf_path}")


def extract_text_pages(pdf_path: Path) -> list[str]:
    pdftotext = _require_tool("pdftotext")
    result = subprocess.run(
        [pdftotext, "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PDFToolError(result.stderr.strip() or f"pdftotext failed for {pdf_path}")
    pages = result.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def render_page_png(pdf_path: Path, page_no: int, dpi: int, tmpdir: Path) -> Path:
    pdftoppm = _require_tool("pdftoppm")
    stem = tmpdir / f"page_{page_no:06d}"
    result = subprocess.run(
        [
            pdftoppm,
            "-f",
            str(page_no),
            "-l",
            str(page_no),
            "-r",
            str(dpi),
            "-gray",
            "-singlefile",
            "-png",
            str(pdf_path),
            str(stem),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PDFToolError(result.stderr.strip() or f"pdftoppm failed for page {page_no}")
    output = stem.with_suffix(".png")
    if not output.exists():
        raise PDFToolError(f"pdftoppm did not create an image for page {page_no}")
    return output


def ocr_page(pdf_path: Path, page_no: int, config: OCRConfig, tmpdir: Path) -> str:
    tesseract = _require_tool("tesseract")
    png = render_page_png(pdf_path, page_no, config.dpi, tmpdir)
    try:
        result = subprocess.run(
            [
                tesseract,
                str(png),
                "stdout",
                "-l",
                config.lang,
                "--psm",
                str(config.psm),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise PDFToolError(result.stderr.strip() or f"tesseract failed for page {page_no}")
        return result.stdout
    finally:
        png.unlink(missing_ok=True)


def extract_pages(
    pdf_path: Path,
    config: OCRConfig,
    *,
    selected_pages: list[int] | None = None,
    progress: ProgressCallback | None = None,
) -> list[PageText]:
    raw_pages = extract_text_pages(pdf_path)
    total_document_pages = len(raw_pages)
    selected = set(selected_pages or range(1, total_document_pages + 1))

    pages: dict[int, PageText] = {}
    ocr_targets: list[int] = []
    for index, text in enumerate(raw_pages, start=1):
        if index not in selected:
            continue
        needs_ocr = config.mode == "always" or (
            config.mode == "auto" and len(text.strip()) < config.min_chars
        )
        pages[index] = PageText(page_no=index, text=text, source="text", raw_text=text)
        if needs_ocr:
            ocr_targets.append(index)

    if ocr_targets and config.mode != "never":
        workers = max(1, min(config.workers, len(ocr_targets)))
        with tempfile.TemporaryDirectory(prefix="qbank_ocr_") as tmp:
            tmpdir = Path(tmp)
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {
                    executor.submit(ocr_page, pdf_path, page_no, config, tmpdir): page_no
                    for page_no in ocr_targets
                }
                for completed, future in enumerate(as_completed(futures), start=1):
                    page_no = futures[future]
                    try:
                        ocr_text = future.result()
                    except Exception as exc:
                        logger.warning("OCR failed for page %s: %s", page_no, exc)
                        pages[page_no].source = "text-fallback"
                    else:
                        current = pages[page_no]
                        if ocr_text.strip() and (
                            config.mode == "always" or len(ocr_text.strip()) >= len(current.text.strip())
                        ):
                            current.text = ocr_text
                            current.source = "ocr"
                    if progress:
                        progress(completed, len(ocr_targets), page_no, pages[page_no].source)

    result = [pages[page_no] for page_no in sorted(pages)]
    if progress:
        for index, page in enumerate(result, start=1):
            progress(index, len(result), page.page_no, page.source)
    return result
