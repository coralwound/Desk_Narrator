"""文字反驳对喷模块：配合 Ctrl+Alt+R 极简输入框实现单轮毒舌反击。"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from attention import AttentionGate
from config import AppConfig
from narrator import NarratorBrain
from overlay import SubtitleOverlay
from speaker import SpeechPlayer
from watcher import DesktopWatcher, WindowInfo, get_foreground_window_info

logger = logging.getLogger("DeskNarrator.reply")


class ReplyManager:
    """管理用户文字反驳与旁白单轮毒舌反击流程。"""

    def __init__(
        self,
        *,
        cfg: AppConfig,
        watcher: DesktopWatcher,
        gate: AttentionGate,
        brain: NarratorBrain,
        speaker: SpeechPlayer,
        overlay: SubtitleOverlay,
        is_muted_fn: Callable[[], bool],
        on_log_event: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self._cfg = cfg
        self._watcher = watcher
        self._gate = gate
        self._brain = brain
        self._speaker = speaker
        self._overlay = overlay
        self._is_muted = is_muted_fn
        self._on_log_event = on_log_event

        self._lock = threading.Lock()
        self._in_flight: bool = False

    def open_dialog(self) -> None:
        """唤起屏幕底部居中极简暗黑输入框（仅此时获取输入焦点）。"""
        if self._is_muted():
            logger.info("当前处于暂停/静音状态，请先恢复后再进行反驳对喷")
            self._overlay.show_toast("【桌面旁白君】当前已暂停，请先恢复再反驳", duration_sec=2.0)
            return

        with self._lock:
            if self._in_flight:
                self._overlay.show_toast("【桌面旁白君】上一句反击还在生成中，稍等", duration_sec=1.6)
                return

        self._overlay.open_reply_box(
            on_submit=self.submit_reply,
            on_cancel=lambda: logger.debug("用户按 Esc 取消了文字反驳"),
        )

    def submit_reply(self, user_text: str) -> bool:
        """提交用户反驳内容并在后台线程生成单轮毒舌反击（自动裁剪至 300 字防误粘贴）。"""
        clean = (user_text or "").strip()[:300]
        if not clean:
            return False

        if self._is_muted():
            self._overlay.show_toast("【桌面旁白君】当前已暂停，无法语音反击", duration_sec=2.0)
            return False

        with self._lock:
            if self._in_flight:
                return False
            self._in_flight = True

        thread = threading.Thread(
            target=self._run_reply,
            args=(clean,),
            daemon=True,
            name="ReplyCounterThread",
        )
        thread.start()
        return True

    def _run_reply(self, user_text: str) -> None:
        t_start = time.perf_counter()
        try:
            logger.info("用户文字反驳：%s", user_text)
            if self._on_log_event:
                self._on_log_event("REPLY_USER", "用户反驳", user_text)

            if not self._cfg.is_api_configured():
                logger.warning("尚未配置当前服务商的 api_key，无法生成旁白反击")
                self._overlay.show_toast(
                    "【桌面旁白君】请先在「AI 服务商」配置 API Key",
                    duration_sec=2.5,
                )
                return

            if not self._speaker.is_ready:
                logger.error("音频设备未就绪，已跳过反驳模型调用")
                self._overlay.show_toast(
                    "【桌面旁白君】音频播放设备未就绪，无法语音反击",
                    duration_sec=2.5,
                )
                return

            # 采当前前台窗口与 60 秒真实轨迹（若当前在隐私窗口或本程序控制台则自动脱敏标题）
            win = get_foreground_window_info()
            blocked, _ = self._watcher.is_privacy_window(win)
            if blocked:
                win = WindowInfo(process_name="（隐私窗口已脱敏）", window_title="")
            elif self._watcher.is_self_window(win):
                win = WindowInfo(process_name="DeskNarrator 控制台", window_title="")
            trajectory = self._watcher.get_trajectory_summary()

            recent = self._gate.recent_lines
            last_narration = recent[-1] if recent else ""

            t_llm_start = time.perf_counter()
            result = self._brain.narrate_reply(
                user_reply=user_text,
                last_narration=last_narration,
                window=win,
                trajectory=trajectory,
                recent_lines=recent,
            )
            t_llm = time.perf_counter() - t_llm_start

            if result.failed:
                self._overlay.show_toast(
                    "【桌面旁白君】反击模型调用失败，请检查网络或 API Key",
                    duration_sec=2.5,
                )
                return

            if result.action != "SPEAK" or not result.text.strip():
                logger.info("反驳反击生成为空，本次放弃播报（模型耗时 %.2fs）", t_llm)
                self._overlay.show_toast("【桌面旁白君】旁白一时语塞，稍后再试", duration_sec=2.0)
                return

            logger.info(
                "旁白反击 [%s]（语气：%s）：%s",
                result.mood,
                result.style_instruction or "默认",
                result.text,
            )
            if self._on_log_event:
                self._on_log_event("REPLY_COUNTER", f"反击/{result.mood}", result.text)

            # 若旧语音还在尾声，主动停止让位给即时反击（最多等待 3 秒避免慢网络直接丢弃）
            if self._speaker.is_speaking:
                self._speaker.stop()
                for _ in range(60):
                    if not self._speaker.is_speaking:
                        break
                    time.sleep(0.05)

            if self._is_muted():
                logger.info("反击生成完成时已处于暂停/静音模式，已跳过播报")
                return

            shown_seq = [0]

            def _on_start(spoken_text: str, spoken_mood: str) -> None:
                self._gate.record_spoken(spoken_text, is_slacking=False)
                shown_seq[0] = self._overlay.show_subtitle(spoken_text, spoken_mood)

            def _on_finish() -> None:
                self._overlay.schedule_hide(
                    self._cfg.subtitle_hide_delay_sec,
                    expected_seq=shown_seq[0] or None,
                )

            def _on_failure(reason: str) -> None:
                logger.warning("旁白反击语音播报失败（%s）", reason)
                self._overlay.show_toast(
                    f"【桌面旁白君】反击语音合成失败（{reason}）",
                    duration_sec=2.4,
                )

            started = self._speaker.speak_async(
                result.text,
                result.mood,
                style_instruction=result.style_instruction,
                muted=self._is_muted(),
                timing={
                    "start_ts": t_start,
                    "capture_sec": 0.0,
                    "llm_sec": t_llm,
                },
                on_start=_on_start,
                on_finish=_on_finish,
                on_failure=_on_failure,
            )
            if not started and not self._is_muted() and self._speaker.is_ready:
                logger.warning("语音通道仍被上一句占用，本次旁白反击未能播报")
                self._overlay.show_toast(
                    "【桌面旁白君】上一句语音尚未释放，请稍后再反驳",
                    duration_sec=2.2,
                )
        except Exception as exc:
            logger.error("文字反驳对喷执行异常: %s", exc, exc_info=True)
        finally:
            with self._lock:
                self._in_flight = False
