$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

python -m pip install -e ".[desktop]"
python -m pip install pyinstaller

pyinstaller --noconfirm --windowed --name "QuestionBankBuilder" `
  --add-data "configs;configs" `
  --collect-all PySide6 `
  src/qbank/desktop/app.py
