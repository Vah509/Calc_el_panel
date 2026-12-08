@echo off
rem ============================================================
rem Запуск ЭлектроЩит на Windows БЕЗ Docker (база SQLite).
rem Нужен только Python 3.11+ (python.org, галочка "Add to PATH").
rem Первый запуск ставит зависимости (1-2 минуты), дальше быстро.
rem Данные лежат в файле local.db рядом с этим файлом.
rem Закрыть приложение: закройте это окно (или Ctrl+C).
rem ============================================================
chcp 65001 >nul
cd /d "%~dp0"

set PY=python
%PY% --version >nul 2>nul
if errorlevel 1 (
  set PY=py -3
  %PY% --version >nul 2>nul
  if errorlevel 1 (
    echo Python не найден. Установите Python 3.11+ с python.org и отметьте "Add python.exe to PATH".
    pause
    exit /b 1
  )
)

if not exist venv (
  echo Создаю окружение venv...
  %PY% -m venv venv
  if errorlevel 1 ( echo Не удалось создать venv. & pause & exit /b 1 )
)

call venv\Scripts\activate.bat
echo Проверяю зависимости...
pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 ( echo Не удалось установить зависимости. & pause & exit /b 1 )

echo.
echo ЭлектроЩит запускается: http://localhost:8000
echo Чтобы остановить - закройте это окно.
start "" cmd /c "timeout /t 4 >nul & start http://localhost:8000"
uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
