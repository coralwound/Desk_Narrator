@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist "logs" mkdir "logs"

echo ==================================================
echo   DeskNarrator - 桌面旁白君 一键环境安装脚本
echo ==================================================
echo.

set "PY_CMD="
py -3 --version >nul 2>&1
if not errorlevel 1 goto :use_py3

python --version >nul 2>&1
if not errorlevel 1 goto :use_python

echo [错误] 未检测到可用的 Python 3.10+，请先安装 Python 3.10 及以上版本。
>>"logs\latest_error.txt" echo [%date% %time%] install.bat 错误: 未检测到 Python 3.10+
goto :fail

:use_py3
set "PY_CMD=py -3"
goto :check_version

:use_python
set "PY_CMD=python"
goto :check_version

:check_version
echo [1/4] 检测到 Python 命令: %PY_CMD%
%PY_CMD% -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 goto :err_py_version

if exist ".venv\Scripts\python.exe" goto :venv_ready
echo [2/4] 正在创建独立虚拟环境 .venv ...
%PY_CMD% -m venv .venv
if errorlevel 1 goto :err_venv
goto :install_deps

:venv_ready
echo [2/4] 检测到已存在 .venv 虚拟环境，跳过创建。

:install_deps
echo [3/4] 正在升级 pip 并安装项目依赖 requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if not errorlevel 1 goto :init_config

echo [提示] 官方 pip 源安装失败，正在自动切换清华国内镜像源重试 ...
".venv\Scripts\python.exe" -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
if errorlevel 1 goto :err_pip

:init_config
echo [4/4] 正在初始化默认配置文件 config.json ...
".venv\Scripts\python.exe" -c "from config import load_or_create_config; load_or_create_config()"
if errorlevel 1 goto :err_config

echo.
echo [完成] 环境安装与配置初始化成功！
echo 下一步请双击 start.bat 启动桌面旁白君：
echo   1. 在弹出的原生主窗口「AI 服务商」页选择常用模型并填入 API Key（本地 Ollama 免填）
echo   2. 点击「保存并热生效」即可开始体验，也可手动编辑本目录下的 config.json
echo.
pause
exit /b 0

:err_py_version
echo [错误] 当前 Python 版本低于 3.10，请升级到 Python 3.10+ 后重试。
>>"logs\latest_error.txt" echo [%date% %time%] install.bat 错误: Python 版本低于 3.10
goto :fail

:err_venv
echo [错误] 创建虚拟环境 .venv 失败，请检查 Python 安装是否完整。
>>"logs\latest_error.txt" echo [%date% %time%] install.bat 错误: 创建 .venv 失败
goto :fail

:err_pip
echo [错误] 官方源与清华镜像源均安装失败，请检查网络或手动尝试阿里云源：
echo        .venv\Scripts\python.exe -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
>>"logs\latest_error.txt" echo [%date% %time%] install.bat 错误: pip 依赖安装失败
goto :fail

:err_config
echo [错误] 初始化 config.json 失败，请查看 logs\latest_error.txt。
>>"logs\latest_error.txt" echo [%date% %time%] install.bat 错误: 初始化 config.json 失败
goto :fail

:fail
echo.
pause
exit /b 1
