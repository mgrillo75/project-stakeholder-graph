@echo off
cd /d "%~dp0"

echo ============================================================
echo  Project Stakeholder Graph
echo ============================================================

where python >nul 2>nul
if %errorlevel% == 0 (
    set PY=python
) else (
    where py >nul 2>nul
    if %errorlevel% == 0 (
        set PY=py
    ) else (
        echo Could not find "python" or "py" on PATH. Install Python 3.11+ and try again.
        pause
        exit /b 1
    )
)

echo.
echo [1/2] Checking dependencies...
%PY% -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo Dependency install failed.
    pause
    exit /b 1
)

echo.
echo [2/2] Running pipeline: parse, extract, resolve, build, render
echo       The "extract" step calls the Anthropic API using the key in .env.
echo       Pass --no-llm to skip that and use deterministic extraction only.
echo.
%PY% -m stakeholder_graph.cli run %*
if errorlevel 1 (
    echo.
    echo Pipeline failed - see the error above.
    pause
    exit /b 1
)

echo.
echo Done. Opening build\index.html ...
start "" "%~dp0build\index.html"
