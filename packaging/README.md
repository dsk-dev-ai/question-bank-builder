# Packaging

Packaging scripts and installer configuration. Verify installers on clean machines.

## Windows

The Windows installer is built with Inno Setup. The CI workflow
`.github/workflows/windows-installer.yml` installs Python, Inno Setup, and
Tesseract, builds the one-folder bundle, adds English and Marathi OCR data, and
runs install/launch/uninstall smoke tests.

Local build:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_windows.ps1
```

Then install Inno Setup 6 and run:

```powershell
$version = & ".venv\Scripts\python.exe" -c "import qbank; print(qbank.__version__)"
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" "/DMyAppVersion=$version" packaging\windows\question-bank-builder.iss
```

Output: `dist\QuestionBankBuilder-<version>-Setup.exe`. The installer supports
per-user or all-users installation, a desktop shortcut task, upgrade-in-place,
silent install/uninstall, setup logging, and includes the application icon and
EULA. It is currently unsigned; code-signing can be added through Inno Setup's
`SignTool` directive when a certificate is available.

The launcher uses absolute imports and `--collect-all qbank`, so the YAML
profiles and desktop modules are included in the one-folder build. The
`pdfium` extra is also collected, so Poppler is optional for text extraction
and page rendering. Tesseract is bundled by CI; Poppler binaries remain
optional. The app searches the application folder as described below.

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
