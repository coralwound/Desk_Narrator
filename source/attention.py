"""注意力门控与防复读引擎：全局冷却、连说衰减、摸鱼高优通道、近 5 句滑窗去重。"""
from __future__ import annotations

import difflib
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Optional

from config import AppConfig

# 高能行为事件：享有更短的冷却门槛，优先抓住喜剧瞬间
HIGH_PRIORITY_EVENTS = {"FRANTIC_DELETE", "RAPID_SWITCH", "LONG_IDLE"}
# 普通事件：用户正在连续敲字时暂缓打扰
TYPING_SENSITIVE_EVENTS = {"WINDOW_SWITCH", "SCENE_CHANGE"}


@dataclass
class GateDecision:
    """门控决策结果。"""

    allow: bool
    reason: str


def _normalize_for_dedupe(text: str) -> str:
    """移除空白与常见标点，用于中文台词相似度比对。"""
    return re.sub(r"[\s，。！？、；：“”‘’\"'（）()【】\[\]—…·,.!?;:\-]+", "", text.lower())


def _char_bigrams(text: str) -> set[str]:
    """提取字符级 2-gram 集合。"""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i : i + 2] for i in range(len(text) - 1)}


def text_similarity(a: str, b: str) -> float:
    """综合字符 2-gram Jaccard 与 SequenceMatcher 计算中文短句相似度（0.0 ~ 1.0）。"""
    na = _normalize_for_dedupe(a)
    nb = _normalize_for_dedupe(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    bg_a = _char_bigrams(na)
    bg_b = _char_bigrams(nb)
    union = bg_a | bg_b
    jaccard = len(bg_a & bg_b) / len(union) if union else 0.0
    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    return max(jaccard, seq_ratio)


class AttentionGate:
    """控制旁白何时开口、何时闭嘴，防止喋喋不休与复读机。"""

    def __init__(self, cfg: AppConfig, history_size: int = 5) -> None:
        self._cfg = cfg
        self._lock = threading.RLock()
        self._last_speak_ts: float = 0.0
        self._last_slacking_ts: float = 0.0
        self._speak_streak: int = 0
        self._fail_streak: int = 0
        self._backoff_until: float = 0.0
        self._backoff_reason: str = ""
        self._skip_cooldown_until: float = 0.0
        self._recent_lines: deque[str] = deque(maxlen=history_size)

    @property
    def recent_lines(self) -> list[str]:
        """返回最近说过的台词列表（最多 5 句）。"""
        with self._lock:
            return list(self._recent_lines)

    def should_trigger(
        self,
        *,
        event_type: str,
        is_typing: bool,
        is_speaking: bool,
        muted: bool,
        slacking_match: str | None = None,
        now: float | None = None,
    ) -> GateDecision:
        """判断当前事件是否允许进入 VLM 导演大脑。"""
        with self._lock:
            ts = time.monotonic() if now is None else now

            if event_type in ("NONE", "PRIVACY_BLOCKED", "SELF_WINDOW"):
                return GateDecision(False, "无有效事件、隐私熔断或本程序自身窗口")

            # 正在播报期间禁止并发触发，避免抢话与自我回声
            if is_speaking:
                return GateDecision(False, "正在语音播报中，跳过并发触发")

            # 手动快捷键 Ctrl+Alt+N：无视冷却与自动退避，方便修复配置后立刻验证
            if event_type == "MANUAL_FORCE":
                return GateDecision(True, "手动快捷键强制触发")

            if muted:
                return GateDecision(False, "当前处于静音模式")

            # 连续失败指数退避防线：TTS/VLM 异常时拦住全部自动触发（含摸鱼高优通道），杜绝空耗额度
            if ts < self._backoff_until:
                remain = self._backoff_until - ts
                return GateDecision(
                    False,
                    f"{self._backoff_reason or '异常'}退避冷却中（连败={self._fail_streak}，剩余 {remain:.0f}s）",
                )

            # 主动 SKIP / 防复读拦截后的短暂冷却，防止摸鱼窗口停驻时每秒重复调用付费模型
            if ts < self._skip_cooldown_until:
                remain = self._skip_cooldown_until - ts
                return GateDecision(False, f"刚主动闭嘴/防复读，短暂冷却中（剩余 {remain:.1f}s）")

            # 长时间未说话时自动重置连说衰减计数
            if self._last_speak_ts > 0 and (ts - self._last_speak_ts) >= self._cfg.global_cooldown_sec * 2.0:
                self._speak_streak = 0

            # 摸鱼黑名单高优独立冷却通道（不受连说衰减惩罚，也不被打字状态拦截）
            if event_type == "SLACKING_CAUGHT" or slacking_match:
                since_slack = ts - self._last_slacking_ts if self._last_slacking_ts > 0 else 9999.0
                if since_slack < self._cfg.slacking_cooldown_sec:
                    remain = self._cfg.slacking_cooldown_sec - since_slack
                    return GateDecision(False, f"摸鱼通道冷却中（剩余 {remain:.1f}s）")
                return GateDecision(True, f"命中摸鱼高优通道（{slacking_match or 'blacklist'}）")

            # 普通事件尊重打字心流，等用户停顿安定后再评价
            if is_typing and event_type in TYPING_SENSITIVE_EVENTS:
                return GateDecision(False, "用户正在打字，等待停顿安定")

            # 计算全局冷却 + 连说衰减惩罚
            base_cd = self._cfg.global_cooldown_sec
            if event_type in HIGH_PRIORITY_EVENTS:
                base_cd = max(8.0, base_cd * 0.6)

            # 连续说话越多，实际冷却越长，避免喋喋不休
            streak_factor = 1.0 + 0.35 * min(self._speak_streak, 4)
            effective_cd = base_cd * streak_factor

            since_last = ts - self._last_speak_ts if self._last_speak_ts > 0 else 9999.0
            if since_last < effective_cd:
                remain = effective_cd - since_last
                return GateDecision(
                    False,
                    f"全局冷却中（连说={self._speak_streak}，剩余 {remain:.1f}s）",
                )

            return GateDecision(True, f"通过注意力门控（事件={event_type}）")

    def is_duplicate(self, candidate: str, threshold: float = 0.62) -> bool:
        """检查候选台词是否与最近 5 句历史台词高度重复。"""
        with self._lock:
            for prev in self._recent_lines:
                if text_similarity(candidate, prev) >= threshold:
                    return True
            return False

    def record_spoken(self, text: str, is_slacking: bool = False, now: float | None = None) -> None:
        """记录成功开口的台词，刷新冷却、连说计数并清空失败退避状态。"""
        with self._lock:
            ts = time.monotonic() if now is None else now
            self._last_speak_ts = ts
            if is_slacking:
                self._last_slacking_ts = ts
            self._speak_streak = min(self._speak_streak + 1, 6)
            self._fail_streak = 0
            self._backoff_until = 0.0
            self._backoff_reason = ""
            self._skip_cooldown_until = 0.0
            self._recent_lines.append(text.strip())

    def record_cooldown(self, *, is_slacking: bool = False, now: Optional[float] = None) -> None:
        """仅刷新冷却时间（用于播报被中途静音中止或未配置 Key 等非故障跳过场景）。"""
        with self._lock:
            ts = time.monotonic() if now is None else now
            self._last_speak_ts = ts
            if is_slacking:
                self._last_slacking_ts = ts

    def record_failure(
        self,
        *,
        is_slacking: bool = False,
        reason: str = "播报异常",
        now: Optional[float] = None,
    ) -> float:
        """记录 TTS 或 VLM 失败并施加指数退避冷却（30s -> 60s -> 120s -> 240s -> 300s），杜绝死循环烧额度。"""
        with self._lock:
            ts = time.monotonic() if now is None else now
            self._last_speak_ts = ts
            if is_slacking:
                self._last_slacking_ts = ts
            self._fail_streak = min(self._fail_streak + 1, 5)
            base = max(float(self._cfg.global_cooldown_sec), 30.0)
            backoff_sec = min(300.0, base * (2 ** (self._fail_streak - 1)))
            self._backoff_until = ts + backoff_sec
            self._backoff_reason = reason
            return backoff_sec

    def reset_failure_backoff(self) -> None:
        """用户修改 AI 服务商或 TTS 配置后立刻清零异常退避，方便马上恢复生效。"""
        with self._lock:
            self._fail_streak = 0
            self._backoff_until = 0.0
            self._backoff_reason = ""
            self._skip_cooldown_until = 0.0

    def record_skip(self, *, is_slacking: bool = False, now: Optional[float] = None) -> None:
        """模型主动闭嘴（SKIP）或防复读拦截时减轻连说压力，并施加必要冷却避免高频空耗 VLM。"""
        with self._lock:
            ts = time.monotonic() if now is None else now
            if self._speak_streak > 0:
                self._speak_streak -= 1
            if is_slacking:
                self._last_slacking_ts = ts
                skip_cd = max(8.0, float(self._cfg.slacking_cooldown_sec))
            else:
                skip_cd = min(10.0, max(5.0, float(self._cfg.global_cooldown_sec) * 0.4))
            self._skip_cooldown_until = max(self._skip_cooldown_until, ts + skip_cd)
