import os
from pathlib import Path

import pytest

from qbank import pdf


def test_missing_tools_poppler_auto_requires_text_tools(monkeypatch):
    monkeypatch.setattr(pdf, "_find_tool", lambda name: None)
    monkeypatch.setattr(pdf, "_pdfium_available", lambda: False)
    assert pdf.missing_tools("auto") == ["pdfinfo", "pdftotext"]
    assert pdf.missing_tools("never") == ["pdfinfo", "pdftotext"]
    assert pdf.missing_tools("always") == [
        "pdfinfo",
        "pdftotext",
        "pdftoppm",
        "tesseract",
    ]


def test_missing_tools_reports_only_absent_ones(monkeypatch):
    found = {"pdfinfo": "/usr/bin/pdfinfo", "pdftotext": "/usr/bin/pdftotext"}
    monkeypatch.setattr(pdf, "_find_tool", lambda name: found.get(name))
    monkeypatch.setattr(pdf, "_pdfium_available", lambda: False)
    assert pdf.missing_tools("auto") == []


def test_missing_tools_with_pdfium_needs_only_tesseract_for_always(monkeypatch):
    monkeypatch.setattr(pdf, "_find_tool", lambda name: None)
    monkeypatch.setattr(pdf, "_pdfium_available", lambda: True)
    assert pdf.missing_tools("auto") == []
    assert pdf.missing_tools("always") == ["tesseract"]


def test_missing_tools_reports_missing_pdfium(monkeypatch):
    def unavailable():
        raise pdf.PDFToolError("pypdfium2 missing")

    monkeypatch.setenv("QBANK_PDF_BACKEND", "pdfium")
    monkeypatch.setattr(pdf, "_pdfium_module", unavailable)
    assert pdf.missing_tools("auto") == ["pypdfium2"]


def test_backend_selection_prefers_poppler_then_pdfium(monkeypatch):
    monkeypatch.delenv("QBANK_PDF_BACKEND", raising=False)
    monkeypatch.setattr(pdf, "_pdfium_available", lambda: True)
    monkeypatch.setattr(pdf, "_find_tool", lambda name: f"/usr/bin/{name}")
    assert pdf._text_backend() == "poppler"
    assert pdf._render_backend() == "poppler"

    monkeypatch.setattr(pdf, "_find_tool", lambda name: None)
    assert pdf._text_backend() == "pdfium"
    assert pdf._render_backend() == "pdfium"


def test_forced_backend(monkeypatch):
    monkeypatch.setattr(pdf, "_find_tool", lambda name: None)
    monkeypatch.setattr(pdf, "_pdfium_available", lambda: True)
    monkeypatch.setenv("QBANK_PDF_BACKEND", "poppler")
    assert pdf._text_backend() == "poppler"
    monkeypatch.setenv("QBANK_PDF_BACKEND", "pdfium")
    assert pdf._text_backend() == "pdfium"
    assert pdf._render_backend() == "pdfium"


def test_find_tool_uses_application_folder(tmp_path, monkeypatch):
    name = "pdftotext.exe" if os.name == "nt" else "pdftotext"
    tool = tmp_path / name
    tool.write_text("")
    monkeypatch.setattr(pdf.shutil, "which", lambda _: None)
    monkeypatch.setattr(pdf, "_tool_dirs", lambda: [tmp_path])
    assert pdf._find_tool("pdftotext") == str(tool)


def test_tool_env_adds_bundled_libraries_and_tessdata(tmp_path, monkeypatch):
    (tmp_path / "tessdata").mkdir()
    monkeypatch.setattr(pdf, "_tool_dirs", lambda: [tmp_path])
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    env = pdf._tool_env()
    assert env["TESSDATA_PREFIX"] == str(tmp_path / "tessdata")
    assert str(tmp_path) in env["PATH"].split(os.pathsep)
    if os.name != "nt":
        library_key = "DYLD_LIBRARY_PATH" if pdf.sys.platform == "darwin" else "LD_LIBRARY_PATH"
        assert str(tmp_path) in env[library_key].split(os.pathsep)


def _write_test_pdf(path: Path) -> None:
    content = b"BT\n/F1 14 Tf\n72 720 Td\n(Hello PDFium test) Tj\nET\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(data))
        data.extend(f"{index} 0 obj\n".encode())
        data.extend(obj)
        data.extend(b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    data.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode()
    )
    path.write_bytes(data)


def test_pdfium_backend_reads_and_renders(tmp_path, monkeypatch):
    pytest.importorskip("pypdfium2")
    pytest.importorskip("PIL")
    source = tmp_path / "sample.pdf"
    _write_test_pdf(source)
    monkeypatch.setenv("QBANK_PDF_BACKEND", "pdfium")

    assert pdf.page_count(source) == 1
    pages = pdf.extract_text_pages(source)
    assert len(pages) == 1
    assert "Hello PDFium test" in pages[0]

    png = pdf.render_page_png(source, 1, 72, tmp_path)
    assert png.exists()
    assert png.stat().st_size > 0
