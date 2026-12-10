@echo off
rem Mo dau truong agents-debate nhu mot app: nhap dup file nay.
rem - Neu dau truong dang chay: chi mo trinh duyet.
rem - Neu chua: chay ngam (khong co cua so terminal) roi mo trinh duyet.
rem Tat dau truong: chay lai file nay voi tham so "stop", hoac tat pythonw.exe trong Task Manager.

setlocal
set "ROOT=%~dp0"
set "PORT=8765"
set "URL=http://127.0.0.1:%PORT%/"
set "PYW=%ROOT%.venv\Scripts\pythonw.exe"

if /i "%~1"=="stop" goto :stop

if not exist "%PYW%" (
  echo Khong tim thay %PYW%
  echo Hay cai dat moi truong ao theo README ^(muc 3^) truoc.
  pause
  exit /b 1
)

call :alive
if not errorlevel 1 (
  start "" "%URL%"
  exit /b 0
)

start "" "%PYW%" -m review_room.ui --port %PORT%

rem Cho server len (toi da ~10 giay) roi mo trinh duyet.
for /l %%i in (1,1,10) do (
  call :alive
  if not errorlevel 1 (
    start "" "%URL%"
    exit /b 0
  )
  >nul ping -n 2 127.0.0.1
)

echo Dau truong chua khoi dong duoc sau 10 giay.
echo Thu chay tay de xem loi: "%ROOT%.venv\Scripts\python.exe" -m review_room.ui --port %PORT%
pause
exit /b 1

:alive
"%SystemRoot%\System32\curl.exe" -s -o nul -m 1 "%URL%" >nul 2>&1
exit /b %errorlevel%

:stop
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:"127.0.0.1:%PORT% .*LISTENING"') do (
  taskkill /pid %%p /f >nul 2>&1 && echo Da tat dau truong ^(PID %%p^).
)
exit /b 0
