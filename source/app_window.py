"""原生桌面软件主窗口模块（基于 pywebview / Edge WebView2）。

架构亮点：
1. 采用同可执行文件轻量子进程隔离运行 pywebview（独占 STA 主线程），
   与主进程的 tkinter（字幕/反驳框）和 pystray（托盘）100% 物理隔离，零线程死锁。
2. 点击右上角 X 隐藏窗口退居托盘继续后台运行；父进程退出时 stdin 管道断开自动自毁，零僵尸残留。
3. 自动注入原创 app.ico 到标题栏/任务栏，并开启 Windows 暗黑标题栏（DWMWA_USE_IMMERSIVE_DARK_MODE）。
4. 若目标精简版 Win10 缺少 Edge WebView2 运行时或初始化失败，自动降级为打开默认浏览器，绝不崩溃。
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Optional

logger = logging.getLogger("DeskNarrator.window")

WINDOW_TITLE = "DeskNarrator - 桌面旁白君"
APP_USER_MODEL_ID = "DeskNarrator.DesktopApp.v03"
AUTH_TOKEN_ENV_KEY = "DESKNARRATOR_AUTH_TOKEN"
FALLBACK_EXIT_CODE = 42

# Win32 窗口控制常量
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
SW_RESTORE = 9
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1 = 19

# 子进程内按路径缓存 Win32 HICON 句柄，避免反复 SHOW/loaded 导致 GDI 句柄泄漏
_ICON_HANDLE_CACHE: dict[str, tuple[int, int]] = {}


def _find_process_hwnds(target_pid: int) -> list[int]:
    """枚举属于指定进程 ID 的所有顶层窗口句柄。"""
    user32 = ctypes.windll.user32
    hwnds: list[int] = []

    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if WINDOW_TITLE in buf.value:
                    hwnds.append(int(hwnd))
        return True

    user32.EnumWindows(enum_proc_type(_callback), 0)
    return hwnds


def _apply_win32_window_polish(icon_path: str) -> None:
    """为 pywebview 主窗口注入暗黑标题栏与原生多尺寸 app.ico 图标。"""
    try:
        hwnds = _find_process_hwnds(os.getpid())
        if not hwnds:
            return
        user32 = ctypes.windll.user32
        dwmapi = getattr(ctypes.windll, "dwmapi", None)

        hicon_small = 0
        hicon_big = 0
        if icon_path and os.path.exists(icon_path):
            cached = _ICON_HANDLE_CACHE.get(icon_path)
            if cached is not None:
                hicon_small, hicon_big = cached
            else:
                user32.LoadImageW.argtypes = [
                    wintypes.HINSTANCE,
                    wintypes.LPCWSTR,
                    wintypes.UINT,
                    ctypes.c_int,
                    ctypes.c_int,
                    wintypes.UINT,
                ]
                user32.LoadImageW.restype = wintypes.HANDLE
                hicon_small = int(user32.LoadImageW(None, icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE) or 0)
                hicon_big = int(user32.LoadImageW(None, icon_path, IMAGE_ICON, 48, 48, LR_LOADFROMFILE) or 0)
                if hicon_small or hicon_big:
                    _ICON_HANDLE_CACHE[icon_path] = (hicon_small, hicon_big)

        for hwnd in hwnds:
            if hicon_small:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
            if hicon_big:
                user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
            # 启用 Windows 10/11 原生沉浸式暗黑标题栏，与 #0D0E11 背景融为一体
            if dwmapi is not None:
                dark_val = ctypes.c_int(1)
                for attr in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1):
                    try:
                        dwmapi.DwmSetWindowAttribute(
                            wintypes.HWND(hwnd),
                            ctypes.c_uint(attr),
                            ctypes.byref(dark_val),
                            ctypes.sizeof(dark_val),
                        )
                    except Exception:
                        pass
    except Exception:
        pass


def _bring_window_to_front() -> None:
    """用 Win32 将当前主窗口从隐藏/最小化态唤起并置前激活。"""
    try:
        user32 = ctypes.windll.user32
        for hwnd in _find_process_hwnds(os.getpid()):
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def run_window_process(url: str, icon_path: str = "", start_hidden: bool = False) -> int:
    """子进程入口：独占 STA 主线程运行 pywebview 原生桌面窗口。"""
    # 从一次性环境变量取出本地会话 Token 后立即擦除，避免命令行参数暴露令牌
    auth_token = os.environ.pop(AUTH_TOKEN_ENV_KEY, "").strip()
    target_url = url
    if auth_token and "token=" not in target_url:
        sep = "&" if "?" in target_url else "?"
        target_url = f"{target_url.rstrip('/')}/{sep}token={auth_token}" if "?" not in target_url else f"{target_url}{sep}token={auth_token}"

    # 设置独立任务栏 AppUserModelID，确保任务栏图标与分组展示原创图标
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass

    try:
        import webview
    except Exception as exc:
        print(f"FALLBACK_BROWSER:导入 pywebview 失败: {exc}", flush=True)
        return FALLBACK_EXIT_CODE

    allow_close = threading.Event()
    win_holder: dict[str, object] = {}

    try:
        win = webview.create_window(
            title=WINDOW_TITLE,
            url=target_url,
            width=1080,
            height=720,
            min_size=(900, 600),
            resizable=True,
            hidden=start_hidden,
            background_color="#0D0E11",
            text_select=True,
        )
        if win is None:
            print("FALLBACK_BROWSER:webview.create_window 返回空窗口", flush=True)
            return FALLBACK_EXIT_CODE
        win_holder["win"] = win
    except Exception as exc:
        print(f"FALLBACK_BROWSER:创建窗口失败: {exc}", flush=True)
        return FALLBACK_EXIT_CODE

    def _on_closing() -> bool:
        # 点击右上角 X 默认隐藏退居托盘，不杀进程；仅在主进程下发 QUIT 时真正关闭
        if not allow_close.is_set():
            try:
                win.hide()
            except Exception:
                pass
            return False
        return True

    def _on_shown() -> None:
        _apply_win32_window_polish(icon_path)
        print("WINDOW_READY", flush=True)

    def _on_loaded() -> None:
        _apply_win32_window_polish(icon_path)

    win.events.closing += _on_closing
    win.events.shown += _on_shown
    win.events.loaded += _on_loaded

    def _stdin_control_loop() -> None:
        """监听父进程控制指令（SHOW / HIDE / QUIT），父进程断开即自毁零残留。"""
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                line = ""
            if not line:
                # 管道 EOF：父进程已退出或终止，立即彻底销毁窗口进程
                allow_close.set()
                try:
                    win.destroy()
                except Exception:
                    pass
                threading.Timer(0.6, lambda: os._exit(0)).start()
                return

            cmd = line.strip().upper()
            if cmd == "SHOW":
                try:
                    win.show()
                    win.restore()
                    time.sleep(0.05)
                    _apply_win32_window_polish(icon_path)
                    _bring_window_to_front()
                except Exception:
                    pass
            elif cmd == "HIDE":
                try:
                    win.hide()
                except Exception:
                    pass
            elif cmd == "QUIT":
                allow_close.set()
                try:
                    win.destroy()
                except Exception:
                    pass
                threading.Timer(0.6, lambda: os._exit(0)).start()
                return

    ctrl_thread = threading.Thread(target=_stdin_control_loop, daemon=True, name="WindowControlLoop")
    ctrl_thread.start()

    try:
        # 优先使用 Windows 内置 Edge WebView2 内核（edgechromium）
        start_kwargs: dict[str, object] = {
            "gui": "edgechromium",
            "private_mode": False,
        }
        if icon_path and os.path.exists(icon_path):
            start_kwargs["icon"] = icon_path
        webview.start(**start_kwargs)
        return 0
    except Exception as exc:
        print(f"FALLBACK_BROWSER:Edge WebView2 初始化失败: {exc}", flush=True)
        return FALLBACK_EXIT_CODE


class DesktopWindowHost:
    """主进程侧的原生桌面窗口托管器（负责拉起、唤起、降级浏览器与彻底清理）。"""

    def __init__(self, url: str, icon_path: Path, auth_token: str = "") -> None:
        self._url = url.rstrip("/")
        self._auth_token = auth_token.strip()
        self._icon_path = icon_path
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._fallback_browser: bool = False
        self._closing: bool = False
        self._monitor_thread: Optional[threading.Thread] = None

    @property
    def is_fallback_browser(self) -> bool:
        return self._fallback_browser

    @property
    def child_pid(self) -> Optional[int]:
        """返回当前存活的原生窗口子进程 PID（供感知模块自屏蔽使用）。"""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return int(self._proc.pid)
            return None

    def _build_command(self, start_hidden: bool = False) -> list[str]:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "--window-only", "--url", self._url, "--icon", str(self._icon_path)]
        else:
            main_script = Path(__file__).resolve().parent / "main.py"
            cmd = [
                sys.executable,
                str(main_script),
                "--window-only",
                "--url",
                self._url,
                "--icon",
                str(self._icon_path),
            ]
        if start_hidden:
            cmd.append("--hidden")
        return cmd

    def start(self, start_hidden: bool = False) -> None:
        """启动独立的原生桌面主窗口子进程；若系统缺 WebView2 则自动降级为默认浏览器。"""
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            self._closing = False

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            child_env = dict(os.environ)
            if self._auth_token:
                child_env[AUTH_TOKEN_ENV_KEY] = self._auth_token
            try:
                self._proc = subprocess.Popen(
                    self._build_command(start_hidden=start_hidden),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=child_env,
                    creationflags=creationflags,
                )
            except Exception as exc:
                logger.warning("拉起原生窗口子进程失败，已自动降级为默认浏览器模式: %s", exc)
                self._fallback_browser = True
                if not start_hidden:
                    self._open_in_browser()
                return

            stderr_tail: deque[str] = deque(maxlen=40)
            stderr_thread = threading.Thread(
                target=self._drain_stderr,
                args=(self._proc, stderr_tail),
                daemon=True,
                name="WindowChildStderrDrain",
            )
            stderr_thread.start()

            self._monitor_thread = threading.Thread(
                target=self._monitor_child,
                args=(self._proc, stderr_tail, stderr_thread),
                daemon=True,
                name="WindowChildMonitor",
            )
            self._monitor_thread.start()

    @staticmethod
    def _drain_stderr(proc: subprocess.Popen[str], tail: deque[str]) -> None:
        """持续异步消费子进程 stderr，防止 Windows 4KB 管道缓冲区写满导致原生窗口死锁。"""
        try:
            if proc.stderr is not None:
                for line in proc.stderr:
                    cleaned = line.strip()
                    if cleaned:
                        tail.append(cleaned)
        except Exception:
            pass

    def _monitor_child(
        self,
        proc: subprocess.Popen[str],
        stderr_tail: deque[str],
        stderr_thread: threading.Thread,
    ) -> None:
        fallback_reason = ""
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    msg = line.strip()
                    if msg == "WINDOW_READY":
                        logger.info("原生桌面主窗口已就绪（点击右上角 X 将隐藏至系统托盘）")
                    elif msg.startswith("FALLBACK_BROWSER:"):
                        fallback_reason = msg.split(":", 1)[1].strip()
        except Exception:
            pass

        rc = proc.wait()
        stderr_thread.join(timeout=0.5)
        if self._closing:
            return

        if rc == FALLBACK_EXIT_CODE or fallback_reason or rc != 0:
            err_tail = " | ".join(stderr_tail)[-240:] if stderr_tail else ""
            reason = fallback_reason or err_tail or f"窗口进程退出码={rc}"
            logger.warning("原生桌面窗口不可用（可能缺少 Edge WebView2），已自动降级为默认浏览器：%s", reason)
            self._fallback_browser = True
            self._open_in_browser()

    def _open_in_browser(self) -> None:
        try:
            launch_url = f"{self._url}/?token={self._auth_token}" if self._auth_token else self._url
            webbrowser.open(launch_url)
        except Exception as exc:
            logger.error("打开默认浏览器失败: %s", exc)

    def show_window(self) -> None:
        """唤起并激活原生桌面主窗口（若处于浏览器兜底模式则打开浏览器）。"""
        if self._fallback_browser:
            self._open_in_browser()
            return

        with self._lock:
            proc = self._proc

        if proc is None or proc.poll() is not None:
            # 子进程若意外退出，自动尝试重新拉起或降级
            self.start(start_hidden=False)
            return

        try:
            if proc.stdin is not None:
                proc.stdin.write("SHOW\n")
                proc.stdin.flush()
        except Exception as exc:
            logger.warning("发送 SHOW 指令失败，切换为浏览器打开: %s", exc)
            self._open_in_browser()

    def close(self) -> None:
        """彻底关闭原生主窗口子进程，确保任务管理器零残留。"""
        with self._lock:
            self._closing = True
            proc = self._proc
            self._proc = None

        if proc is None:
            return

        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass

        try:
            proc.wait(timeout=1.8)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
