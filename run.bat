@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

rem ------------------------------------------------------------------
rem  ARAM Mayhem Overlay - run from source (creates .venv on first run)
rem  Step 0: find Python 3.10+ (auto-install Python 3.12 with winget if missing)
rem  Step 1: auto-update (git pull in a git clone, else zero-dep auto_update.py)
rem  Step 2: create .venv + install packages on first run
rem  Step 3: sync onnj.gg data once into data/
rem  Step 4: launch overlay.py (pythonw.exe: no console; --console keeps it)
rem ------------------------------------------------------------------

rem ---- pending run.bat.new from a previous update: switch to it ----
if /i "%~nx0"=="run.bat.new" goto :main
if exist "run.bat.new" goto :handover

:main
rem ---------- Step 0: Python check + auto-install ----------
set "PY_EXE="
for /f "delims=" %%P in ('where python 2^>nul') do call :try_py "%%P"
if defined PY_EXE goto :py_ready
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do call :try_py "%%P"
if defined PY_EXE goto :py_ready
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY_EXE goto :py_ready
if exist "%ProgramFiles%\Python312\python.exe" set "PY_EXE=%ProgramFiles%\Python312\python.exe"
if defined PY_EXE goto :py_ready

echo [Python] Python 3.10 이상이 없어 자동 설치를 시도합니다. Python 3.12는 PySide6/winrt 패키지가 안정적입니다.
where winget >nul 2>nul
if errorlevel 1 goto :py_missing
winget install -e --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
if errorlevel 1 echo [경고] winget 자동 설치가 실패했습니다. 설치된 Python이 있으면 계속 진행합니다.
call :recheck_py
if defined PY_EXE goto :py_ready

:py_missing
echo [오류] Python 3.10 이상이 필요합니다.
echo        https://www.python.org/downloads/ 에서 Python 3.12를 설치하고 Add python.exe to PATH를 체크하세요.
pause
exit /b 1

:py_ready
rem ---------- Step 1: auto-update ----------
if exist ".git" goto :upd_git
goto :upd_zip

:upd_git
where git >nul 2>nul
if errorlevel 1 goto :upd_zip
set "GIT_TERMINAL_PROMPT=0"
echo [업데이트] git에서 최신 버전을 가져옵니다...
git pull --ff-only
if errorlevel 1 echo [경고] git 자동 업데이트에 실패했습니다. 현재 버전으로 계속 실행합니다.
goto :upd_done

:upd_zip
if not exist "auto_update.py" goto :upd_done
echo [업데이트] git 없이 최신 버전을 확인합니다...
"%PY_EXE%" auto_update.py
if "%ERRORLEVEL%"=="2" goto :upd_req
goto :upd_done

:upd_req
if not exist ".venv\Scripts\python.exe" goto :upd_done
echo [업데이트] requirements.txt가 바뀌어 패키지를 다시 설치합니다...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 echo [경고] 패키지 갱신에 실패했습니다. 현재 버전으로 계속 시도합니다.
goto :upd_done

:upd_done
if exist "run.bat.new" goto :handover

rem ---------- Step 2: .venv + packages ----------
if exist ".venv\Scripts\python.exe" goto :venv_ok
echo [1/2] 가상환경 .venv 생성 중...
"%PY_EXE%" -m venv .venv
if errorlevel 1 goto :err
echo [2/2] 패키지 설치 중... 처음 한 번만 실행됩니다.
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :err

:venv_ok
rem ---------- Step 3: data cache ----------
if exist "data\mayhem_data.json" goto :data_ok
echo [데이터] 캐시가 없어 한 번만 onnj.gg에서 데이터를 받습니다...
".venv\Scripts\python.exe" sync_data.py
if errorlevel 1 goto :err

:data_ok
rem ---------- Step 4: launch ----------
rem 기본: .venv의 pythonw.exe로 콘솔 없이 실행하고 run.bat은 바로 끝나 콘솔창이 자동으로 닫힘
rem 인자로 --console을 주면 콘솔창을 유지한 채 python.exe로 실행 (디버그용)
set "VENV_PY=.venv\Scripts\python.exe"
set "VENV_PYW=.venv\Scripts\pythonw.exe"
set "CONSOLE_MODE="
if not "%~1"=="" for %%A in (%*) do if /i "%%A"=="--console" set "CONSOLE_MODE=1"
if defined CONSOLE_MODE goto :launch_console
if not exist "%VENV_PYW%" goto :launch_console
echo [실행] 오버레이를 시작합니다. 잠시 후 이 콘솔창은 자동으로 닫힙니다.
start "" "%VENV_PYW%" overlay.py %*
exit /b 0

:launch_console
if not exist "%VENV_PYW%" echo [안내] pythonw.exe가 없어 콘솔창을 유지한 채 실행합니다.
"%VENV_PY%" overlay.py %*
exit /b 0

:err
echo.
echo [오류] 실행 준비에 실패했습니다. 인터넷 연결과 Python 설치를 확인하세요.
pause
exit /b 1

rem ---------- pending run.bat.new handover ----------
:handover
echo [업데이트] 새 run.bat을 적용합니다...
move /y "run.bat" "run.bat.old" >nul 2>nul
move /y "run.bat.new" "run.bat" >nul 2>nul
if exist "run.bat.old" del "run.bat.old" >nul 2>nul
if exist "run.bat.new" goto :handover_call
call "run.bat" %*
exit /b %ERRORLEVEL%

:handover_call
call "run.bat.new" %*
exit /b %ERRORLEVEL%

rem ---------- helper subroutines ----------
:recheck_py
set "PY_EXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY_EXE exit /b 0
if exist "%ProgramFiles%\Python312\python.exe" set "PY_EXE=%ProgramFiles%\Python312\python.exe"
if defined PY_EXE exit /b 0
for /f "delims=" %%P in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do call :try_py "%%P"
if defined PY_EXE exit /b 0
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do call :try_py "%%P"
exit /b 0

:try_py
if defined PY_EXE exit /b 0
if "%~1"=="" exit /b 0
"%~1" -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY_EXE=%~1"
exit /b 0
