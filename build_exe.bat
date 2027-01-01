@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem ------------------------------------------------------------------
rem  ARAM Mayhem Overlay - one-click Windows .exe builder (PyInstaller)
rem  Output: dist\ARAMMayhemOverlay.exe  (single file, no console)
rem ------------------------------------------------------------------
where python >nul 2>nul || (
  echo [오류] Python 3.10 이상이 필요합니다. https://www.python.org/downloads/ 에서 설치하세요.
  echo        설치 시 "Add python.exe to PATH" 를 꼭 체크하세요.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/5] 가상환경 .venv 생성 중...
  python -m venv .venv || goto :err
)
set "PY=.venv\Scripts\python.exe"

echo [2/5] 패키지 설치 중... (PySide6-Essentials, mss, numpy, Pillow, Windows OCR winrt, PyInstaller)
"%PY%" -m pip install --upgrade pip >nul
"%PY%" -m pip install -r requirements.txt pyinstaller || goto :err

if not exist "data\mayhem_data.json" (
  echo [3/5] 게임 데이터 1회 동기화 중...
  "%PY%" sync_data.py || goto :err
) else (
  echo [3/5] data\mayhem_data.json 캐시 사용
)

echo [4/5] exe 빌드 중... (1~3분 걸릴 수 있어요)
"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name ARAMMayhemOverlay ^
  --icon "assets\app.ico" ^
  --add-data "data;data" ^
  --collect-submodules mss ^
  --collect-submodules winrt ^
  --exclude-module tkinter ^
  overlay.py || goto :err

echo [5/5] 완료!
echo.
echo   실행 파일: %CD%\dist\ARAMMayhemOverlay.exe
echo   이 파일 하나만 복사해서 실행하면 됩니다. (데이터가 exe 안에 포함됨)
echo   새 패치가 나오면 exe 창 안의 [동기화] 버튼을 한 번 누르세요.
echo.
pause
exit /b 0

:err
echo.
echo [오류] 빌드에 실패했습니다. 위 메시지를 확인하세요.
pause
exit /b 1
