"""Windows 前台窗口感知、60秒真实操作轨迹环缓冲、键鼠节奏统计与低清截屏帧差模块。

严格遵守隐私铁律：
1. 绝不记录任何具体按键字符，仅统计敲键/删除/点击/滚轮/空闲的客观节奏。
2. 前台窗口一旦命中隐私熔断黑名单，立即跳过一切截屏、帧差与轨迹记录。
"""
from __future__ import annotations

import base64
import ctypes
import io
import logging
import os
import sys
import threading
import time
from collections import deque
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import mss
from PIL import Image, ImageChops, ImageStat
from pynput import keyboard, mouse

from config import IS_FROZEN, AppConfig

logger = logging.getLogger("DeskNarrator.watcher")

# Win32 常量与函数签名（64 位安全，免 pywin32 依赖）
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TRAJECTORY_WINDOW_SEC = 60.0
TRAJECTORY_MAX_ITEMS = 8

# 本程序自身控制台与浮窗标题特征（用于覆盖原生窗口、反驳框及浏览器兜底标签页的自屏蔽）
SELF_WINDOW_TITLE_MARKERS: tuple[str, ...] = (
    "desknarrator - 桌面旁白君",
    "desknarrator · 桌面旁白君控制台",
    "desknarrator · 访问受限",
    "desknarratorreply",
    "desknarratorsubtitle",
)

# 常见进程名友好别名（便于轨迹简洁可读）
PROCESS_FRIENDLY_NAMES: dict[str, str] = {
    "code.exe": "VS Code",
    "msedge.exe": "Edge",
    "chrome.exe": "Chrome",
    "firefox.exe": "Firefox",
    "explorer.exe": "资源管理器",
    "windowsterminal.exe": "终端",
    "cmd.exe": "命令提示符",
    "powershell.exe": "PowerShell",
    "wechat.exe": "微信",
    "weixin.exe": "微信",
    "qq.exe": "QQ",
    "feishu.exe": "飞书",
    "dingtalk.exe": "钉钉",
    "notepad.exe": "记事本",
    "winword.exe": "Word",
    "excel.exe": "Excel",
    "powerpnt.exe": "PowerPoint",
    "wps.exe": "WPS",
    "pycharm64.exe": "PyCharm",
    "idea64.exe": "IntelliJ IDEA",
    "cursor.exe": "Cursor",
    "steam.exe": "Steam",
}

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


@dataclass
class WindowInfo:
    """当前前台窗口信息。"""

    process_name: str
    window_title: str
    pid: int = 0


@dataclass
class TrajectoryNode:
    """单个前台停留站点的真实操作记录（绝不含隐私窗口与按键字符）。"""

    process_name: str
    window_title: str
    start_ts: float
    end_ts: Optional[float] = None
    key_count: int = 0
    delete_count: int = 0
    scroll_count: int = 0
    click_count: int = 0
    max_idle_sec: float = 0.0

    def display_label(self) -> str:
        app = PROCESS_FRIENDLY_NAMES.get(self.process_name.lower(), self.process_name)
        title = (self.window_title or "无标题").strip()
        if len(title) > 28:
            title = title[:27] + "…"
        return f"[{app} - {title}]"

    def duration_sec(self, now: float) -> int:
        end = self.end_ts if self.end_ts is not None else now
        return max(1, int(round(max(0.0, end - self.start_ts))))

    def action_tags(self) -> list[str]:
        tags: list[str] = []
        if self.key_count >= 10:
            tags.append(f"连续输入{self.key_count}次")
        if self.delete_count >= 5:
            tags.append(f"狂删{self.delete_count}次")
        if self.scroll_count >= 6:
            tags.append(f"连续滚轮{self.scroll_count}次")
        if self.click_count >= 6:
            tags.append(f"高频点击{self.click_count}次")
        if self.max_idle_sec >= 20.0:
            tags.append(f"静止发呆{int(self.max_idle_sec)}s")
        return tags

    def format_segment(self, now: float) -> str:
        dur = self.duration_sec(now)
        tags = self.action_tags()
        base = f"{self.display_label()} 停留{dur}s"
        if tags:
            return f"{base}（{'、'.join(tags)}）"
        return base


@dataclass
class WatchEvent:
    """单次轮询产出的感知事件。"""

    event_type: str  # SLACKING_CAUGHT / FRANTIC_DELETE / RAPID_SWITCH / LONG_IDLE / TYPING_SETTLED / WINDOW_SWITCH / SCENE_CHANGE / NONE
    window: WindowInfo
    privacy_blocked: bool = False
    slacking_match: Optional[str] = None
    frame_diff: float = 0.0
    idle_seconds: float = 0.0
    is_typing: bool = False
    detail: str = ""
    trajectory: str = ""
    frame_image: Optional[Image.Image] = None


def get_foreground_window_info() -> WindowInfo:
    """通过标准库 ctypes 获取 Windows 当前前台进程名与窗口标题。"""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return WindowInfo(process_name="unknown", window_title="")

    length = _user32.GetWindowTextLengthW(hwnd)
    window_title = ""
    if length > 0:
        title_buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, title_buf, length + 1)
        window_title = title_buf.value.strip()

    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process_name = "unknown"
    if pid.value:
        handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                buf_size = wintypes.DWORD(1024)
                path_buf = ctypes.create_unicode_buffer(buf_size.value)
                if _kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(buf_size)):
                    process_name = os.path.basename(path_buf.value)
            finally:
                _kernel32.CloseHandle(handle)

    return WindowInfo(
        process_name=process_name,
        window_title=window_title,
        pid=int(pid.value),
    )


def match_keyword(window: WindowInfo, keywords: list[str]) -> Optional[str]:
    """大小写不敏感地匹配进程名或窗口标题中的黑名单关键词。"""
    haystack = f"{window.process_name} {window.window_title}".lower()
    for kw in keywords:
        cleaned = kw.strip().lower()
        if cleaned and cleaned in haystack:
            return kw
    return None


def encode_image_to_jpeg_b64(img: Image.Image, max_side: int = 640, quality: int = 60) -> str:
    """将 PIL 图像等比缩放到长边不超过 max_side 像素，并编码为 JPEG Base64。"""
    work = img.convert("RGB")
    w, h = work.size
    longest = max(w, h)
    if longest > max_side:
        scale = max_side / float(longest)
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        work = work.resize(new_size, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    work.save(buf, format="JPEG", quality=quality, optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class DesktopWatcher:
    """桌面状态感知器：前台窗口 + 60秒真实轨迹环缓冲 + 键鼠节奏 + 轻量截屏帧差。"""

    def __init__(
        self,
        cfg: AppConfig,
        get_self_pids_fn: Optional[Callable[[], set[int]]] = None,
    ) -> None:
        self._cfg = cfg
        self._get_self_pids_fn = get_self_pids_fn
        self._self_exe_name: str = Path(sys.executable).name.lower() if IS_FROZEN else ""
        self._lock = threading.Lock()
        self._traj_lock = threading.Lock()

        now = time.monotonic()
        self._last_input_ts: float = now
        self._last_mouse_move_ts: float = 0.0
        self._last_key_ts: float = 0.0
        self._typing_burst_keys: int = 0
        self._typing_pending_settle: bool = False
        self._ctrl_pressed: bool = False

        # 本轮 poll 增量节奏计数器（纯数字计数，绝不保存任何按键内容）
        self._delta_keys: int = 0
        self._delta_deletes: int = 0
        self._delta_scrolls: int = 0
        self._delta_clicks: int = 0

        # 行为统计时间窗队列
        self._delete_timestamps: deque[float] = deque()
        self._switch_timestamps: deque[float] = deque()
        self._last_long_idle_trigger_ts: float = -1e9

        # 60 秒（最多 8 条）真实操作轨迹环缓冲
        self._history_nodes: deque[TrajectoryNode] = deque(maxlen=TRAJECTORY_MAX_ITEMS)
        self._current_node: Optional[TrajectoryNode] = None

        # 前台窗口与上一帧缩略灰度图
        self._last_window_sig: tuple[str, str] = ("", "")
        self._prev_thumb: Optional[Image.Image] = None
        self._last_capture_err_ts: float = -1e9

        self._kb_listener: Optional[keyboard.Listener] = None
        self._mouse_listener: Optional[mouse.Listener] = None

    def start(self) -> None:
        """启动后台键鼠节奏监听（严禁记录任何按键字符）。"""
        if self._kb_listener is None:
            self._kb_listener = keyboard.Listener(
                on_press=self._on_key_press,
                on_release=self._on_key_release,
            )
            self._kb_listener.daemon = True
            self._kb_listener.start()

        if self._mouse_listener is None:
            self._mouse_listener = mouse.Listener(
                on_move=self._on_mouse_move,
                on_click=self._on_mouse_click,
                on_scroll=self._on_mouse_scroll,
            )
            self._mouse_listener.daemon = True
            self._mouse_listener.start()

        logger.info("桌面键鼠节奏与 60 秒操作轨迹监测已启动（不记录任何按键内容）")

    def stop(self) -> None:
        """停止后台键鼠监听器。"""
        if self._kb_listener is not None:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
            self._kb_listener = None

        if self._mouse_listener is not None:
            try:
                self._mouse_listener.stop()
            except Exception:
                pass
            self._mouse_listener = None

    def set_self_pids_provider(self, provider: Callable[[], set[int]]) -> None:
        """注册返回本程序进程树 PID 集合的回调，用于精确识别并屏蔽自身控制台窗口。"""
        self._get_self_pids_fn = provider

    def is_self_window(self, window: Optional[WindowInfo] = None) -> bool:
        """判断当前前台窗口是否属于 DeskNarrator 自身控制台/浮窗（含浏览器兜底页）。"""
        win = window or get_foreground_window_info()

        # 1. 精确进程 PID 匹配（覆盖源码模式与打包态的主进程及原生窗口子进程）
        if win.pid:
            self_pids = {os.getpid()}
            if self._get_self_pids_fn is not None:
                try:
                    self_pids.update(self._get_self_pids_fn())
                except Exception:
                    pass
            if win.pid in self_pids:
                return True

        # 2. 打包态精确进程名匹配（如 DeskNarrator.exe）
        if self._self_exe_name and win.process_name.lower() == self._self_exe_name:
            return True

        # 3. 窗口标题特征匹配（覆盖默认浏览器兜底打开控制台标签页等场景）
        title_lower = (win.window_title or "").strip().lower()
        if title_lower and any(marker in title_lower for marker in SELF_WINDOW_TITLE_MARKERS):
            return True

        return False

    def is_privacy_window(self, window: Optional[WindowInfo] = None) -> tuple[bool, Optional[str]]:
        """检查当前前台窗口是否命中隐私熔断黑名单。"""
        win = window or get_foreground_window_info()
        hit = match_keyword(win, self._cfg.privacy_blacklist)
        return (hit is not None), hit

    def capture_primary_screen(self) -> Optional[Image.Image]:
        """抓取主屏画面为 PIL Image（调用前必须已完成隐私熔断检查）。"""
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(monitor)
                return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as exc:
            # 锁屏、UAC 弹窗或无交互会话下 Windows 会拒绝 BitBlt，按 60s 节流提示避免刷爆错误日志
            now = time.monotonic()
            if now - self._last_capture_err_ts >= 60.0:
                self._last_capture_err_ts = now
                logger.warning("主屏截屏暂时不可用（可能处于锁屏/UAC桌面）: %s", exc)
            return None

    def capture_safe_b64(self, cached_image: Optional[Image.Image] = None) -> Optional[str]:
        """二次隐私与自屏蔽校验后，将屏幕画面缩放并编码为 640px JPEG(60) Base64。"""
        win = get_foreground_window_info()
        blocked, _hit = self.is_privacy_window(win)
        if blocked:
            logger.info("命中隐私熔断，已跳过")
            return None
        if self.is_self_window(win):
            logger.info("当前前台为 DeskNarrator 控制台窗口，已自动跳过截屏（保护密钥与规则隐私）")
            return None

        img = cached_image if cached_image is not None else self.capture_primary_screen()
        if img is None:
            return None
        return encode_image_to_jpeg_b64(img, max_side=640, quality=60)

    def _prune_trajectory_locked(self, now: float) -> None:
        """清理超过 60 秒窗口的旧轨迹节点，并保证总条数不超过 8 条。"""
        cutoff = now - TRAJECTORY_WINDOW_SEC
        while self._history_nodes:
            oldest = self._history_nodes[0]
            end_ref = oldest.end_ts if oldest.end_ts is not None else now
            if end_ref < cutoff:
                self._history_nodes.popleft()
            else:
                break
        max_hist = TRAJECTORY_MAX_ITEMS - (1 if self._current_node is not None else 0)
        while len(self._history_nodes) > max_hist:
            self._history_nodes.popleft()

    def _update_trajectory(
        self,
        *,
        now: float,
        win: WindowInfo,
        privacy_blocked: bool,
        delta_keys: int,
        delta_deletes: int,
        delta_scrolls: int,
        delta_clicks: int,
        idle_seconds: float,
    ) -> None:
        """更新 60 秒真实操作轨迹环缓冲（隐私窗口绝不入轨）。"""
        with self._traj_lock:
            if privacy_blocked:
                # 切入隐私窗口时封存上一个非隐私站，隐私期不留任何记录
                if self._current_node is not None:
                    self._current_node.end_ts = now
                    self._history_nodes.append(self._current_node)
                    self._current_node = None
                self._prune_trajectory_locked(now)
                return

            sig = (win.process_name.lower(), win.window_title)
            if self._current_node is None:
                self._current_node = TrajectoryNode(
                    process_name=win.process_name,
                    window_title=win.window_title,
                    start_ts=now,
                )
            else:
                curr_sig = (self._current_node.process_name.lower(), self._current_node.window_title)
                if sig != curr_sig:
                    # 无论跨进程切换还是同进程切标签/切文件，均记录为新站点
                    self._current_node.end_ts = now
                    self._history_nodes.append(self._current_node)
                    self._current_node = TrajectoryNode(
                        process_name=win.process_name,
                        window_title=win.window_title,
                        start_ts=now,
                    )

            node = self._current_node
            node.key_count += delta_keys
            node.delete_count += delta_deletes
            node.scroll_count += delta_scrolls
            node.click_count += delta_clicks
            if idle_seconds > node.max_idle_sec:
                node.max_idle_sec = idle_seconds

            self._prune_trajectory_locked(now)

    def get_trajectory_summary(self, now: Optional[float] = None) -> str:
        """导出最近 60 秒（最多 8 条）的紧凑真实操作轨迹文本，喂给导演大脑做事实锚定。"""
        ts = time.monotonic() if now is None else now
        with self._traj_lock:
            self._prune_trajectory_locked(ts)
            nodes = list(self._history_nodes)
            if self._current_node is not None:
                nodes.append(self._current_node)
            if not nodes:
                return "（暂无最近 60 秒操作轨迹）"
            return " -> ".join(node.format_segment(ts) for node in nodes[-TRAJECTORY_MAX_ITEMS:])

    def get_trajectory_items(self, now: Optional[float] = None) -> list[dict[str, object]]:
        """导出结构化轨迹列表，供 Web 控制台可视化展示。"""
        ts = time.monotonic() if now is None else now
        with self._traj_lock:
            self._prune_trajectory_locked(ts)
            nodes = list(self._history_nodes)
            if self._current_node is not None:
                nodes.append(self._current_node)
            items: list[dict[str, object]] = []
            for idx, node in enumerate(nodes[-TRAJECTORY_MAX_ITEMS:]):
                items.append(
                    {
                        "label": node.display_label(),
                        "duration_sec": node.duration_sec(ts),
                        "actions": node.action_tags(),
                        "active": (idx == len(nodes[-TRAJECTORY_MAX_ITEMS:]) - 1 and node.end_ts is None),
                    }
                )
            return items

    def _clear_input_buffers(self) -> None:
        """进入隐私窗口或自身控制台时清空键鼠节奏计数，避免敏感期按键节奏泄漏到下一窗口。"""
        with self._lock:
            self._delete_timestamps.clear()
            self._typing_burst_keys = 0
            self._typing_pending_settle = False
            self._delta_keys = 0
            self._delta_deletes = 0
            self._delta_scrolls = 0
            self._delta_clicks = 0

    def poll(self, *, allow_screen_capture: bool = True) -> WatchEvent:
        """执行一次周期性桌面感知，更新真实轨迹并返回最高优先级事件。"""
        now = time.monotonic()
        win = get_foreground_window_info()

        # 0. 自身控制台窗口自屏蔽：严禁对含 API Key / 隐私规则的本程序窗口截屏、入轨或残留键鼠节奏
        if self.is_self_window(win):
            self._prev_thumb = None
            self._clear_input_buffers()
            self._update_trajectory(
                now=now,
                win=win,
                privacy_blocked=True,
                delta_keys=0,
                delta_deletes=0,
                delta_scrolls=0,
                delta_clicks=0,
                idle_seconds=0.0,
            )
            return WatchEvent(
                event_type="SELF_WINDOW",
                window=win,
                privacy_blocked=False,
                detail="当前位于 DeskNarrator 自身控制台窗口，已自动跳过截屏与入轨",
            )

        # 1. 隐私熔断最高优先级：命中后硬跳过，严禁截屏、帧差、轨迹记录与键鼠节奏残留
        privacy_hit = match_keyword(win, self._cfg.privacy_blacklist)
        if privacy_hit is not None:
            self._prev_thumb = None
            self._clear_input_buffers()
            self._update_trajectory(
                now=now,
                win=win,
                privacy_blocked=True,
                delta_keys=0,
                delta_deletes=0,
                delta_scrolls=0,
                delta_clicks=0,
                idle_seconds=0.0,
            )
            return WatchEvent(
                event_type="PRIVACY_BLOCKED",
                window=win,
                privacy_blocked=True,
                detail="命中隐私熔断，已跳过",
            )

        # 原子抽取自上次 poll 以来的安全节奏增量计数
        with self._lock:
            delta_keys = self._delta_keys
            delta_deletes = self._delta_deletes
            delta_scrolls = self._delta_scrolls
            delta_clicks = self._delta_clicks
            self._delta_keys = 0
            self._delta_deletes = 0
            self._delta_scrolls = 0
            self._delta_clicks = 0

            while self._delete_timestamps and now - self._delete_timestamps[0] > 5.0:
                self._delete_timestamps.popleft()
            frantic_delete_count = len(self._delete_timestamps)
            frantic_delete_triggered = frantic_delete_count > 8
            if frantic_delete_triggered:
                self._delete_timestamps.clear()

            idle_seconds = max(0.0, now - self._last_input_ts)
            since_last_key = now - self._last_key_ts if self._last_key_ts > 0 else 9999.0
            is_typing = since_last_key < self._cfg.typing_settle_sec

            typing_settled = False
            if (
                self._typing_pending_settle
                and self._typing_burst_keys >= 4
                and since_last_key >= self._cfg.typing_settle_sec
            ):
                typing_settled = True
                self._typing_pending_settle = False
                self._typing_burst_keys = 0

        # 2. 更新非隐私 60 秒真实操作轨迹
        self._update_trajectory(
            now=now,
            win=win,
            privacy_blocked=False,
            delta_keys=delta_keys,
            delta_deletes=delta_deletes,
            delta_scrolls=delta_scrolls,
            delta_clicks=delta_clicks,
            idle_seconds=idle_seconds,
        )
        trajectory_text = self.get_trajectory_summary(now)

        # 3. 检查窗口/标签页切换与 15 秒高频切窗（RAPID_SWITCH）
        sig = (win.process_name.lower(), win.window_title)
        window_changed = bool(self._last_window_sig[0]) and sig != self._last_window_sig
        self._last_window_sig = sig

        rapid_switch_triggered = False
        if window_changed:
            self._switch_timestamps.append(now)
            while self._switch_timestamps and now - self._switch_timestamps[0] > 15.0:
                self._switch_timestamps.popleft()
            if len(self._switch_timestamps) > 4:
                rapid_switch_triggered = True
                self._switch_timestamps.clear()

        long_idle_triggered = (
            idle_seconds >= self._cfg.long_idle_sec
            and (now - self._last_long_idle_trigger_ts) >= self._cfg.long_idle_sec
        )
        if long_idle_triggered:
            self._last_long_idle_trigger_ts = now

        # 4. 摸鱼黑名单检查
        slacking_hit = match_keyword(win, self._cfg.slacking_blacklist)

        # 5. 仅在非暂停、已配置视觉模型且非隐私窗口时执行轻量截屏与帧差计算（已裁掉底部 18% 字幕区）
        if allow_screen_capture:
            frame_img = self.capture_primary_screen()
            frame_diff = self._compute_frame_diff(frame_img) if frame_img is not None else 0.0
        else:
            self._prev_thumb = None
            frame_img = None
            frame_diff = 0.0

        # 6. 按优先级决出本次感知事件
        if slacking_hit is not None:
            return WatchEvent(
                event_type="SLACKING_CAUGHT",
                window=win,
                slacking_match=slacking_hit,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=is_typing,
                detail=f"命中摸鱼黑名单: {slacking_hit}",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if frantic_delete_triggered:
            return WatchEvent(
                event_type="FRANTIC_DELETE",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=False,
                detail=f"5秒内连续删除/撤销 {frantic_delete_count} 次",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if rapid_switch_triggered:
            return WatchEvent(
                event_type="RAPID_SWITCH",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=is_typing,
                detail="15秒内频繁切换窗口/标签页超过4次",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if long_idle_triggered:
            return WatchEvent(
                event_type="LONG_IDLE",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=False,
                detail=f"键鼠静止已达 {int(idle_seconds)} 秒",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if typing_settled:
            return WatchEvent(
                event_type="TYPING_SETTLED",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=False,
                detail="连续打字后停顿安定",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if window_changed:
            return WatchEvent(
                event_type="WINDOW_SWITCH",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=is_typing,
                detail="切换窗口或标签页",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        if frame_diff >= self._cfg.frame_diff_threshold:
            return WatchEvent(
                event_type="SCENE_CHANGE",
                window=win,
                frame_diff=frame_diff,
                idle_seconds=idle_seconds,
                is_typing=is_typing,
                detail=f"屏幕画面显著变化 (帧差={frame_diff:.2f})",
                trajectory=trajectory_text,
                frame_image=frame_img,
            )

        return WatchEvent(
            event_type="NONE",
            window=win,
            frame_diff=frame_diff,
            idle_seconds=idle_seconds,
            is_typing=is_typing,
            trajectory=trajectory_text,
            frame_image=None,
        )

    def _compute_frame_diff(self, img: Image.Image) -> float:
        """计算当前画面与上一帧的轻量灰度平均像素差（自动裁掉底部 18% 字幕区，防自激误报）。"""
        w, h = img.size
        crop_h = max(1, int(h * 0.82))
        cropped = img.crop((0, 0, w, crop_h))
        thumb = cropped.convert("L").resize((64, 30), Image.Resampling.BILINEAR)
        if self._prev_thumb is None:
            self._prev_thumb = thumb
            return 0.0

        diff_img = ImageChops.difference(self._prev_thumb, thumb)
        mean_diff = ImageStat.Stat(diff_img).mean[0] / 255.0
        self._prev_thumb = thumb
        return float(mean_diff)

    # ----- pynput 键鼠节奏回调（绝不记录按键内容） -----

    def _on_key_press(self, key: object) -> None:
        now = time.monotonic()
        with self._lock:
            self._last_input_ts = now
            self._last_key_ts = now
            self._typing_burst_keys += 1
            self._typing_pending_settle = True
            self._delta_keys += 1

            if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
                self._ctrl_pressed = True
                return

            is_backspace = key == keyboard.Key.backspace
            is_ctrl_z = False
            if self._ctrl_pressed:
                vk = getattr(key, "vk", None)
                ch = getattr(key, "char", None)
                if vk == 0x5A or ch == "\x1a":
                    is_ctrl_z = True

            if is_backspace or is_ctrl_z:
                self._delete_timestamps.append(now)
                self._delta_deletes += 1

    def _on_key_release(self, key: object) -> None:
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            with self._lock:
                self._ctrl_pressed = False

    def _on_mouse_move(self, _x: int, _y: int) -> None:
        now = time.monotonic()
        if now - self._last_mouse_move_ts < 0.25:
            return
        self._last_mouse_move_ts = now
        with self._lock:
            self._last_input_ts = now

    def _on_mouse_click(self, _x: int, _y: int, _button: object, pressed: bool) -> None:
        if not pressed:
            return
        now = time.monotonic()
        with self._lock:
            self._last_input_ts = now
            self._delta_clicks += 1

    def _on_mouse_scroll(self, _x: int, _y: int, _dx: int, _dy: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._last_input_ts = now
            self._delta_scrolls += 1
