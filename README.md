# Question Bank Builder

Offline desktop tool for turning large PDF question banks into clean, topic-wise,
reviewable question data. The download website only distributes installers; PDFs
never leave the user's computer.

Status: **early alpha**. The extraction engine and CLI work. The desktop shell is
present but has not yet been packaged for Windows or Linux.

## What works now

- PDF text extraction with Poppler.
- Automatic OCR fallback with Tesseract (`mar+eng`).
- Question and option parsing for common exam-PDF layouts.
- Marathi/English OCR cleanup and false-positive filters.
- Configurable topic classification. The first profile is `maths`.
- SQLite project database with per-page provenance.
- Topic-wise TXT, JSONL, CSV, and HTML exports.
- CLI extraction, re-export, and run summary.
- Initial PySide6 desktop window.

## What is next

- Review/edit screen with low-confidence filtering.
- Portable Windows and Linux packages with bundled OCR/PDF tools.
- Saved settings, recent projects, and resume/checkpoint support.
- More profiles (grammar, reasoning, general knowledge) and custom rules.
- Optional pypdfium2 backend to reduce external system dependencies.
- Static download site and GitHub Releases automation.

## Requirements

- Python 3.10+
- Poppler: `pdftotext`, `pdfinfo`, `pdftoppm`
- Tesseract OCR with Marathi data

Debian/Ubuntu:

```bash
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-mar
```

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e '.[dev]'
```

On systems where `python3 -m pip` is unavailable, create the venv first and use
the venv's Python.

Desktop UI dependencies:

```bash
python -m pip install -e '.[desktop]'
```

## CLI

```bash
# Extract all pages
qbank extract 1.pdf -o output

# Limit pages and use OCR only when text is too small
qbank extract 1.pdf -o output --page-range 1-20 --ocr-mode auto

# Re-export an existing database
qbank export --db output/project.sqlite -o output/export

# Show the latest run
qbank summary --db output/project.sqlite
```

Outputs:

- `questions_topicwise.txt`
- `questions.jsonl`
- `questions.csv`
- `questions.html`
- `project.sqlite`

## Desktop

```bash
qbank gui
# or
qbank-desktop
```

## Tests

```bash
pytest
```

## Architecture

```text
src/qbank/
  pdf.py             PDF text extraction, rendering, OCR fallback
  cleaning.py        OCR cleanup and quality checks
  parsing.py         question/option/answer parsing
  classification.py  profile loading
  profiles/maths.py  maths topic rules and filters
  storage.py         SQLite persistence and provenance
  pipeline.py        extraction pipeline
  export.py          TXT/JSONL/CSV/HTML exports
  cli.py             command-line interface
  desktop/app.py     PySide6 desktop shell
```

The engine is intentionally independent of the UI. A future web download page
does not need to process files; it only links to signed installers.

## Packaging notes

Planned targets:

- Windows: one-folder PyInstaller/Nuitka build + Inno Setup or NSIS installer.
- Linux: `.deb` and AppImage with Poppler/Tesseract dependencies documented or
  bundled.

Licensing must be reviewed before closed-source distribution:

- PyMuPDF is AGPL/commercial.
- Poppler is GPL.
- Qt/PySide is LGPL.
- Tesseract is Apache 2.0.

The current engine shells out to Poppler and Tesseract, which keeps the Python
code simple and makes the eventual backend replaceable.

## Privacy

All extraction and OCR runs locally. The app does not upload PDFs or extracted
questions. The website is for downloads, documentation, and release notes only.
