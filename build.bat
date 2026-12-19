@echo off
rem Build GameTranslator.exe into dist\GameTranslator and zip it for a GitHub release.
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt
)
.venv\Scripts\python -m pip install -q pyinstaller
.venv\Scripts\pyinstaller --noconfirm --clean --windowed --name GameTranslator --icon icon.ico ^
  --collect-submodules winrt --collect-binaries winrt app.py || exit /b 1
copy /y config.example.json dist\GameTranslator\ >nul
copy /y glossary.json dist\GameTranslator\ >nul
copy /y icon.ico dist\GameTranslator\ >nul
copy /y README.md dist\GameTranslator\ >nul
powershell -NoProfile -Command "Compress-Archive -Force -Path dist\GameTranslator -DestinationPath dist\GameTranslator-windows.zip"
echo Done: dist\GameTranslator-windows.zip
