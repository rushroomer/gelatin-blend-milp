@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "FACTORY_DEMO_ENV=.venv\Scripts\python.exe"
if exist "%FACTORY_DEMO_ENV%" goto dependencies

py -3.13 -c "import struct; assert struct.calcsize('P') == 8" >nul 2>&1
if errorlevel 1 goto python_path
py -3.13 -m venv .venv || goto failed
goto dependencies

:python_path
python -c "import struct,sys; assert sys.version_info[:2] == (3,13) and struct.calcsize('P') == 8" >nul 2>&1
if errorlevel 1 (
    echo Install Windows Python 3.13 x64 and add it to PATH, then run this file again.
    goto failed
)
python -m venv .venv || goto failed

:dependencies
"%FACTORY_DEMO_ENV%" -c "import highspy,openpyxl,pandas,plotly,streamlit" >nul 2>&1
if errorlevel 1 (
    echo Installing demo dependencies from the included wheel files...
    "%FACTORY_DEMO_ENV%" -m pip install --no-index --find-links solver_wheels highspy openpyxl pandas plotly streamlit || goto failed
)
if /i "%~1"=="--check" goto check_demo
echo Starting the demo at http://localhost:8501
"%FACTORY_DEMO_ENV%" -m streamlit run app.py --server.address localhost --server.port 8501
if errorlevel 1 goto failed
exit /b 0

:check_demo
"%FACTORY_DEMO_ENV%" tests_verify.py --demo-check
exit /b %errorlevel%

:failed
if /i not "%~1"=="--check" pause
exit /b 1
