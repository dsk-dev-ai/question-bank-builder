#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
. .venv/bin/activate
python -m pip install -e '.[desktop,pdfium]'
python -m pip install pyinstaller

rm -rf build/pyinstaller dist/QuestionBankBuilder
python -m PyInstaller --noconfirm --clean --windowed \
  --name QuestionBankBuilder \
  --paths src \
  --collect-all qbank \
  --collect-all pypdfium2 \
  packaging/launcher.py

cat <<'MSG'
Built dist/QuestionBankBuilder/QuestionBankBuilder

PDFium is bundled for text extraction and page rendering. Tesseract
(tesseract plus mar/eng traineddata) is still needed for OCR. Poppler is
optional and is used first when installed.
MSG
