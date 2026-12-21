@echo off
setlocal
cd /d "%~dp0.."
echo [1/4] Installing build dependencies...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 goto failed
python -c "import PyInstaller; print('PyInstaller', PyInstaller.__version__)"
if errorlevel 1 goto failed
echo [2/4] Building standalone desktop application...
python -m PyInstaller --noconfirm --clean installer\daxia_ai.spec
if errorlevel 1 goto failed
echo [3/5] Running frozen executable dependency self-test...
dist\DaxiaAI.exe --self-test
if errorlevel 1 goto failed
echo [4/5] Checking Inno Setup compiler...
where ISCC >nul 2>nul
if errorlevel 1 (
  echo Inno Setup compiler not found.
  echo Install Inno Setup 6 on the BUILD computer, then rerun this file.
  echo End users will NOT need Python or Inno Setup.
  goto failed
)
echo [5/5] Building Setup.exe...
ISCC installer\daxia_ai.iss
if errorlevel 1 goto failed
echo.
echo SUCCESS: installer\Output\DaxiaAI_Setup.exe
pause
exit /b 0
:failed
echo.
echo Build did not complete. See messages above.
pause
exit /b 1
