$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

if (-not (Test-Path .venv)) {
  python -m venv .venv
}
. .venv\Scripts\Activate.ps1
python -m pip install -e ".[desktop,pdfium]"
python -m pip install pyinstaller

if (Test-Path build\pyinstaller) { Remove-Item -Recurse -Force build\pyinstaller }
if (Test-Path dist\QuestionBankBuilder) { Remove-Item -Recurse -Force dist\QuestionBankBuilder }
python -m PyInstaller --noconfirm --clean --windowed `
  --name "QuestionBankBuilder" `
  --paths src `
  --collect-all qbank `
  --collect-all pypdfium2 `
  --icon "packaging\windows\question-bank-builder.ico" `
  packaging\launcher.py

Write-Host @"
Built dist\QuestionBankBuilder\QuestionBankBuilder.exe

PDFium is bundled for text extraction and page rendering. Tesseract
(tesseract.exe plus mar/eng traineddata) is still needed for OCR. Poppler is
optional and is used first when installed.
"@
