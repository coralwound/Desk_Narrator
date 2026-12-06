@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "logs" mkdir "logs"

if not exist ".venv\Scripts\python.exe" goto :no_venv

".venv\Scripts\python.exe" -c "import pystray, fastapi, uvicorn" >nul 2>&1
if errorlevel 1 goto :missing_deps

echo 正在启动 DeskNarrator - 桌面旁白君 ...
".venv\Scripts\python.exe" main.py
if errorlevel 1 goto :run_failed
exit /b 0

:no_venv
echo [提示] 尚未创建虚拟环境，请先双击运行 install.bat 完成依赖安装。
echo.
pause
exit /b 1

:missing_deps
echo [提示] 检测到缺少运行依赖 pystray / fastapi / uvicorn，请先双击运行 install.bat 补装依赖。
echo.
pause
exit /b 1

:run_failed
echo.
echo [错误] 程序异常退出，请查看 logs\latest_error.txt 了解详情。
echo.
pause
exit /b 1
