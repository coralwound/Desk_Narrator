@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "logs" mkdir "logs"

set "NO_PAUSE=0"
if /i "%~1"=="--no-pause" set "NO_PAUSE=1"
set "RELEASE_DIR=..\release"

echo ==================================================
echo   DeskNarrator - 桌面旁白君 独立 EXE 一键打包脚本
echo ==================================================
echo.

if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" -c "import PyInstaller, webview, pystray, fastapi, uvicorn" >nul 2>&1
if errorlevel 1 goto :missing_deps

set "APP_VER="
for /f "usebackq delims=" %%v in (`.venv\Scripts\python.exe -c "from version import APP_VERSION; print(APP_VERSION)"`) do set "APP_VER=%%v"
if "%APP_VER%"=="" goto :err_version

set "ZIP_NAME=DeskNarrator_v%APP_VER%_Win64_Portable.zip"
set "ZIP_PATH=%RELEASE_DIR%\%ZIP_NAME%"
echo [版本] 当前打包目标版本：v%APP_VER%
echo [目标] 新便携压缩包：%ZIP_PATH%
if exist "%ZIP_PATH%" goto :err_zip_exists

if exist "assets\app.ico" goto :icon_ready
echo [1/4] 正在生成多尺寸应用图标 assets\app.ico ...
".venv\Scripts\python.exe" generate_icon.py
if errorlevel 1 goto :err_icon
goto :clean_old

:icon_ready
echo [1/4] 已检测到原创应用图标 assets\app.ico

:clean_old
echo [2/4] 正在滚动清理构建缓存与运行目录（保留所有历史版本 zip）...
if not exist "%RELEASE_DIR%" mkdir "%RELEASE_DIR%"
if exist "build" rmdir /s /q "build"
if exist "%RELEASE_DIR%\DeskNarrator" rmdir /s /q "%RELEASE_DIR%\DeskNarrator"

echo [3/4] 正在使用 PyInstaller 打包 DeskNarrator.exe（请耐心等待 30-90 秒）...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath "%RELEASE_DIR%" DeskNarrator.spec
if errorlevel 1 goto :err_build

if not exist "%RELEASE_DIR%\DeskNarrator\DeskNarrator.exe" goto :err_build

rem 强制确保分发目录洁净：绝不包含个人 config.json、logs 或 bat 调试脚本
if exist "%RELEASE_DIR%\DeskNarrator\config.json" del /f /q "%RELEASE_DIR%\DeskNarrator\config.json"
if exist "%RELEASE_DIR%\DeskNarrator\logs" rmdir /s /q "%RELEASE_DIR%\DeskNarrator\logs"
if exist "%RELEASE_DIR%\DeskNarrator\*.bat" del /f /q "%RELEASE_DIR%\DeskNarrator\*.bat"
if exist "..\README.md" copy /y "..\README.md" "%RELEASE_DIR%\DeskNarrator\README.md" >nul

echo [4/4] 正在打包新版绿色便携压缩包 %ZIP_PATH% ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '..\release\DeskNarrator' -DestinationPath '%ZIP_PATH%'"
if errorlevel 1 goto :err_zip

echo.
echo [完成] v%APP_VER% 打包成功！已完整保留所有上一代历史压缩包。
echo   最新运行目录：..\release\DeskNarrator\DeskNarrator.exe
echo   新版便携包  ：%ZIP_PATH%
echo   分发目录已校验洁净，可直接解压双击运行，无需安装 Python。
echo.
if "%NO_PAUSE%"=="1" exit /b 0
pause
exit /b 0

:no_venv
echo [错误] 未检测到 .venv 虚拟环境，请先双击运行 install.bat。
goto :fail

:missing_deps
echo [错误] 缺少打包或桌面窗口依赖，请先双击运行 install.bat 补装依赖。
goto :fail

:err_version
echo [错误] 无法从 source\version.py 读取 APP_VERSION，请检查文件是否完整。
goto :fail

:err_zip_exists
echo [拦截] 目标压缩包已存在：%ZIP_PATH%
echo [提示] 为保留上一代历史压缩包，严禁覆盖同名 zip。
echo        请先打开 source\version.py 递增末位小版本号（例如 0.3.0 改为 0.3.1）后再重新打包。
goto :fail

:err_icon
echo [错误] 生成应用图标失败，请检查 generate_icon.py。
goto :fail

:err_build
echo [错误] PyInstaller 打包失败，请查看上方输出日志。
goto :fail

:err_zip
echo [错误] 压缩便携包失败，但 DeskNarrator.exe 已生成。
goto :fail

:fail
echo.
if "%NO_PAUSE%"=="1" exit /b 1
pause
exit /b 1
