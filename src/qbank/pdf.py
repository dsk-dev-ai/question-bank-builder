from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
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


def _tool_dirs() -> list[Path]:
    if getattr(sys, "frozen", False):
        roots = [Path(sys.executable).resolve().parent]
    else:
        roots = [Path(__file__).resolve().parents[2]]
    candidates: list[Path] = []
    for root in roots:
        candidates.extend(
            [
                root,
                root / "bin",
                root / "tools",
                root / "tools" / "bin",
                root / "poppler" / "bin",
                root / "poppler" / "Library" / "bin",
                root / "Poppler" / "Library" / "bin",
                root / "tesseract",
                root / "tesseract" / "bin",
                root / "Tesseract-OCR",
            ]
        )
    seen: set[Path] = set()
    result: list[Path] = []
    for directory in candidates:
        resolved = directory.resolve()
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return result


def _tool_names(name: str) -> list[str]:
    names = [name]
    if os.name == "nt" and not name.lower().endswith(".exe"):
        names.append(f"{name}.exe")
    return names


def _find_tool(name: str) -> str | None:
    path = shutil.which(name)
    if path:
        return path
    for directory in _tool_dirs():
        for candidate_name in _tool_names(name):
            candidate = directory / candidate_name
            if candidate.is_file():
                return str(candidate)
    return None


def _pdfium_available() -> bool:
    try:
        import pypdfium2  # noqa: F401
    except ImportError:
        return False
    return True


def _pdfium_module():
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise PDFToolError(
            "The PDFium backend needs the pypdfium2 package. "
            "Install it with: pip install 'qbank-desktop[pdfium]'"
        ) from exc
    return pdfium


def _backend_request() -> str:
    requested = os.environ.get("QBANK_PDF_BACKEND", "auto").strip().lower()
    if requested not in {"auto", "poppler", "pdfium"}:
        logger.warning(
            "Unknown QBANK_PDF_BACKEND=%r; using automatic backend selection.",
            requested,
        )
        return "auto"
    return requested


def _text_backend() -> str:
    requested = _backend_request()
    if requested == "pdfium":
        _pdfium_module()
        return "pdfium"
    if requested == "poppler":
        return "poppler"
    if _find_tool("pdfinfo") and _find_tool("pdftotext"):
        return "poppler"
    if _pdfium_available():
        return "pdfium"
    return "poppler"


def _render_backend() -> str:
    requested = _backend_request()
    if requested == "pdfium":
        _pdfium_module()
        return "pdfium"
    if requested == "poppler":
        return "poppler"
    if _find_tool("pdftoppm"):
        return "poppler"
    if _pdfium_available():
        return "pdfium"
    return "poppler"


def missing_tools(ocr_mode: str = "auto") -> list[str]:
    required: list[str] = []
    try:
        text_backend = _text_backend()
    except PDFToolError:
        return ["pypdfium2"]
    if text_backend == "poppler":
        required.extend(["pdfinfo", "pdftotext"])
    if ocr_mode == "always":
        try:
            render_backend = _render_backend()
        except PDFToolError:
            required.append("pypdfium2")
        else:
            if render_backend == "poppler":
                required.append("pdftoppm")
        required.append("tesseract")
    return [name for name in required if not _find_tool(name)]


def _tool_env() -> dict[str, str]:
    env = os.environ.copy()
    directories = [str(directory) for directory in _tool_dirs() if directory.exists()]
    if directories:
        env["PATH"] = os.pathsep.join(directories + [env.get("PATH", "")])
        library_key = "DYLD_LIBRARY_PATH" if sys.platform == "darwin" else "LD_LIBRARY_PATH"
        if os.name != "nt":
            env[library_key] = os.pathsep.join(directories + [env.get(library_key, "")])
    if "TESSDATA_PREFIX" not in env:
        for directory in _tool_dirs():
            candidate = directory / "tessdata"
            if candidate.is_dir():
                env["TESSDATA_PREFIX"] = str(candidate)
                return env
    return env


def _require_tool(name: str) -> str:
    path = _find_tool(name)
    if not path:
        raise PDFToolError(
            f"Required tool '{name}' was not found on PATH or next to the app. "
            "Install Poppler and Tesseract (with mar and eng data), or place "
            "their binaries in the application folder."
        )
    return path


def _pdfium_page_count(pdf_path: Path) -> int:
    pdfium = _pdfium_module()
    try:
        document = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:
        raise PDFToolError(f"PDFium could not open {pdf_path}: {exc}") from exc
    try:
        return len(document)
    finally:
        document.close()


def _pdfium_text_pages(pdf_path: Path) -> list[str]:
    pdfium = _pdfium_module()
    try:
        document = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:
        raise PDFToolError(f"PDFium could not open {pdf_path}: {exc}") from exc
    pages: list[str] = []
    try:
        for index in range(len(document)):
            page = document[index]
            try:
                text_page = page.get_textpage()
                try:
                    pages.append(text_page.get_text_range())
                finally:
                    text_page.close()
            finally:
                page.close()
    finally:
        document.close()
    return pages


def _pdfium_render_page_png(
    pdf_path: Path,
    page_no: int,
    dpi: int,
    tmpdir: Path,
) -> Path:
    pdfium = _pdfium_module()
    output = tmpdir / f"page_{page_no:06d}.png"
    try:
        document = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:
        raise PDFToolError(f"PDFium could not open {pdf_path}: {exc}") from exc
    try:
        page = document[page_no - 1]
        try:
            bitmap = page.render(scale=dpi / 72)
            try:
                try:
                    image = bitmap.to_pil().convert("L")
                except ImportError as exc:
                    raise PDFToolError(
                        "PDFium rendering needs Pillow. "
                        "Install it with: pip install 'qbank-desktop[pdfium]'"
                    ) from exc
                image.save(output, format="PNG")
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        document.close()
    if not output.exists():
        raise PDFToolError(f"PDFium did not create an image for page {page_no}")
    return output


def page_count(pdf_path: Path) -> int:
    if _text_backend() == "pdfium":
        return _pdfium_page_count(pdf_path)
    info = _require_tool("pdfinfo")
    result = subprocess.run(
        [info, str(pdf_path)],
        capture_output=True,
        text=True,
        check=False,
        env=_tool_env(),
    )
    if result.returncode != 0:
        raise PDFToolError(result.stderr.strip() or f"pdfinfo failed for {pdf_path}")
    for line in result.stdout.splitlines():
        if line.lower().startswith("pages:"):
            return int(line.split(":", 1)[1].strip())
    raise PDFToolError(f"Could not read page count from {pdf_path}")


def extract_text_pages(pdf_path: Path) -> list[str]:
    if _text_backend() == "pdfium":
        return _pdfium_text_pages(pdf_path)
    pdftotext = _require_tool("pdftotext")
    result = subprocess.run(
        [pdftotext, "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        check=False,
        env=_tool_env(),
    )
    if result.returncode != 0:
        raise PDFToolError(result.stderr.strip() or f"pdftotext failed for {pdf_path}")
    pages = result.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return pages


def render_page_png(pdf_path: Path, page_no: int, dpi: int, tmpdir: Path) -> Path:
    if _render_backend() == "pdfium":
        return _pdfium_render_page_png(pdf_path, page_no, dpi, tmpdir)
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
        env=_tool_env(),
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
            env=_tool_env(),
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
        progress_step = max(1, len(ocr_targets) // 100)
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
                    if progress and (
                        completed == 1
                        or completed == len(ocr_targets)
                        or completed % progress_step == 0
                    ):
                        progress(completed, len(ocr_targets), page_no, pages[page_no].source)

    result = [pages[page_no] for page_no in sorted(pages)]
    if progress and result:
        progress_step = max(1, len(result) // 100)
        for index, page in enumerate(result, start=1):
            if index == 1 or index == len(result) or index % progress_step == 0:
                progress(index, len(result), page.page_no, page.source)
    return result
