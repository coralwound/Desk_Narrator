"""电影字幕浮窗与极简暗黑文字反驳输入框模块（主线程 tkinter）。

特性：
1. 字幕条：Win32 DPI 感知、精确底部居中、零左上角闪烁、鼠标穿透且绝不抢焦点。
2. 反驳输入框（Ctrl+Alt+R）：仅弹出时获取输入焦点，按 Enter 发送或 Esc 取消后立刻隐藏并归还原窗口焦点。
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
import tkinter as tk
from ctypes import wintypes
from typing import Callable, Optional

from config import APP_ICON_PATH

logger = logging.getLogger("DeskNarrator.overlay")

# Win32 窗口样式与定位常量
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

# 不同情绪对应的左侧细色条颜色（保持黑底白字电影字幕基调）
MOOD_ACCENT_COLORS: dict[str, str] = {
    "sarcastic": "#F5C451",    # 暖金：阴阳怪气冷幽默
    "exasperated": "#FB7185",  # 警示红粉：被逼疯的崩溃感
    "dramatic": "#C084FC",     # 电影紫：戏剧化夸张渲染
    "smug": "#34D399",         # 翡翠绿：居高临下得意补刀
    "system": "#38BDF8",       # 冰蓝：快捷键系统提示
}

_user32 = ctypes.windll.user32
_GetWindowLongPtrW = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
_SetWindowLongPtrW = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
_GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWindowLongPtrW.restype = ctypes.c_ssize_t
_SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL
_kernel32 = ctypes.windll.kernel32
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL


def _enable_dpi_awareness() -> None:
    """启用 Windows DPI 感知，修复 125%/150% 缩放下字幕坐标偏移问题。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        _user32.SetProcessDPIAware()
    except Exception:
        pass


class SubtitleOverlay:
    """线程安全的底部透明字幕条 + 极简暗黑反驳输入框（必须在主线程运行 run()）。"""

    def __init__(self, hide_delay_sec: float = 1.5, subtitle_enabled: bool = True) -> None:
        _enable_dpi_awareness()

        self._default_hide_delay = hide_delay_sec
        self._subtitle_enabled = subtitle_enabled
        self._cmd_queue: queue.Queue[tuple[str, tuple[object, ...]]] = queue.Queue()
        self._seq_lock = threading.Lock()
        self._latest_seq: int = 0
        self._active_seq: int = 0
        self._hide_after_id: Optional[str] = None
        self._hwnd: int = 0

        # ----- 1. 电影字幕主浮窗（绝不抢焦点） -----
        self._root = tk.Tk()
        self._root.withdraw()
        self._root.title("DeskNarratorSubtitle")
        if APP_ICON_PATH.exists():
            try:
                self._root.iconbitmap(default=str(APP_ICON_PATH))
            except Exception:
                pass
        self._root.overrideredirect(True)
        self._root.attributes("-topmost", True)
        self._root.attributes("-alpha", 0.85)
        self._root.configure(bg="#111111")

        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        wrap_px = max(460, int(screen_w * 0.56))

        self._container = tk.Frame(self._root, bg="#111111", bd=0, highlightthickness=0)
        self._container.pack(fill=tk.BOTH, expand=True)

        self._accent = tk.Frame(self._container, bg="#F5C451", width=4)
        self._accent.pack(side=tk.LEFT, fill=tk.Y)

        self._label = tk.Label(
            self._container,
            text="",
            fg="#F8FAFC",
            bg="#111111",
            font=("Microsoft YaHei UI", 16, "bold"),
            justify=tk.CENTER,
            wraplength=wrap_px,
            padx=24,
            pady=12,
        )
        self._label.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._root.geometry(f"1x1+{screen_w // 2}+{max(40, screen_h - 100)}")
        self._root.update_idletasks()
        self._apply_win32_overlay_styles()

        # ----- 2. 极简暗黑文字反驳输入框（Ctrl+Alt+R 按需弹出） -----
        self._reply_win: Optional[tk.Toplevel] = None
        self._reply_entry: Optional[tk.Entry] = None
        self._reply_hint_label: Optional[tk.Label] = None
        self._reply_prev_hwnd: int = 0
        self._reply_on_submit: Optional[Callable[[str], None]] = None
        self._reply_on_cancel: Optional[Callable[[], None]] = None
        self._reply_open: bool = False
        self._reply_opened_at: float = 0.0
        self._reply_focus_check_id: Optional[str] = None
        self._init_reply_window()

    def _init_reply_window(self) -> None:
        """初始化隐藏状态的 Linear 暗黑风文字反驳输入框。"""
        win = tk.Toplevel(self._root)
        win.withdraw()
        win.title("DeskNarratorReply")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.96)
        win.configure(bg="#272A34")  # 1px 细外边框色

        inner = tk.Frame(win, bg="#111318", padx=16, pady=12)
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

        header = tk.Frame(inner, bg="#111318")
        header.pack(fill=tk.X, pady=(0, 8))

        tk.Label(
            header,
            text="反驳旁白",
            fg="#ECEEF2",
            bg="#111318",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        self._reply_hint_label = tk.Label(
            header,
            text="Enter 发送  ·  Esc 取消",
            fg="#7E8594",
            bg="#111318",
            font=("Microsoft YaHei UI", 9),
        )
        self._reply_hint_label.pack(side=tk.RIGHT)

        entry = tk.Entry(
            inner,
            bg="#181B22",
            fg="#F4F6FA",
            insertbackground="#5E6AD2",
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground="#2A2F3B",
            highlightcolor="#5E6AD2",
            font=("Microsoft YaHei UI", 12),
            width=42,
        )
        entry.pack(fill=tk.X, ipady=7)
        entry.bind("<Return>", self._on_reply_return)
        entry.bind("<Escape>", self._on_reply_escape)
        win.bind("<Escape>", self._on_reply_escape)
        win.bind("<FocusOut>", self._on_reply_focus_out)

        self._reply_win = win
        self._reply_entry = entry

    def _apply_win32_overlay_styles(self) -> None:
        """为字幕浮窗注入鼠标穿透、置顶不抢焦点与隐藏任务栏样式。"""
        try:
            raw_id = self._root.winfo_id()
            parent = _user32.GetParent(raw_id)
            self._hwnd = int(parent if parent else raw_id)
            style = _GetWindowLongPtrW(self._hwnd, GWL_EXSTYLE)
            new_style = (
                style
                | WS_EX_LAYERED
                | WS_EX_TRANSPARENT
                | WS_EX_TOOLWINDOW
                | WS_EX_NOACTIVATE
            )
            _SetWindowLongPtrW(self._hwnd, GWL_EXSTYLE, new_style)
        except Exception as exc:
            logger.warning("应用 Windows 鼠标穿透样式失败: %s", exc)

    # ----- 供外部后台线程安全调用的接口 -----

    def _next_seq(self) -> int:
        with self._seq_lock:
            self._latest_seq += 1
            return self._latest_seq

    def set_subtitle_enabled(self, enabled: bool) -> None:
        """热更新字幕显示开关。"""
        self._cmd_queue.put(("set_enabled", (bool(enabled),)))

    def show_subtitle(self, text: str, mood: str = "sarcastic") -> int:
        """立即显示非空字幕并取消待执行的自动隐藏计时，返回本条字幕代际序号（防旧线程误藏）。"""
        clean = (text or "").strip()
        if not clean:
            return 0
        seq = self._next_seq()
        self._cmd_queue.put(("show", (clean, mood, seq)))
        return seq

    def schedule_hide(self, delay_sec: Optional[float] = None, *, expected_seq: Optional[int] = None) -> None:
        """在语音播完后延迟指定秒数（默认 1.5 秒）自动隐藏字幕；提供 expected_seq 时仅隐藏对应代际字幕。"""
        delay = self._default_hide_delay if delay_sec is None else delay_sec
        self._cmd_queue.put(("schedule_hide", (delay, expected_seq)))

    def show_toast(self, text: str, duration_sec: float = 2.0) -> int:
        """短时展示一条非空系统状态提示。"""
        clean = (text or "").strip()
        if not clean:
            return 0
        seq = self._next_seq()
        self._cmd_queue.put(("toast", (clean, duration_sec, seq)))
        return seq

    def open_reply_box(
        self,
        on_submit: Callable[[str], None],
        on_cancel: Optional[Callable[[], None]] = None,
    ) -> None:
        """在屏幕底部居中弹出极简暗黑文字反驳输入框（仅此时获取输入焦点）。"""
        self._cmd_queue.put(("open_reply", (on_submit, on_cancel)))

    def stop(self) -> None:
        """通知主线程优雅退出 Tkinter 事件循环。"""
        self._cmd_queue.put(("quit", ()))

    def run(self) -> None:
        """在主线程启动事件循环。"""
        self._root.after(50, self._poll_commands)
        self._root.mainloop()

    # ----- 仅在主线程执行的内部操作 -----

    def _poll_commands(self) -> None:
        try:
            while True:
                cmd, args = self._cmd_queue.get_nowait()
                if cmd == "set_enabled":
                    self._subtitle_enabled = bool(args[0])
                    if not self._subtitle_enabled:
                        self._hide_window()
                elif cmd == "show":
                    seq = int(args[2])
                    self._active_seq = seq
                    if self._subtitle_enabled:
                        self._do_show(str(args[0]), str(args[1]))
                elif cmd == "schedule_hide":
                    expected_seq = args[1]
                    if expected_seq is None or int(expected_seq) == self._active_seq:
                        self._do_schedule_hide(float(args[0]))
                elif cmd == "toast":
                    seq = int(args[2])
                    self._active_seq = seq
                    self._do_show(str(args[0]), "system")
                    self._do_schedule_hide(float(args[1]))
                elif cmd == "open_reply":
                    self._do_open_reply(args[0], args[1])  # type: ignore[arg-type]
                elif cmd == "quit":
                    self._cancel_hide_timer()
                    if self._reply_win is not None:
                        try:
                            self._reply_win.destroy()
                        except Exception:
                            pass
                    self._root.destroy()
                    return
        except queue.Empty:
            pass
        self._root.after(50, self._poll_commands)

    def _cancel_hide_timer(self) -> None:
        if self._hide_after_id is not None:
            try:
                self._root.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None

    def _do_show(self, text: str, mood: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return

        self._cancel_hide_timer()
        self._root.withdraw()

        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        wrap_px = max(460, int(screen_w * 0.56))

        accent_color = MOOD_ACCENT_COLORS.get(mood, MOOD_ACCENT_COLORS["sarcastic"])
        self._accent.configure(bg=accent_color)
        self._label.configure(text=clean, wraplength=wrap_px)

        self._root.update_idletasks()
        win_w = max(120, self._root.winfo_reqwidth())
        win_h = max(48, self._root.winfo_reqheight())

        pos_x = max(20, (screen_w - win_w) // 2)
        bottom_margin = max(84, int(screen_h * 0.08))
        pos_y = max(40, screen_h - win_h - bottom_margin)

        self._root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self._root.update_idletasks()
        self._root.deiconify()
        self._apply_win32_overlay_styles()

        if self._hwnd:
            _user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                pos_x,
                pos_y,
                win_w,
                win_h,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        else:
            self._root.attributes("-topmost", True)

    def _do_schedule_hide(self, delay_sec: float) -> None:
        self._cancel_hide_timer()
        delay_ms = max(100, int(delay_sec * 1000))
        self._hide_after_id = self._root.after(delay_ms, self._hide_window)

    def _hide_window(self) -> None:
        self._hide_after_id = None
        self._root.withdraw()

    # ----- 反驳输入框内部逻辑（仅在主线程执行） -----

    def _do_open_reply(
        self,
        on_submit: Callable[[str], None],
        on_cancel: Optional[Callable[[], None]],
    ) -> None:
        if self._reply_win is None or self._reply_entry is None:
            return
        if self._reply_open:
            self._reply_entry.focus_force()
            return

        # 记住当前前台窗口句柄，关闭后归还焦点
        try:
            self._reply_prev_hwnd = int(_user32.GetForegroundWindow() or 0)
        except Exception:
            self._reply_prev_hwnd = 0

        self._reply_on_submit = on_submit
        self._reply_on_cancel = on_cancel
        self._reply_open = True
        self._reply_opened_at = time.monotonic()

        self._reply_entry.delete(0, tk.END)
        self._reply_win.withdraw()
        self._reply_win.update_idletasks()

        screen_w = self._root.winfo_screenwidth()
        screen_h = self._root.winfo_screenheight()
        win_w = max(500, self._reply_win.winfo_reqwidth())
        win_h = max(84, self._reply_win.winfo_reqheight())
        pos_x = max(20, (screen_w - win_w) // 2)
        pos_y = max(40, screen_h - win_h - max(150, int(screen_h * 0.14)))

        self._reply_win.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self._reply_win.update_idletasks()
        self._reply_win.deiconify()
        self._reply_win.lift()
        self._reply_win.attributes("-topmost", True)

        # 使用 AttachThreadInput 跨线程可靠激活反驳输入框焦点（解决 Win10/11 前台锁定限制）
        attached = False
        fg_tid = 0
        cur_tid = 0
        try:
            raw_id = self._reply_win.winfo_id()
            parent = _user32.GetParent(raw_id)
            hwnd = int(parent if parent else raw_id)
            if self._reply_prev_hwnd:
                fg_tid = int(_user32.GetWindowThreadProcessId(self._reply_prev_hwnd, None))
                cur_tid = int(_kernel32.GetCurrentThreadId())
                if fg_tid and cur_tid and fg_tid != cur_tid:
                    attached = bool(_user32.AttachThreadInput(fg_tid, cur_tid, True))
            if hwnd:
                _user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        finally:
            if attached and fg_tid and cur_tid:
                try:
                    _user32.AttachThreadInput(fg_tid, cur_tid, False)
                except Exception:
                    pass
        self._reply_entry.focus_force()

    def _on_reply_focus_out(self, _event: object = None) -> None:
        """点击其他窗口导致反驳框失焦时自动收起，防止置顶输入框常驻挡屏。"""
        if not self._reply_open or self._reply_win is None:
            return
        if (time.monotonic() - self._reply_opened_at) < 0.25:
            return
        if self._reply_focus_check_id is not None:
            try:
                self._root.after_cancel(self._reply_focus_check_id)
            except Exception:
                pass
        self._reply_focus_check_id = self._root.after(80, self._check_reply_still_focused)

    def _check_reply_still_focused(self) -> None:
        self._reply_focus_check_id = None
        if not self._reply_open or self._reply_win is None:
            return
        focused = self._reply_win.focus_get()
        if focused is None:
            cb_cancel = self._reply_on_cancel
            self._close_reply_box(restore_prev_focus=False)
            if cb_cancel:
                cb_cancel()

    def _close_reply_box(self, *, restore_prev_focus: bool = True) -> None:
        self._reply_open = False
        if self._reply_focus_check_id is not None:
            try:
                self._root.after_cancel(self._reply_focus_check_id)
            except Exception:
                pass
            self._reply_focus_check_id = None
        if self._reply_win is not None:
            self._reply_win.withdraw()
        # 仅在 Enter/Esc 主动关闭时归还焦点，点击外部切窗失焦时尊重用户新点中的窗口
        if restore_prev_focus and self._reply_prev_hwnd:
            try:
                _user32.SetForegroundWindow(self._reply_prev_hwnd)
            except Exception:
                pass
        self._reply_prev_hwnd = 0

    def _on_reply_return(self, _event: object = None) -> str:
        text = self._reply_entry.get().strip() if self._reply_entry is not None else ""
        cb_submit = self._reply_on_submit
        cb_cancel = self._reply_on_cancel
        self._close_reply_box()
        if text and cb_submit:
            cb_submit(text)
        elif cb_cancel:
            cb_cancel()
        return "break"

    def _on_reply_escape(self, _event: object = None) -> str:
        cb_cancel = self._reply_on_cancel
        self._close_reply_box()
        if cb_cancel:
            cb_cancel()
        return "break"
