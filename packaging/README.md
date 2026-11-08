# Packaging

These are starting points, not finished installers. Verify on clean machines.

## Windows

1. Install Python 3.11/3.12 for the build machine.
2. Create a venv and install `.[desktop,dev,pdfium]`.
3. Install Tesseract with `mar` and `eng` data. Poppler is optional.
4. Build with the packaging launcher:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1
```

The launcher uses absolute imports and `--collect-all qbank`, so the YAML
profiles and desktop modules are included in the one-folder build. The
`pdfium` extra is also collected, so Poppler is optional for text extraction
and page rendering.

5. Bundle `tesseract.exe` and its `tessdata` directory next to the app. Poppler
   binaries are optional because PDFium is included; add them if you prefer the
   Poppler text/layout backend. The app searches the application folder as
   described below.
6. Wrap the one-folder build with Inno Setup or NSIS and code-sign it.

## Linux

Build a one-folder bundle:

```bash
bash scripts/build_linux.sh
```

Build a Debian package (also runs the bundle build unless `--no-build` is used):

```bash
bash scripts/build_deb.sh
```

Output: `dist/question-bank-builder_<version>_<arch>.deb`. The package installs
under `/opt/question-bank-builder`, adds `/usr/bin/question-bank-builder`, a
desktop entry, and a scalable icon. It declares the Qt/X11 runtime libraries,
recommends Tesseract for OCR, and suggests Poppler for the preferred text
backend.

The engine looks for `pdftotext`, `pdfinfo`, `pdftoppm`, and `tesseract` on
`PATH`, then beside the application executable. You can place them in any of
these folders in the one-folder build:

- the application root
- `bin/`, `tools/`, or `tools/bin/`
- `poppler/bin/`, `poppler/Library/bin/`, or `Poppler/Library/bin/`
- `tesseract/`, `tesseract/bin/`, or `Tesseract-OCR/`

Put Tesseract language data in a `tessdata/` directory under any of those
locations. Bundled folders are added to `PATH` (and the platform library path)
for PDF subprocesses, and `TESSDATA_PREFIX` is set automatically when a bundled
`tessdata/` directory is found.

`scripts/build_linux.sh` builds a one-folder bundle with the same launcher.
It bundles PDFium but does not bundle Poppler or Tesseract yet.

## Before release

- Test on a clean Windows VM and a clean Debian VM.
- Confirm Marathi OCR data is present and licensed for redistribution.
- Review Poppler/Qt/Tesseract/PyMuPDF licensing implications.
- Add a version check and signed auto-update feed.
- Never collect PDFs or extracted content remotely.
