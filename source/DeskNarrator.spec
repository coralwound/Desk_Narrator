# -*- mode: python ; coding: utf-8 -*-
"""DeskNarrator（桌面旁白君）PyInstaller 标准 --onedir + --noconsole 打包配置。"""

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

datas = [
    ("panel.html", "."),
    ("assets/app.ico", "assets"),
]
binaries = []
hiddenimports = [
    # 项目自身模块
    "app_window",
    "attention",
    "config",
    "narrator",
    "overlay",
    "reply",
    "speaker",
    "tray",
    "version",
    "watcher",
    "web_panel",
    # Windows 输入与托盘后端
    "pynput.keyboard._win32",
    "pynput.mouse._win32",
    "pystray._win32",
    # pywebview WinForms / Edge WebView2 后端
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "clr",
    # 异步 Web 控制台与 HTTP/SSL 依赖
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "fastapi",
    "starlette",
    "pydantic",
    "anyio",
    "sniffio",
    "h11",
    "certifi",
    "truststore",
    "edge_tts",
    "aiohttp",
    "openai",
    "mss",
    "pygame",
    "tkinter",
]

# 显式收集所有跨电脑易缺失的数据文件、DLL 与原生运行时
datas += collect_data_files("certifi")
datas += collect_data_files("edge_tts")

for pkg_name in ("webview", "pythonnet", "clr_loader", "pygame"):
    d, b, h = collect_all(pkg_name)
    datas += d
    binaries += b
    hiddenimports += h

for sub_pkg in ("uvicorn", "fastapi", "pystray", "pynput", "httpx2", "httpcore2", "httpx", "httpcore"):
    try:
        hiddenimports += collect_submodules(sub_pkg)
    except Exception:
        pass

hiddenimports = sorted(set(hiddenimports))

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib",
        "scipy",
        "pandas",
        "numpy.tests",
        "pytest",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DeskNarrator",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="assets/app.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DeskNarrator",
)
