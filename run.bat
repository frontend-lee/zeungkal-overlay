@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem ------------------------------------------------------------------
rem  ARAM Mayhem Overlay - run from source (creates .venv on first run)
rem  * inside a git clone: pull the latest version first (warning only)
rem  * first run: creates .venv + syncs onnj.gg data once into data/
rem ------------------------------------------------------------------
if exist ".git" (
  where git >nul 2>nul
  if not errorlevel 1 (
    set "GIT_TERMINAL_PROMPT=0"
    echo [업데이트] git에서 최신 버전을 가져옵니다...
    git pull --ff-only
    if errorlevel 1 echo [경고] 자동 업데이트에 실패했습니다. 현재 버전으로 그대로 실행합니다.
  ) else (
    echo [경고] git 명령이 없어 자동 업데이트를 건너뜁니다.
  )
)

where python >nul 2>nul || (
  echo [오류] Python 3.10 이상이 필요합니다. https://www.python.org/downloads/ 에서 설치하세요.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/2] 가상환경 .venv 생성 중...
  python -m venv .venv || goto :err
  echo [2/2] 패키지 설치 중... 처음 한 번만 실행됩니다.
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :err
)

if not exist "data\mayhem_data.json" (
  echo [데이터] 캐시가 없어 한 번만 onnj.gg에서 데이터를 받습니다...
  ".venv\Scripts\python.exe" sync_data.py || goto :err
)

".venv\Scripts\python.exe" overlay.py %*
exit /b 0

:err
echo.
echo [오류] 실행 준비에 실패했습니다. 인터넷 연결과 Python 설치를 확인하세요.
pause
exit /b 1
