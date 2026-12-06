"""多引擎情感语音播报模块：支持 Fish Audio / OpenAI TTS (CosyVoice2) / Edge-TTS。

可靠性与音质优化：
1. pygame.mixer 仅在启动时初始化一次，播报时零重复初始化开销。
2. Edge-TTS 自动探测 Windows 系统代理、强制 IPv4 连接、收紧超时，并内置专属多音字纠错表
   （仅作用于送往 edge_tts 的文本，屏幕字幕、日志以及其他引擎保持原始正确汉字）。
3. 严格音画同步：先合成并校验有效音频，再同步弹字幕与播音；第 1 次失败立刻打印异常原因与耗时后重试 1 次，
   仍失败则放弃播报，绝不弹哑巴字幕。
4. 独立 uuid 随机临时文件 + 播完先 unload() 再删文件，杜绝 Windows 文件占用锁。
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import socket
import struct
import tempfile
import threading
import time
import urllib.request
import uuid
import wave
from typing import Callable, Optional

import aiohttp
import edge_tts
import pygame

try:
    import httpx
except ImportError:
    import httpx2 as httpx  # 兼容 openai 3.x 默认依赖的 httpx2

from config import DEFAULT_PRONUNCIATION_MAP, TEMP_AUDIO_DIR, AppConfig

logger = logging.getLogger("DeskNarrator.speaker")

# Edge-TTS 按情绪动态调节语速与音高（增强戏精反差感）
EDGE_MOOD_PROSODY: dict[str, tuple[int, str]] = {
    "sarcastic": (-4, "-3Hz"),    # 阴阳怪气：略放慢、压低尾音
    "exasperated": (8, "+4Hz"),   # 快被逼疯：略提速、音调上扬
    "dramatic": (-10, "-6Hz"),    # 戏剧庄重：沉重慢读、低沉播音腔
    "smug": (-6, "+2Hz"),         # 居高临下：慢条斯理、轻挑得意
}

MIN_VALID_AUDIO_BYTES = 256
VALID_AUDIO_EXTS = {"mp3", "wav", "ogg", "flac", "opus", "aac", "pcm"}


def _generate_chime_wav(path: str, sample_rate: int = 24000) -> None:
    """使用标准库 wave + math 生成约 140ms 的柔和双音衔接提示音（零外部素材依赖）。"""
    segments = [(523.25, 0.065), (659.25, 0.075)]
    frames = bytearray()
    peak = 18000

    for freq, dur in segments:
        total_samples = int(sample_rate * dur)
        fade_len = max(1, int(total_samples * 0.25))
        for i in range(total_samples):
            t = i / float(sample_rate)
            if i < fade_len:
                env = i / float(fade_len)
            elif i > total_samples - fade_len:
                env = max(0.0, (total_samples - i) / float(fade_len))
            else:
                env = 1.0
            val = int(peak * env * math.sin(2.0 * math.pi * freq * t))
            frames.extend(struct.pack("<h", val))

    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))


def _normalize_openai_tts_url(base_url: str) -> str:
    """规范化 OpenAI / 硅基流动 TTS 接口地址。"""
    url = base_url.strip().rstrip("/")
    if url.endswith("/audio/speech"):
        return url
    return f"{url}/audio/speech"


def _make_unique_audio_path(ext: str) -> str:
    """在 APP_DIR/logs/_tmp_audio 下生成独立 uuid 临时音频路径，白名单清洗后缀防路径异常。"""
    clean_ext = re.sub(r"[^a-z0-9]", "", (ext or "").strip().lower())
    if clean_ext not in VALID_AUDIO_EXTS:
        clean_ext = "mp3"
    try:
        TEMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        return str(TEMP_AUDIO_DIR / f"desknarrator_{uuid.uuid4().hex}.{clean_ext}")
    except Exception:
        return os.path.join(tempfile.gettempdir(), f"desknarrator_{uuid.uuid4().hex}.{clean_ext}")


def _validate_audio_file(path: str) -> int:
    """校验音频文件存在且字节有效，避免空文件或错误 JSON 文本被送去播放。"""
    if not os.path.exists(path):
        raise RuntimeError("合成完成后未找到音频文件")
    size = os.path.getsize(path)
    if size < MIN_VALID_AUDIO_BYTES:
        raise RuntimeError(f"合成音频文件过小（仅 {size} 字节），疑似空音频或接口异常")
    with open(path, "rb") as f:
        head = f.read(32).lstrip()
    if head.startswith(b"{") or head.startswith(b"<html") or head.startswith(b"<!DOCTYPE"):
        raise RuntimeError(f"返回内容非有效音频流，疑似服务端错误页: {head[:24]!r}")
    return size


def apply_pronunciation_map(text: str, mapping: Optional[dict[str, str]]) -> str:
    """仅对送往 edge_tts 的副本做单遍最长词优先替音（绝不修改原字符串，杜绝链式误替换与字幕污染）。"""
    if not text or not mapping:
        return text
    cleaned_map = {
        str(k): str(v)
        for k, v in mapping.items()
        if str(k) and v is not None
    }
    if not cleaned_map:
        return text
    # 单遍正则按原词长度降序匹配：长词优先且每处最多替换一次，避免 A->B 再被 B->C 链式误替
    pattern = re.compile("|".join(re.escape(k) for k in sorted(cleaned_map.keys(), key=len, reverse=True)))
    return pattern.sub(lambda m: cleaned_map[m.group(0)], text)


def resolve_edge_proxy(edge_cfg: dict[str, object]) -> Optional[str]:
    """解析 Edge-TTS 代理设置：支持 'auto' 自动探测 Windows 系统代理、手动指定或禁用。"""
    raw = edge_cfg.get("proxy", "auto")
    if raw is None:
        return None

    val = str(raw).strip()
    lower = val.lower()
    if lower in ("none", "direct", "off", "false", "disabled", ""):
        return None

    if lower == "auto":
        try:
            proxies = urllib.request.getproxies()
            sys_proxy = proxies.get("https") or proxies.get("http")
            if sys_proxy:
                return str(sys_proxy).strip()
        except Exception as exc:
            logger.warning("探测 Windows 系统代理失败，将回退直连: %s", exc)
        return None

    return val


class SpeechPlayer:
    """多引擎情感异步语音播报器（Fish Audio / OpenAI TTS / Edge-TTS），内置防打断锁。"""

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._speaking: bool = False
        self._mixer_ready: bool = False
        self._chime_sound: Optional[pygame.mixer.Sound] = None
        self._chime_path: Optional[str] = None
        self._worker_thread: Optional[threading.Thread] = None

        self._init_mixer()
        if self._cfg.get_active_tts_engine() == "edge_tts":
            detected_proxy = resolve_edge_proxy(self._cfg.tts.get("edge_tts", {}))
            logger.info(
                "Edge-TTS 代理模式：%s",
                detected_proxy if detected_proxy else "直连（未检测到系统代理或已禁用）",
            )

    def _init_mixer(self) -> None:
        """初始化 pygame.mixer（全生命周期仅执行一次）。"""
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init(frequency=24000, size=-16, channels=1, buffer=1024)
            self._mixer_ready = True
            if self._cfg.chime_enabled:
                self._ensure_chime_loaded()
        except Exception as exc:
            self._mixer_ready = False
            logger.error("音频播放引擎 pygame.mixer 初始化失败，无法播报语音: %s", exc)

    def _ensure_chime_loaded(self) -> Optional[pygame.mixer.Sound]:
        """按需懒加载衔接短音，支持运行时在控制台热开启 chime_enabled。"""
        if not self._mixer_ready:
            return None
        if self._chime_sound is None:
            path = _make_unique_audio_path("wav")
            _generate_chime_wav(path, sample_rate=24000)
            self._chime_path = path
            self._chime_sound = pygame.mixer.Sound(path)
        self._chime_sound.set_volume(max(0.0, min(1.0, float(self._cfg.chime_volume))))
        return self._chime_sound

    @property
    def is_ready(self) -> bool:
        """音频输出引擎 pygame.mixer 是否已成功初始化。"""
        return self._mixer_ready

    @property
    def is_speaking(self) -> bool:
        """播报期防打断/防回声锁：True 表示正在合成或播放语音。"""
        with self._lock:
            return self._speaking

    def speak_async(
        self,
        text: str,
        mood: str,
        *,
        style_instruction: str = "",
        muted: bool = False,
        timing: Optional[dict[str, float]] = None,
        on_start: Optional[Callable[[str, str], None]] = None,
        on_finish: Optional[Callable[[], None]] = None,
        on_failure: Optional[Callable[[str], None]] = None,
        on_abort: Optional[Callable[[], None]] = None,
    ) -> bool:
        """后台异步合成并播放语音；仅当音频合成成功并准备开播时才触发 on_start 弹字幕。"""
        clean_text = (text or "").strip()
        if not clean_text:
            return False

        if muted:
            logger.info("当前处于静音/暂停模式，已跳过语音与字幕播报")
            if on_abort:
                on_abort()
            return False

        if not self._mixer_ready:
            logger.error("音频设备未就绪，已放弃本次播报（不弹哑巴字幕）")
            if on_failure:
                on_failure("音频设备未就绪")
            return False

        with self._lock:
            if self._speaking:
                return False
            self._speaking = True
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._run_speak,
                args=(clean_text, mood, style_instruction, timing, on_start, on_finish, on_failure, on_abort),
                daemon=True,
                name="SpeechPlayerThread",
            )
            self._worker_thread = thread
        thread.start()
        return True

    def stop(self) -> None:
        """立刻中止当前正在播放的语音。"""
        self._stop_event.set()
        if self._mixer_ready:
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass

    def close(self) -> None:
        """退出时先等待播音工作线程收尾，再安全释放音频设备与临时提示音文件，防止 SDL 竞态。"""
        with self._lock:
            worker = self._worker_thread
        self.stop()
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=2.5)
        if self._mixer_ready:
            try:
                pygame.mixer.music.unload()
            except Exception:
                pass
            try:
                pygame.mixer.quit()
            except Exception:
                pass
            self._mixer_ready = False
        if self._chime_path:
            self._safe_remove(self._chime_path)
            self._chime_path = None

    def _run_speak(
        self,
        text: str,
        mood: str,
        style_instruction: str,
        timing: Optional[dict[str, float]],
        on_start: Optional[Callable[[str, str], None]],
        on_finish: Optional[Callable[[], None]],
        on_failure: Optional[Callable[[str], None]] = None,
        on_abort: Optional[Callable[[], None]] = None,
    ) -> None:
        audio_path: Optional[str] = None
        started_subtitle = False
        aborted = False
        failure_reason = ""
        engine = self._cfg.get_active_tts_engine()

        try:
            t_tts_start = time.perf_counter()
            audio_path = self._synthesize_with_retry(engine, text, mood, style_instruction)
            t_tts = time.perf_counter() - t_tts_start
            if self._stop_event.is_set():
                aborted = True
                return
            if audio_path is None:
                failure_reason = f"TTS合成失败({engine})"
                return

            t_prep_start = time.perf_counter()
            pygame.mixer.music.load(audio_path)
            pygame.mixer.music.set_volume(max(0.0, min(1.0, float(self._cfg.tts_volume))))

            if self._stop_event.is_set():
                aborted = True
                return

            # 字幕始终展示原始正确汉字 text（不带多音字替音字）
            if on_start:
                on_start(text, mood)
                started_subtitle = True

            if self._cfg.chime_enabled:
                chime = self._ensure_chime_loaded()
                if chime is not None:
                    chime.play()
                    self._stop_event.wait(timeout=0.12)
                    if self._stop_event.is_set():
                        return

            pygame.mixer.music.play()
            t_prep = time.perf_counter() - t_prep_start

            if timing is not None:
                t_cap = timing.get("capture_sec", 0.0)
                t_llm = timing.get("llm_sec", 0.0)
                t_origin = timing.get("start_ts", t_tts_start)
                t_total = time.perf_counter() - t_origin
                logger.info(
                    "[耗时] 截屏 %.2fs | 模型 %.2fs | TTS合成 %.2fs | 播报准备 %.2fs | 总计 %.2fs",
                    t_cap,
                    t_llm,
                    t_tts,
                    t_prep,
                    t_total,
                )
            else:
                logger.info(
                    "[耗时] TTS合成 %.2fs | 播报准备 %.2fs | 总计 %.2fs",
                    t_tts,
                    t_prep,
                    t_tts + t_prep,
                )

            while pygame.mixer.music.get_busy() and not self._stop_event.is_set():
                time.sleep(0.03)

            if self._stop_event.is_set():
                pygame.mixer.music.stop()
        except Exception as exc:
            logger.error("音频播放阶段异常（引擎=%s）: %s", engine, exc)
            if not started_subtitle:
                failure_reason = f"音频播放异常({engine})"
        finally:
            if self._mixer_ready:
                try:
                    pygame.mixer.music.stop()
                except Exception:
                    pass
                try:
                    pygame.mixer.music.unload()
                except Exception:
                    pass

            if audio_path:
                self._safe_remove(audio_path)

            with self._lock:
                self._speaking = False

            if started_subtitle and on_finish:
                on_finish()
            elif aborted and on_abort:
                on_abort()
            elif failure_reason and on_failure:
                on_failure(failure_reason)

    def _synthesize_with_retry(
        self,
        engine: str,
        text: str,
        mood: str,
        style_instruction: str,
    ) -> Optional[str]:
        """执行 TTS 合成与校验，第 1 次失败立刻打印异常原因与耗时后重试 1 次；仍失败则放弃播报。"""
        last_error: Optional[Exception] = None
        for attempt in (1, 2):
            if self._stop_event.is_set():
                return None
            out_path: Optional[str] = None
            t_attempt_start = time.perf_counter()
            try:
                if engine == "fish_audio":
                    out_path = self._synthesize_fish_audio(text)
                elif engine == "openai_tts":
                    out_path = self._synthesize_openai_tts(text, style_instruction)
                else:
                    out_path = self._synthesize_edge_tts(text, mood)

                _validate_audio_file(out_path)
                return out_path
            except Exception as exc:
                attempt_elapsed = time.perf_counter() - t_attempt_start
                last_error = exc
                if out_path:
                    self._safe_remove(out_path)
                if attempt == 1 and not self._stop_event.is_set():
                    logger.warning(
                        "TTS 第 1 次合成失败（引擎=%s，耗时 %.2fs），正在立即重试：%s: %s",
                        engine,
                        attempt_elapsed,
                        type(exc).__name__,
                        exc,
                    )
                    self._stop_event.wait(timeout=0.1)

        logger.error(
            "TTS 重试后仍失败，已放弃本次播报（绝不弹哑巴字幕）[引擎=%s]: %s: %s",
            engine,
            type(last_error).__name__ if last_error else "Error",
            last_error,
        )
        return None

    # ----- 三大 TTS 引擎实现 -----

    def _synthesize_fish_audio(self, text: str) -> str:
        """调用 Fish Audio API（支持人设专属 reference_id 绑定，留空跟随全局设置）。"""
        fish_cfg = self._cfg.tts.get("fish_audio", {})
        api_key = str(fish_cfg.get("api_key", "")).strip()
        if not api_key or api_key == "YOUR_FISH_AUDIO_API_KEY":
            raise RuntimeError("Fish Audio 尚未填入有效 api_key，请在控制台或 config.json 配置")

        persona = self._cfg.get_persona()
        vb = persona.get("voice_binding", {})
        bound_ref = str(vb.get("fish_reference_id", "")).strip() if isinstance(vb, dict) else ""

        url = str(fish_cfg.get("base_url") or "https://api.fish.audio/v1/tts").strip()
        reference_id = bound_ref or str(fish_cfg.get("reference_id", "")).strip()
        model = str(fish_cfg.get("model") or "s1").strip()
        audio_fmt = str(fish_cfg.get("format") or "mp3").strip().lower()

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "model": model,
        }
        payload: dict[str, object] = {
            "text": text,
            "format": audio_fmt,
            "latency": "balanced",
        }
        if reference_id and reference_id != "YOUR_STANLEY_VOICE_ID":
            payload["reference_id"] = reference_id

        out_path = _make_unique_audio_path(audio_fmt)
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Fish Audio 返回 HTTP {resp.status_code}: {resp.text[:220]}"
                )
            with open(out_path, "wb") as f:
                f.write(resp.content)
        return out_path

    def _synthesize_openai_tts(self, text: str, style_instruction: str) -> str:
        """调用 OpenAI TTS / 硅基流动 CosyVoice2 接口（支持人设专属 voice 绑定）。"""
        oai_cfg = self._cfg.tts.get("openai_tts", {})
        api_key = str(oai_cfg.get("api_key", "")).strip()
        if not api_key or api_key == "YOUR_TTS_API_KEY":
            raise RuntimeError("OpenAI TTS / CosyVoice2 尚未填入有效 api_key，请在控制台或 config.json 配置")

        persona = self._cfg.get_persona()
        vb = persona.get("voice_binding", {})
        bound_voice = str(vb.get("openai_voice", "")).strip() if isinstance(vb, dict) else ""

        base_url = str(oai_cfg.get("base_url") or "https://api.siliconflow.cn/v1").strip()
        url = _normalize_openai_tts_url(base_url)
        model = str(oai_cfg.get("model") or "FunAudioLLM/CosyVoice2-0.5B").strip()
        voice = bound_voice or str(oai_cfg.get("voice") or "FunAudioLLM/CosyVoice2-0.5B:alex").strip()
        audio_fmt = str(oai_cfg.get("response_format") or "mp3").strip().lower()
        inject_style = bool(oai_cfg.get("inject_style_prompt", True))

        clean_style = (style_instruction or "").strip()
        payload: dict[str, object] = {
            "model": model,
            "voice": voice,
            "response_format": audio_fmt,
        }
        if inject_style:
            payload["input"] = f"{clean_style}<|endofprompt|>{text}" if clean_style else text
        else:
            payload["input"] = text
            if clean_style:
                payload["instructions"] = clean_style

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        out_path = _make_unique_audio_path(audio_fmt)
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"OpenAI TTS 接口返回 HTTP {resp.status_code}: {resp.text[:220]}"
                )
            with open(out_path, "wb") as f:
                f.write(resp.content)
        return out_path

    def _synthesize_edge_tts(self, text: str, mood: str) -> str:
        """免费兜底 Edge-TTS：支持人设专属音色绑定、多音字纠错表、自动系统代理与 IPv4。"""
        edge_cfg = self._cfg.tts.get("edge_tts", {})
        persona = self._cfg.get_persona()
        vb = persona.get("voice_binding", {})
        bound_edge = str(vb.get("edge_voice", "")).strip() if isinstance(vb, dict) else ""

        voice_override = str(edge_cfg.get("voice_override", "")).strip()
        # 优先级：人设专属绑定音色 > 全局覆盖音色 > 人设默认音色
        voice = bound_edge or voice_override or str(persona.get("voice") or "zh-CN-YunjianNeural")

        base_offset = int(persona.get("rate_offset", "0") or 0)
        mood_rate_delta, pitch = EDGE_MOOD_PROSODY.get(mood, EDGE_MOOD_PROSODY["sarcastic"])
        total_rate = max(-35, min(40, base_offset + mood_rate_delta))
        rate_str = f"{total_rate:+d}%"

        # 仅在发给 edge_tts 合成前应用多音字替音表，不影响字幕与日志原文
        pmap = edge_cfg.get("pronunciation_map")
        effective_map = pmap if isinstance(pmap, dict) else DEFAULT_PRONUNCIATION_MAP
        tts_text = apply_pronunciation_map(text, effective_map)

        proxy = resolve_edge_proxy(edge_cfg)
        out_path = _make_unique_audio_path("mp3")
        asyncio.run(self._edge_save_file(tts_text, voice, rate_str, pitch, proxy, out_path))
        return out_path

    @staticmethod
    async def _edge_save_file(
        text: str,
        voice: str,
        rate: str,
        pitch: str,
        proxy: Optional[str],
        out_path: str,
    ) -> None:
        connector = aiohttp.TCPConnector(family=socket.AF_INET)
        try:
            communicate = edge_tts.Communicate(
                text=text,
                voice=voice,
                rate=rate,
                pitch=pitch,
                connector=connector,
                proxy=proxy,
                connect_timeout=5,
                receive_timeout=8,
                max_retries=1,
            )
            await communicate.save(out_path)
        finally:
            await connector.close()

    @staticmethod
    def _safe_remove(path: str) -> None:
        """兼容 Windows 文件句柄释放延迟的安全清理。"""
        for _ in range(6):
            try:
                if os.path.exists(path):
                    os.remove(path)
                return
            except OSError:
                time.sleep(0.05)
