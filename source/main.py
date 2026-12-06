"""DeskNarrator（桌面旁白君）v0.3 主入口。

支持：
1. 同可执行文件双角色分发（--window-only 轻量子进程独占 pywebview STA 主线程，与主进程 tkinter 零冲突）。
2. Windows 命名互斥锁防多开 + 无黑框致命报错弹窗（MessageBoxW）+ 内置 certifi 根证书。
3. 串联 60 秒真实轨迹感知、注意力门控、事实锚定导演大脑、多引擎语音、透明字幕与反驳框、
   系统托盘、FastAPI 控制台与 pywebview 原生桌面主窗口。
"""
from __future__ import annotations

import ctypes
import logging
import os
import signal
import socket
import sys
import threading
import time
import traceback
from ctypes import wintypes
from typing import Any, Optional

# 1. 最优先拦截 --window-only 轻量子进程，完全跳过重型业务模块导入
if "--window-only" in sys.argv:
    _url = ""
    _icon = ""
    _hidden = "--hidden" in sys.argv
    for _i, _arg in enumerate(sys.argv):
        if _arg == "--url" and _i + 1 < len(sys.argv):
            _url = sys.argv[_i + 1]
        elif _arg == "--icon" and _i + 1 < len(sys.argv):
            _icon = sys.argv[_i + 1]
    from app_window import run_window_process

    raise SystemExit(run_window_process(_url, _icon, start_hidden=_hidden))

# 2. 兼容无控制台打包态（--noconsole / pythonw）：防止 stdout/stderr 为 None 导致异常
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

# 3. 提前配置内置 SSL 根证书与 Windows AppUserModelID
from config import (
    APP_ICON_PATH,
    CONFIG_PATH,
    IS_FROZEN,
    LATEST_ERROR_LOG,
    LOGS_DIR,
    PERSONAS,
    TEMP_AUDIO_DIR,
    AppConfig,
    configure_ssl_certs,
    load_or_create_config,
    setup_logging,
)
from version import APP_VERSION

configure_ssl_certs()

MUTEX_NAME = "Local\\DeskNarrator_SingleInstance_Mutex_v1"
ERROR_ALREADY_EXISTS = 183
MB_OK = 0x00000000
MB_ICONERROR = 0x00000010
MB_ICONINFORMATION = 0x00000040


def _show_message_box(title: str, message: str, icon_flag: int = MB_ICONINFORMATION) -> None:
    """调用 Win32 原生 MessageBoxW 弹窗提示（无黑框模式下绝不静默闪退）。"""
    try:
        ctypes.windll.user32.MessageBoxW(None, message, title, MB_OK | icon_flag)
    except Exception:
        pass


def _write_fatal_log(title: str, detail: str) -> None:
    """在任何初始化阶段确保致命错误落盘到 APP_DIR/logs/latest_error.txt。"""
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(LATEST_ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"{stamp} [FATAL] {title}\n{detail}\n")
    except Exception:
        pass


def _acquire_single_instance_mutex() -> Optional[int]:
    """创建 Windows 命名互斥量防多开；若已在运行则返回 None。"""
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            return 0
        if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:
        return 0


def _release_mutex(handle: Optional[int]) -> None:
    if handle:
        try:
            ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
        except Exception:
            pass


def _cleanup_stale_temp_audio() -> None:
    """启动/退出时清理 APP_DIR/logs/_tmp_audio 中的残留临时音频，保持目录洁净。"""
    try:
        if TEMP_AUDIO_DIR.exists():
            for p in TEMP_AUDIO_DIR.glob("desknarrator_*"):
                try:
                    p.unlink()
                except OSError:
                    pass
    except Exception:
        pass


def _wait_local_port_ready(url: str, timeout_sec: float = 3.5) -> None:
    """等待本地 FastAPI 端口就绪，防止主窗口刚打开瞬间闪现连接失败。"""
    try:
        host_port = url.replace("http://", "").replace("https://", "").split("/")[0]
        host, port_str = host_port.split(":")
        port = int(port_str)
    except Exception:
        time.sleep(0.3)
        return

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.15):
                return
        except OSError:
            time.sleep(0.06)


logger = logging.getLogger("DeskNarrator.main")


def _install_global_excepthooks() -> None:
    """捕获主线程与子线程未处理异常，统一写入 logs/latest_error.txt 并在打包态弹窗可见。"""

    def _handle_main_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.error("主线程发生未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        _write_fatal_log("主线程未捕获异常", tb_text)
        if IS_FROZEN:
            _show_message_box(
                "DeskNarrator 启动或运行异常",
                f"程序遇到异常：\n{exc_type.__name__}: {exc_value}\n\n详细日志已保存至：\n{LATEST_ERROR_LOG}",
                MB_ICONERROR,
            )

    def _handle_thread_exception(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is KeyboardInterrupt:
            return
        logger.error(
            "后台线程 '%s' 发生未捕获异常",
            args.thread.name if args.thread else "unknown",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _handle_main_exception
    threading.excepthook = _handle_thread_exception


class DeskNarratorApp:
    """桌面旁白君 v0.3 主控协调器。"""

    def __init__(self, cfg: AppConfig, log_buffer: Any) -> None:
        from app_window import DesktopWindowHost
        from attention import AttentionGate
        from narrator import NarratorBrain
        from overlay import SubtitleOverlay
        from reply import ReplyManager
        from speaker import SpeechPlayer
        from tray import SystemTray
        from watcher import DesktopWatcher
        from web_panel import WebPanelServer

        self._cfg = cfg
        self._log_buffer = log_buffer

        self._watcher = DesktopWatcher(cfg)
        self._gate = AttentionGate(cfg, history_size=5)
        self._brain = NarratorBrain(cfg)
        self._speaker = SpeechPlayer(cfg)
        self._overlay = SubtitleOverlay(
            hide_delay_sec=cfg.subtitle_hide_delay_sec,
            subtitle_enabled=cfg.subtitle_enabled,
        )

        self._state_lock = threading.Lock()
        self._muted: bool = False
        self._in_privacy_window: bool = False
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._force_trigger_event = threading.Event()

        self._reply = ReplyManager(
            cfg=cfg,
            watcher=self._watcher,
            gate=self._gate,
            brain=self._brain,
            speaker=self._speaker,
            overlay=self._overlay,
            is_muted_fn=self.is_paused,
            # DeskNarrator.reply 的 logger.info 已直通 RealtimeLogBuffer，无需重复 push_custom
            on_log_event=None,
        )

        self._web_panel = WebPanelServer(
            cfg=cfg,
            log_buffer=log_buffer,
            is_paused_fn=self.is_paused,
            get_trajectory_fn=self._get_trajectory_bundle,
            on_force_narrate=self._on_force_narrate,
            on_toggle_pause=self._toggle_pause_and_return,
            on_submit_reply=self._reply.submit_reply,
            on_apply_config=self.apply_config_patch,
            on_personas_changed=self._on_personas_changed,
            on_exit=self.shutdown,
        )

        self._window_host = DesktopWindowHost(
            url=self._web_panel.url,
            icon_path=APP_ICON_PATH,
            auth_token=self._web_panel.auth_token,
        )
        # 注入自身进程树 PID 集合，避免把含 API Key / 隐私词表的控制台截屏上传给云端模型
        self._watcher.set_self_pids_provider(self._get_self_pids)

        self._tray = SystemTray(
            cfg=cfg,
            on_open_window=self._window_host.show_window,
            is_paused_fn=self.is_paused,
            on_force_narrate=self._on_force_narrate,
            on_open_reply=self._on_open_reply,
            on_toggle_pause=self._on_toggle_mute,
            on_select_persona=self._on_tray_select_persona,
            on_select_tts_engine=self._on_tray_select_tts,
            on_exit=self.shutdown,
        )

        self._hotkeys: Any = None
        self._loop_thread: Optional[threading.Thread] = None

    def is_paused(self) -> bool:
        with self._state_lock:
            return self._muted

    def _get_self_pids(self) -> set[int]:
        """返回本程序主进程与原生窗口子进程的 PID 集合，供自屏蔽模块使用。"""
        pids = {os.getpid()}
        child_pid = self._window_host.child_pid
        if child_pid:
            pids.add(child_pid)
        return pids

    def _get_trajectory_bundle(self) -> tuple[str, list[dict[str, object]]]:
        now = time.monotonic()
        return (
            self._watcher.get_trajectory_summary(now),
            self._watcher.get_trajectory_items(now),
        )

    def _on_reply_log_event(self, kind: str, tag: str, content: str) -> None:
        self._log_buffer.push_custom("reply", "INFO", f"[{tag}] {content}")

    def apply_config_patch(self, patch: dict[str, Any]) -> None:
        """热更新配置并立即同步到字幕、托盘等运行时组件，无需重启。"""
        self._cfg.apply_patch(patch, CONFIG_PATH)
        if any(k in patch for k in ("active_provider", "providers", "tts")):
            # 用户修复 AI Key 或切换语音引擎后立即清零异常退避，恢复正常触发
            self._gate.reset_failure_backoff()
        self._overlay.set_subtitle_enabled(self._cfg.subtitle_enabled)
        self._tray.refresh()
        provider = self._cfg.get_active_provider()
        logger.info(
            "配置已热更新：人设=%s | 服务商=%s/%s | 语音=%s | 字幕=%s",
            self._cfg.get_persona()["name"],
            provider.provider_id,
            provider.model,
            self._cfg.get_active_tts_engine(),
            "开" if self._cfg.subtitle_enabled else "关",
        )

    def _on_personas_changed(self) -> None:
        """自定义人设增删改后立即热刷新系统托盘与当前生效人设日志。"""
        self._tray.refresh()
        persona = self._cfg.get_persona()
        logger.info("人设列表已热更新，当前生效人设：%s（%s）", persona["name"], persona["id"])

    def _on_tray_select_persona(self, persona_key: str) -> None:
        if self._cfg.has_persona(persona_key):
            self.apply_config_patch({"persona": persona_key})
            persona = self._cfg.get_persona(persona_key)
            self._overlay.show_toast(
                f"【桌面旁白君】已切换人设：{persona['name']}",
                duration_sec=2.0,
            )

    def _on_tray_select_tts(self, engine_id: str) -> None:
        self.apply_config_patch({"tts": {"active_engine": engine_id}})
        self._overlay.show_toast(f"【桌面旁白君】已切换语音引擎：{engine_id}", duration_sec=2.0)

    def start(self, start_hidden: bool = False) -> None:
        """启动感知器、Web 服务、原生桌面主窗口、系统托盘、热键与主线程字幕浮窗。"""
        self._watcher.start()
        self._web_panel.start()
        _wait_local_port_ready(self._web_panel.url, timeout_sec=3.5)

        self._tray.start()
        self._window_host.start(start_hidden=start_hidden)
        self._start_hotkeys()

        self._loop_thread = threading.Thread(
            target=self._background_loop,
            daemon=True,
            name="NarratorMainLoop",
        )
        self._loop_thread.start()

        persona_name = self._cfg.get_persona()["name"]
        provider = self._cfg.get_active_provider()
        vision_mode = "视觉看屏" if provider.supports_vision else "纯文本脑补"
        tts_engine = self._cfg.get_active_tts_engine()
        logger.info("========================================")
        logger.info("DeskNarrator（桌面旁白君）v%s 已启动", APP_VERSION)
        logger.info(
            "当前人设：%s（%s） | 服务商：%s（%s / %s）",
            persona_name,
            self._cfg.persona,
            provider.display_name,
            provider.provider_id,
            vision_mode,
        )
        logger.info(
            "当前模型：%s | 协议：%s | 语音引擎：%s",
            provider.model,
            provider.protocol,
            tts_engine,
        )
        logger.info("本地控制台：%s（已封装为原生主窗口，也可右键托盘唤起）", self._web_panel.url)
        logger.info("全局快捷键：Ctrl+Alt+N 立刻吐槽 | Ctrl+Alt+R 文字反驳 | Ctrl+Alt+M 暂停/恢复")
        logger.info("配置文件位置：%s", CONFIG_PATH)
        logger.info("错误日志位置：%s", LATEST_ERROR_LOG)
        logger.info("========================================")

        if not self._cfg.is_api_configured():
            logger.warning(
                "尚未配置当前服务商 [%s] 的 api_key，请在主窗口「AI 服务商」页填入。",
                provider.provider_id,
            )
            self._overlay.show_toast(
                "【桌面旁白君】欢迎使用，请在主窗口配置 AI 服务商 API Key",
                duration_sec=3.5,
            )
        else:
            self._overlay.show_toast(f"【桌面旁白君】{persona_name}已上线", duration_sec=2.5)

        try:
            self._overlay.run()
        finally:
            self.shutdown()

    def shutdown(self) -> None:
        """优雅释放全部监听线程、热键、原生主窗口子进程、托盘、Web 服务与音频资源。"""
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        self._wake_event.set()

        if self._hotkeys is not None:
            try:
                self._hotkeys.stop()
            except Exception:
                pass
            self._hotkeys = None

        self._watcher.stop()
        self._window_host.close()
        self._tray.stop()
        self._web_panel.stop()
        self._speaker.close()
        self._overlay.stop()
        _cleanup_stale_temp_audio()
        logger.info("DeskNarrator 已安全退出。")

    def _start_hotkeys(self) -> None:
        """注册全局快捷键：Ctrl+Alt+M（暂停/恢复）、Ctrl+Alt+N（强制吐槽）、Ctrl+Alt+R（文字反驳）。"""
        from pynput import keyboard

        try:
            self._hotkeys = keyboard.GlobalHotKeys(
                {
                    "<ctrl>+<alt>+m": self._on_toggle_mute,
                    "<ctrl>+<alt>+n": self._on_force_narrate,
                    "<ctrl>+<alt>+r": self._on_open_reply,
                }
            )
            self._hotkeys.daemon = True
            self._hotkeys.start()
        except Exception as exc:
            logger.error("全局快捷键注册失败: %s", exc)

    def _toggle_pause_and_return(self) -> bool:
        with self._state_lock:
            self._muted = not self._muted
            muted = self._muted

        if muted:
            self._speaker.stop()
            logger.info("已切换为【暂停/静音模式】（按 Ctrl+Alt+M 或右键托盘恢复）")
            self._overlay.show_toast("【桌面旁白君】已暂停", duration_sec=1.8)
        else:
            logger.info("已恢复【旁白播报】")
            self._overlay.show_toast("【桌面旁白君】已恢复旁白", duration_sec=1.8)
        self._tray.refresh()
        return muted

    def _on_toggle_mute(self) -> None:
        self._toggle_pause_and_return()

    def _on_force_narrate(self) -> None:
        logger.info("收到立刻吐槽请求：无视冷却看屏点评一次")
        self._force_trigger_event.set()
        self._wake_event.set()

    def _on_open_reply(self) -> None:
        logger.info("收到文字反驳请求（Ctrl+Alt+R）：弹出暗黑反驳输入框")
        self._reply.open_dialog()

    def _background_loop(self) -> None:
        """后台感知 -> 门控 -> 导演大脑 -> 语音与字幕闭环。"""
        while not self._stop_event.is_set():
            poll_interval = max(0.3, float(self._cfg.poll_interval_sec))
            try:
                if self._force_trigger_event.is_set():
                    self._force_trigger_event.clear()
                    self._handle_force_trigger()
                else:
                    # 仅在未暂停、已配有效 Key 且开启视觉看屏时才执行屏幕帧差采样
                    allow_capture = (
                        (not self.is_paused())
                        and self._cfg.is_api_configured()
                        and self._cfg.get_active_provider().supports_vision
                    )
                    event = self._watcher.poll(allow_screen_capture=allow_capture)
                    self._handle_watch_event(event)
            except Exception as exc:
                logger.error("主调度循环执行异常: %s", exc, exc_info=True)

            self._wake_event.wait(timeout=poll_interval)
            self._wake_event.clear()

    def _handle_force_trigger(self) -> None:
        """处理 Ctrl+Alt+N / 托盘 / 控制台强制吐槽，严格遵守隐私熔断铁律与静音约束。"""
        from watcher import WatchEvent, get_foreground_window_info

        if self.is_paused():
            logger.info("收到手动吐槽请求，但当前处于暂停/静音模式")
            self._overlay.show_toast("【桌面旁白君】当前已暂停，请先恢复再吐槽", duration_sec=2.0)
            return

        if self._speaker.is_speaking:
            logger.info("上一句旁白仍在播报中，请播完后再试")
            self._overlay.show_toast("【桌面旁白君】上一句仍在播报中，稍后再试", duration_sec=1.8)
            return

        win = get_foreground_window_info()
        blocked, _hit = self._watcher.is_privacy_window(win)
        if blocked:
            logger.info("命中隐私熔断，已跳过")
            self._overlay.show_toast("【隐私熔断】敏感窗口已跳过截屏", duration_sec=2.0)
            return

        if self._watcher.is_self_window(win):
            logger.info("当前前台为 DeskNarrator 控制台窗口，已自动跳过截屏（保护密钥与规则隐私）")
            self._overlay.show_toast(
                "【防自拍保护】请切到其他窗口后再按 Ctrl+Alt+N 吐槽",
                duration_sec=2.4,
            )
            return

        event = WatchEvent(
            event_type="MANUAL_FORCE",
            window=win,
            detail="用户主动点名要求立刻看屏吐槽",
            trajectory=self._watcher.get_trajectory_summary(),
            frame_image=None,
        )
        self._handle_watch_event(event)

    def _handle_watch_event(self, event: Any) -> None:
        if event.privacy_blocked:
            if not self._in_privacy_window:
                self._in_privacy_window = True
                # 严格脱敏：绝不在主界面实时日志中明文打印命中的隐私关键词
                logger.info("命中隐私熔断，已跳过")
            return
        self._in_privacy_window = False

        if event.event_type in ("NONE", "SELF_WINDOW"):
            return

        muted = self.is_paused()

        decision = self._gate.should_trigger(
            event_type=event.event_type,
            is_typing=event.is_typing,
            is_speaking=self._speaker.is_speaking,
            muted=muted,
            slacking_match=event.slacking_match,
        )
        if not decision.allow:
            logger.debug("门控拦截 [%s]: %s", event.event_type, decision.reason)
            return

        is_slacking = bool(event.slacking_match) or event.event_type == "SLACKING_CAUGHT"

        # 前置保护 1：未配置有效 API Key 时不截屏、不发起无效请求
        if not self._cfg.is_api_configured():
            if event.event_type == "MANUAL_FORCE":
                logger.warning("尚未配置当前服务商的 api_key，无法触发吐槽")
                self._overlay.show_toast("【桌面旁白君】请先在「AI 服务商」配置 API Key", duration_sec=2.5)
            else:
                self._gate.record_cooldown(is_slacking=is_slacking)
            return

        # 前置保护 2：音频设备未就绪时绝不调用付费 VLM，直接退避防空耗额度
        if not self._speaker.is_ready:
            backoff = self._gate.record_failure(is_slacking=is_slacking, reason="音频设备未就绪")
            logger.error(
                "音频设备未就绪，已跳过本次模型调用并进入 %.0f 秒退避冷却（避免空耗额度）",
                backoff,
            )
            if event.event_type == "MANUAL_FORCE":
                self._overlay.show_toast("【桌面旁白君】音频播放设备未就绪，已跳过调用", duration_sec=2.5)
            return

        provider = self._cfg.get_active_provider()
        t_start = time.perf_counter()
        image_b64: Optional[str] = None
        if provider.supports_vision:
            image_b64 = self._watcher.capture_safe_b64(cached_image=event.frame_image)
            if not image_b64:
                return
        else:
            blocked, _hit = self._watcher.is_privacy_window()
            if blocked:
                logger.info("命中隐私熔断，已跳过")
                return
            if self._watcher.is_self_window():
                logger.info("当前前台为 DeskNarrator 控制台窗口，已自动跳过本次触发")
                return
        t_cap = time.perf_counter() - t_start

        logger.info(
            "触发%s [%s] 窗口=%s | %s",
            "看屏" if provider.supports_vision else "脑补",
            event.event_type,
            event.window.process_name,
            event.window.window_title[:40] or "无标题",
        )

        trajectory = event.trajectory or self._watcher.get_trajectory_summary()
        t_llm_start = time.perf_counter()
        result = self._brain.decide_and_narrate(
            event_type=event.event_type,
            event_detail=event.detail,
            window=event.window,
            image_b64=image_b64,
            recent_lines=self._gate.recent_lines,
            trajectory=trajectory,
        )
        t_llm = time.perf_counter() - t_llm_start

        if result.failed:
            backoff = self._gate.record_failure(is_slacking=is_slacking, reason="模型接口异常")
            logger.warning("模型调用失败，已进入 %.0f 秒异常退避冷却（防止高频重试空耗额度）", backoff)
            return

        if result.action != "SPEAK" or not result.text.strip():
            self._gate.record_skip(is_slacking=is_slacking)
            logger.info("导演决策：SKIP（主动闭嘴）")
            logger.info(
                "[耗时] 截屏 %.2fs | 模型 %.2fs | TTS合成 0.00s | 播报准备 0.00s | 总计 %.2fs (SKIP)",
                t_cap,
                t_llm,
                time.perf_counter() - t_start,
            )
            return

        if event.event_type != "MANUAL_FORCE" and self._gate.is_duplicate(result.text):
            self._gate.record_skip(is_slacking=is_slacking)
            logger.info("防复读拦截近重复台词：%s", result.text)
            logger.info(
                "[耗时] 截屏 %.2fs | 模型 %.2fs | TTS合成 0.00s | 播报准备 0.00s | 总计 %.2fs (防复读SKIP)",
                t_cap,
                t_llm,
                time.perf_counter() - t_start,
            )
            return

        # 模型推理耗时数秒期间用户可能按了 Ctrl+Alt+M 静音，开播前二次确认最新静音态
        if self.is_paused():
            logger.info("模型返回时已切换为暂停/静音状态，已跳过本次播报")
            self._gate.record_cooldown(is_slacking=is_slacking)
            return

        logger.info(
            "导演定稿 [%s]（语气：%s）：%s",
            result.mood,
            result.style_instruction or "默认",
            result.text,
        )

        shown_seq = [0]

        def _on_audio_ready_and_start(spoken_text: str, spoken_mood: str) -> None:
            self._gate.record_spoken(spoken_text, is_slacking=is_slacking)
            shown_seq[0] = self._overlay.show_subtitle(spoken_text, spoken_mood)

        def _on_speech_finish() -> None:
            self._overlay.schedule_hide(
                self._cfg.subtitle_hide_delay_sec,
                expected_seq=shown_seq[0] or None,
            )

        def _on_speech_failure(reason: str) -> None:
            backoff = self._gate.record_failure(is_slacking=is_slacking, reason=reason)
            logger.warning(
                "语音播报失败（%s），已进入 %.0f 秒异常退避冷却（防止重复消耗付费模型额度）",
                reason,
                backoff,
            )

        def _on_speech_abort() -> None:
            self._gate.record_cooldown(is_slacking=is_slacking)

        started = self._speaker.speak_async(
            result.text,
            result.mood,
            style_instruction=result.style_instruction,
            muted=self.is_paused(),
            timing={
                "start_ts": t_start,
                "capture_sec": t_cap,
                "llm_sec": t_llm,
            },
            on_start=_on_audio_ready_and_start,
            on_finish=_on_speech_finish,
            on_failure=_on_speech_failure,
            on_abort=_on_speech_abort,
        )
        if not started and not self.is_paused() and self._speaker.is_ready:
            # 极端并发导致播报锁占用而放弃时也刷新一次常规冷却，避免紧接着重调 VLM
            self._gate.record_cooldown(is_slacking=is_slacking)


def main() -> None:
    # 1. Windows 防多开命名互斥锁检查
    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        _show_message_box(
            "DeskNarrator - 桌面旁白君",
            "DeskNarrator（桌面旁白君）已经在运行中。\n请查看屏幕右下角的系统托盘图标并右键打开主窗口。",
            MB_ICONINFORMATION,
        )
        return

    try:
        setup_logging()
        _cleanup_stale_temp_audio()

        from web_panel import RealtimeLogBuffer

        log_buffer = RealtimeLogBuffer(maxlen=150)
        logging.getLogger().addHandler(log_buffer)
        _install_global_excepthooks()

        try:
            cfg, created = load_or_create_config(CONFIG_PATH)
            if created:
                logger.info("首次启动，已自动生成默认配置文件：%s", CONFIG_PATH)
        except Exception as exc:
            tb_text = traceback.format_exc()
            logger.error("读取或生成 config.json 失败: %s", exc, exc_info=True)
            _write_fatal_log("配置文件加载失败", tb_text)
            _show_message_box(
                "DeskNarrator 配置文件错误",
                f"读取 config.json 失败：\n{exc}\n\n请检查 JSON 格式或删除 config.json 让程序重新生成。\n日志：{LATEST_ERROR_LOG}",
                MB_ICONERROR,
            )
            return

        app = DeskNarratorApp(cfg, log_buffer)

        def _on_sigint(_signum: int, _frame: object) -> None:
            logger.info("收到中断信号，正在退出...")
            app.shutdown()

        signal.signal(signal.SIGINT, _on_sigint)
        start_hidden = "--hidden" in sys.argv
        app.start(start_hidden=start_hidden)
    except Exception as exc:
        tb_text = traceback.format_exc()
        _write_fatal_log("启动期致命异常", tb_text)
        _show_message_box(
            "DeskNarrator 启动失败",
            f"程序启动时遇到致命错误：\n{type(exc).__name__}: {exc}\n\n详细报错已保存至：\n{LATEST_ERROR_LOG}",
            MB_ICONERROR,
        )
    finally:
        _release_mutex(mutex_handle)


if __name__ == "__main__":
    main()
