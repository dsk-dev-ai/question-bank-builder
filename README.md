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
- Subject profiles: `maths`, `reasoning`, `marathi`, `english`,
  `general-knowledge`, `computer`, plus `general` for any subject.
- Custom YAML subject profiles with topic rules, exclusions, and fallback topics.
- Subject and topic selection in the desktop UI and CLI.
- Review/edit screen with search, topic filters, low-confidence and unreviewed filters.
- Saved window state, last-used extraction settings, and a recent-PDF menu.
- SQLite project database with per-page provenance and review status.
- Topic-wise TXT, JSONL, CSV, and HTML exports.
- CLI extraction, profile discovery, re-export, and run summary.
- PySide6 desktop window with extraction and review.

## What is next

- Portable Windows and Linux packages with bundled OCR/PDF tools.
- Project resume/checkpoint support for interrupted large PDFs.
- More ready-made profiles (grammar, reasoning, general knowledge).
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

# Any subject: keep unmatched questions under "Other / Unclassified"
qbank extract 1.pdf --subject general -o output

# Keep only selected topics
qbank extract 1.pdf --subject general \
  --topics "Quantitative Aptitude,Reasoning" -o output

# Use a custom profile file
qbank extract 1.pdf --subject ./profiles/my-subject.yaml -o output

# List available subjects and their topics
qbank profiles

# Re-export an existing database
qbank export --db output/project.sqlite -o output/export

# Export only questions marked reviewed in the desktop review screen
qbank export --db output/project.sqlite -o output/export --reviewed-only

# Show the latest run
qbank summary --db output/project.sqlite
```

Outputs:

- `questions_topicwise.txt`
- `questions.jsonl`
- `questions.csv`
- `questions.html`
- `project.sqlite`

## Subjects and custom profiles

The desktop app shows a **Subject** selector and a topic checklist. Built-in
profiles are `maths`, `reasoning`, `marathi`, `english`, `general-knowledge`,
and `computer`. `general` is a catch-all profile that keeps unmatched questions,
while the subject-specific profiles are strict and drop questions that do not
match their topic rules.

In the desktop app, use **Add…** next to the Subject selector to create a
keyword-based profile without writing YAML. The **Folder** button opens the
custom profile directory so profiles can be edited or shared.

To add another subject manually, create a YAML file in one of these locations:

- `./configs/profiles/`
- `./profiles/`
- `~/.config/qbank/profiles/` (Linux) or `%APPDATA%\qbank\profiles` (Windows)
- any directory in `QBANK_PROFILE_DIR`

Example:

```yaml
name: reasoning
label: Reasoning
description: Reasoning questions with Marathi and English keywords.
include_unmatched: false
fallback_topic: Unclassified

topics:
  - name: Coding-Decoding
    pattern: '(?:कोड|संकेत|\b(?:coding|decoding)\b)'
  - name: Blood Relations
    pattern: '(?:रक्तसंबंध|\bblood relation\b)'
  - name: Series
    pattern: '(?:मालिका|क्रम|\b(?:series|sequence)\b)'
    requires_digit: true
```

Rules support `pattern`, optional `exclude`, and `requires_digit`. The profile
supports a global `blacklist`, `very_specific` exceptions, `fallback_topic`,
and `include_unmatched`. A profile can also override `question_start_pattern`
when a PDF uses a non-standard question marker.

## Desktop

```bash
qbank gui
# or
qbank-desktop
```

Choose a PDF, subject, topics, OCR mode, and page range, then start extraction.
After extraction, open **Review questions** to:

- Add custom subjects with keyword-based topic rules.
- Filter by topic, confidence, review status, or text search.
- Correct the topic, question, options, or answer.
- Mark questions reviewed, delete bad extractions, and track review progress.
- Export only reviewed questions when you are ready to publish.
- Re-export TXT, JSONL, CSV, and HTML immediately after saving.

Review status is stored in `project.sqlite` and included in JSONL/CSV exports.

The app restores the last PDF, output folder, subject, topics, OCR mode, page
range, window size, and recent PDFs on the next launch. Use the **Recent…**
button next to the PDF field to reopen a previous file.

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
  classification.py  profile discovery, YAML profiles, topic matching
  profiles/maths.py  built-in maths rules and filters
  profiles/data/     built-in YAML profiles (general catch-all)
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
