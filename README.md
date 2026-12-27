# Question Bank Builder

Offline desktop tool for turning large PDF question banks into clean, topic-wise,
reviewable question data. The download website only distributes installers; PDFs
never leave the user's computer.

Status: **v1.0.0**. The extraction engine, CLI, and desktop review flow
work. Linux `.deb` packaging and the Windows Inno Setup installer pipeline are
in place; code signing is still pending.

## What works now

- PDF text extraction with Poppler, with a PDFium fallback.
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
- Linux `.deb` package with bundled Python, Qt, and PDFium.

## What is next

- Signed Windows/Linux installers and fully bundled OCR tools.
- Project resume/checkpoint support for interrupted large PDFs.
- More ready-made profiles (grammar, reasoning, general knowledge).
- Static download site and GitHub Releases automation.

## Requirements

- Python 3.10+
- Poppler (`pdftotext`, `pdfinfo`, `pdftoppm`) **or** the optional PDFium extra
- Tesseract OCR with Marathi data (for scanned pages and `--ocr-mode always`)

Debian/Ubuntu:

```bash
sudo apt install poppler-utils tesseract-ocr tesseract-ocr-mar
```

## Development setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e '.[dev,pdfium]'
```

On systems where `python3 -m pip` is unavailable, create the venv first and use
the venv's Python.

Desktop UI dependencies:

```bash
python -m pip install -e '.[desktop,pdfium]'
```

`pdfium` adds `pypdfium2` and Pillow, so the app can extract text and render OCR
pages without Poppler. When Poppler is available it is used first; otherwise the
PDFium backend is selected automatically. Force a backend with
`QBANK_PDF_BACKEND=poppler` or `QBANK_PDF_BACKEND=pdfium`.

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

# Show the latest run, including status and any failure details
qbank summary --db output/project.sqlite

# Safely resume the latest failed or cancelled run
qbank resume --db output/project.sqlite

# Explicitly export an incomplete run with an EXPORT_WARNING.txt file
qbank export --db output/project.sqlite --run 3 -o output/partial --allow-partial

# Check database integrity and schema version
qbank check --db output/project.sqlite

# Create a verified backup (default: alongside the database)
qbank backup --db output/project.sqlite -o output/project.backup.sqlite

# Restore from a verified backup; the previous database is preserved
qbank restore output/project.backup.sqlite --db output/project.sqlite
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
- Back up or restore a database from the **Database** menu.
- Cancel a running extraction, or resume a failed/cancelled run from the
  **Database** menu after an error, cancellation, or interrupted process.

Review status is stored in `project.sqlite` and included in JSONL/CSV exports.
Deleting a question moves it to trash so it can be restored with **Undo delete**;
review state and timestamps are preserved.

The app restores the last PDF, output folder, subject, topics, OCR mode, page
range, window size, and recent PDFs on the next launch. Use the **Recent…**
button next to the PDF field to reopen a previous file.

## Database safety

- The SQLite schema has an explicit version and transactional migrations.
- Before migrating an existing database, the app creates and verifies a
  pre-migration backup (`<name>.pre-migration-...sqlite`) beside it.
- Foreign-key enforcement is enabled on every connection. Connections wait up
  to 5 seconds for a competing writer, then report a clear busy/locked error.
- Local edits are stored in the database immediately. Deleted questions are
  soft-deleted and can be restored; they are excluded from counts and exports.
- Online backups use SQLite's backup API, include committed WAL contents, and
  are integrity-checked before the backup file is finalized.
- Restore verifies the backup before changing the target, preserves the
  previous database as `<name>.pre-restore-...sqlite`, and moves aside any
  `-wal`, `-shm`, or journal files. Close all app windows using the target
  database before restoring.

## Run safety and recovery

- Each extraction run records `running`, `completed`, `failed`, or `cancelled`
  status, the source PDF hash/size, the effective processing configuration,
  and per-page checkpoints.
- Cancelling stops active extraction/OCR work, removes OCR temporary images,
  and records the run as `cancelled`.
- A run left `running` by an interrupted process is recovered on the next
  database open and shown as interrupted; committed pages are preserved.
- Resume accepts failed/cancelled runs only after checking the PDF hash/size,
  configuration, page count, and saved checkpoints. Existing pages are skipped
  so resuming cannot duplicate them. Changed input is rejected without
  modifying the failed run.
- Exports of incomplete runs are blocked unless explicitly allowed with
  `--allow-partial` (CLI) or the desktop confirmation; such exports include
  `EXPORT_WARNING.txt`.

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

Current targets:

- Windows: `scripts/build_windows.ps1` produces a one-folder PyInstaller bundle;
  `packaging/windows/question-bank-builder.iss` builds an Inno Setup installer.
  The package is not code-signed yet.
- Linux: `scripts/build_deb.sh` produces a Debian package. AppImage packaging is
  still pending.

The bundle includes PDFium through the `pdfium` extra, so Poppler is optional.
The Windows installer bundles Tesseract with English and Marathi data. Linux
packages use the system Tesseract. See `packaging/README.md` for the folders
where bundled tools and `tessdata` are discovered.

Licensing must be reviewed before closed-source distribution:

- PyMuPDF is AGPL/commercial.
- Poppler is GPL.
- Qt/PySide is LGPL.
- Tesseract is Apache 2.0.
- PDFium/pypdfium2 is BSD-3-Clause/Apache-2.0; Pillow is MIT-CMU.

The current engine uses Poppler when present and falls back to PDFium for text
and page rendering. OCR still shells out to Tesseract, which keeps the Python
code simple and makes the eventual backend replaceable.

## Privacy

All extraction and OCR runs locally. The app does not upload PDFs or extracted
questions. The website is for downloads, documentation, and release notes only.
