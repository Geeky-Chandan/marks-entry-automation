@echo off
REM Starts the mock portal, backend API and frontend in separate windows.
echo Starting mock examination portal on http://localhost:9000
start "Mock Portal" cmd /k "cd mock-portal && python -m uvicorn app:app --port 9000"
timeout /t 3 /nobreak >nul

echo Starting backend API on http://localhost:8000
REM --timeout-graceful-shutdown: open live-run streams (SSE) must not hold a restart.
start "Backend API" cmd /k "cd backend && python -m uvicorn app.main:app --port 8000 --timeout-graceful-shutdown 5"
timeout /t 4 /nobreak >nul

echo Starting frontend on http://localhost:5173
start "Frontend" cmd /k "cd frontend && npm run dev"

echo.
echo ----------------------------------------------------------
echo   App     http://localhost:5173
echo   API     http://localhost:8000/docs
echo   Portal  http://localhost:9000   (examcell / portal123)
echo.
echo   Sign in as faculty@demo.edu / faculty123
echo.
echo   Chrome extension: chrome://extensions -^> Load unpacked -^> .\extension
echo ----------------------------------------------------------
pause
