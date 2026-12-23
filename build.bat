@echo off
cd /d %~dp0

python -m pip install --upgrade pip
python -m pip install -r requirements.txt

python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name AIWrongNotebook wrong_notebook.py

echo.
echo 生成完成：dist\AIWrongNotebook.exe
pause