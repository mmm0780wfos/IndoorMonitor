@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  set "PYTHON=python"
) else (
  set "PYTHON=py -3"
)
%PYTHON% -c "import qrcode" >nul 2>nul
if errorlevel 1 (
  echo Installing QR code dependency...
  %PYTHON% -m pip install -r requirements-pairing.txt
  if errorlevel 1 goto failed
)
echo Close Arduino Serial Monitor and any old Indoor bridge before continuing.
echo Open http://localhost:8765 once the bridge starts.
%PYTHON% bridge.py --port COM7 --host 0.0.0.0 %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo Indoor Monitor could not start. Check the messages above.
pause
exit /b 1
