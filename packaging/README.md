# Packaging

These are starting points, not finished installers. Verify on clean machines.

## Windows

1. Install Python 3.11/3.12 for the build machine.
2. Create a venv and install `.[desktop,dev]`.
3. Install Poppler for Windows and Tesseract with `mar` and `eng` data.
4. Build with PyInstaller:

```powershell
pyinstaller --noconfirm --windowed --name "QuestionBankBuilder" `
  --add-data "configs;configs" `
  --collect-all PySide6 `
  src/qbank/desktop/app.py
```

5. Bundle `tesseract.exe`, `tessdata`, and Poppler binaries next to the app, or
   switch the engine to `pypdfium2` plus a packaged OCR runtime.
6. Wrap the one-folder build with Inno Setup or NSIS and code-sign it.

## Linux

```bash
bash scripts/build_linux.sh
```

The current engine expects `pdftotext`, `pdfinfo`, `pdftoppm`, and `tesseract`
on `PATH`. For a self-contained package, bundle those tools and adjust
`qbank/pdf.py` to resolve them from the application directory.

## Before release

- Test on a clean Windows VM and a clean Debian VM.
- Confirm Marathi OCR data is present and licensed for redistribution.
- Review Poppler/Qt/Tesseract/PyMuPDF licensing implications.
- Add a version check and signed auto-update feed.
- Never collect PDFs or extracted content remotely.
