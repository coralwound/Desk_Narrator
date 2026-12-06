"""导演大脑模块：多 AI 服务商双协议适配、60秒真实轨迹事实锚定、戏精台词生成与单轮文字反驳。"""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from typing import Any, Optional

try:
    import httpx
except ImportError:
    import httpx2 as httpx  # 兼容 openai 3.x 默认依赖的 httpx2

from openai import OpenAI

from config import AppConfig, ProviderConfig
from watcher import WindowInfo

logger = logging.getLogger("DeskNarrator.narrator")

VALID_MOODS = {"sarcastic", "exasperated", "dramatic", "smug"}
_MOOD_FALLBACK_MAP: dict[str, str] = {
    "calm": "smug",
    "shocked": "exasperated",
    "angry": "exasperated",
    "amused": "sarcastic",
}
ANTHROPIC_VERSION = "2023-06-01"

# 客服味 / AI 腔硬性禁词表
BANNED_CLICHE_WORDS = (
    "哎呀",
    "哈哈",
    "看来",
    "似乎",
    "打工人",
    "加油",
    "注意休息",
    "劳逸结合",
    "友情提示",
)

# 内置 5 条《史丹利的寓言》风格中文毒舌 Few-shot 范例（严格 15-32 字，带真实细节与停顿反差）
FEW_SHOT_EXAMPLES = """
【高水准输出范例（学习节奏、具体事实抓拍与停顿反差，严禁照抄原句或套用画面中不存在的细节）】
范例1（轨迹显示刚切到视频页）：
{"action": "SPEAK", "mood": "sarcastic", "style_instruction": "极度礼貌又阴阳怪气的播音腔，在省略号处故意停顿冷笑", "text": "真感人，在编辑器才待了十秒，他就决定去刷视频犒劳自己了……"}
范例2（轨迹明确记录狂删）：
{"action": "SPEAK", "mood": "exasperated", "style_instruction": "压抑着快被逼疯的崩溃感，前半句克制，后半句无奈轻叹", "text": "退格键此刻正在尖叫——这位天才又亲手埋葬了刚敲出来的一堆字。"}
范例3（轨迹明确记录高频切窗）：
{"action": "SPEAK", "mood": "dramatic", "style_instruction": "像舞台剧旁白一样庄重夸张，最后八个字突然收冷降调", "text": "十五秒切了六个窗口，他努力假装很忙……可惜连任务栏都没上当。"}
范例4（画面见到报错且轨迹记录发呆）：
{"action": "SPEAK", "mood": "smug", "style_instruction": "居高临下带着看热闹的得意语气，语速偏慢", "text": "他盯着那行红色报错发呆两分钟了，仿佛眼神够诚恳，代码就能自愈。"}
范例5（画面见到顶栏挤满标签页）：
{"action": "SPEAK", "mood": "sarcastic", "style_instruction": "温和绅士却暗藏嘲讽，破折号后压低声音像在耳边拆台", "text": "顶上挤了一排标签页——没错，我还在看着呢，他一个也没打算读完。"}
""".strip()

EVENT_DESCRIPTIONS: dict[str, str] = {
    "SLACKING_CAUGHT": "摸鱼抓包（前台窗口命中了用户的摸鱼黑名单）",
    "FRANTIC_DELETE": "疯狂删除/撤销（5秒内连续按 Backspace 或 Ctrl+Z 超过8次）",
    "RAPID_SWITCH": "高频切窗（15秒内连续切换窗口/标签页超过4次）",
    "LONG_IDLE": "长时间发呆（键鼠完全静止超过设定时长）",
    "TYPING_SETTLED": "刚结束一段连续打字并停顿下来",
    "WINDOW_SWITCH": "刚切换到了一个新的应用或浏览器标签页",
    "SCENE_CHANGE": "屏幕画面发生了较明显的视觉变化",
    "MANUAL_FORCE": "用户手动按下快捷键，主动点名让你立刻点评当前桌面",
}

_URL_RE = re.compile(
    r"(?:https?://[^\s，。！？、\"'）)】>]+|www\.[^\s，。！？、\"'）)】>]+|"
    r"\b(?:[a-z0-9-]+\.)+(?:com|cn|net|org|io|tv|cc|ai|app|dev|me|gg)(?:/[^\s，。！？、\"'）)】>]*)?)",
    re.IGNORECASE,
)
_SPEAKER_PREFIX_RE = re.compile(
    r"^\s*(?:【[^】]{1,10}】|\[[^\]]{1,10}\]|(?:旁白|解说|画外音|吐槽|Narrator|AI)\s*[:：\-—])\s*",
    re.IGNORECASE,
)
_ASTERISK_ACTION_RE = re.compile(r"\*[^*\n]{1,30}\*")
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E0-\U0001F1FF"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


@dataclass
class NarrationResult:
    """导演大脑的结构化输出。"""

    action: str  # "SPEAK" 或 "SKIP"
    mood: str  # "sarcastic" | "exasperated" | "dramatic" | "smug"
    style_instruction: str  # 给配音员的具体语气表演指导
    text: str
    failed: bool = False  # True 表示因 API 异常/未配 Key 降级（区别于模型主动 SKIP）


def sanitize_speech_text(raw: str, max_chars: int = 38) -> str:
    """将模型输出清洗为适合 TTS 朗读和字幕显示的简短中文台词（保留停顿标点，剥离杂质）。"""
    if not raw:
        return ""

    text = raw.strip()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    text = lines[0] if lines else ""

    text = _SPEAKER_PREFIX_RE.sub("", text)
    text = _URL_RE.sub("", text)
    text = _ASTERISK_ACTION_RE.sub("", text)
    text = _EMOJI_RE.sub("", text)
    text = text.strip().strip("“”\"'‘’「」")
    text = re.sub(r"\s+", " ", text).strip()

    if len(text) > max_chars:
        clipped = text[:max_chars]
        last_punct = max(
            clipped.rfind("。"),
            clipped.rfind("！"),
            clipped.rfind("？"),
            clipped.rfind("…"),
            clipped.rfind("，"),
        )
        if last_punct >= 14:
            text = clipped[: last_punct + 1]
        else:
            text = clipped.rstrip("，、；：—-") + "。"

    effective_chars = re.sub(r"[\s，。！？、；：…—\-,.!?;:]+", "", text)
    if len(effective_chars) < 4:
        return ""
    return text.strip()


def sanitize_style_instruction(raw: str) -> str:
    """清洗配音表演指导，控制在简短一句内。"""
    if not raw:
        return ""
    text = re.sub(r"\s+", " ", raw).strip().strip("“”\"'‘’")
    text = _EMOJI_RE.sub("", text)
    return text[:60].strip()


def _parse_llm_json(raw_content: str, *, max_chars: int = 36) -> NarrationResult:
    """容错解析模型最终正文返回的 JSON（兼容 Markdown 代码块包裹），失败时安全返回 SKIP。"""
    if not raw_content or not raw_content.strip():
        return NarrationResult(action="SKIP", mood="sarcastic", style_instruction="", text="")

    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_content, flags=re.IGNORECASE).strip()
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned, re.IGNORECASE)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    decoder = json.JSONDecoder()
    data: Optional[dict[str, Any]] = None
    fallback_dict: Optional[dict[str, Any]] = None
    search_pos = 0
    while True:
        brace_idx = cleaned.find("{", search_pos)
        if brace_idx == -1:
            break
        try:
            parsed, end_idx = decoder.raw_decode(cleaned, brace_idx)
            if isinstance(parsed, dict):
                if "action" in parsed:
                    data = parsed
                    break
                if fallback_dict is None:
                    fallback_dict = parsed
                search_pos = max(brace_idx + 1, end_idx)
                continue
        except json.JSONDecodeError:
            pass
        search_pos = brace_idx + 1

    if data is None:
        data = fallback_dict

    if data is None:
        logger.warning("模型返回未包含有效 JSON，已安全降级为 SKIP: %s", raw_content[:120])
        return NarrationResult(action="SKIP", mood="sarcastic", style_instruction="", text="")

    action = str(data.get("action", "SKIP")).strip().upper()
    if action != "SPEAK":
        return NarrationResult(action="SKIP", mood="sarcastic", style_instruction="", text="")

    mood = str(data.get("mood", "sarcastic")).strip().lower()
    if mood not in VALID_MOODS:
        mood = _MOOD_FALLBACK_MAP.get(mood, "sarcastic")

    clean_text = sanitize_speech_text(str(data.get("text", "")), max_chars=max_chars)
    if not clean_text:
        return NarrationResult(action="SKIP", mood=mood, style_instruction="", text="")

    style_instruction = sanitize_style_instruction(str(data.get("style_instruction", "")))
    return NarrationResult(
        action="SPEAK",
        mood=mood,
        style_instruction=style_instruction,
        text=clean_text,
    )


def _normalize_anthropic_url(base_url: str) -> str:
    """规范化 Anthropic 原生 Messages 接口地址，兼容只填域名或 /v1 的写法。"""
    url = base_url.strip().rstrip("/")
    if url.endswith("/messages"):
        return url
    if url.endswith("/v1"):
        return f"{url}/messages"
    return f"{url}/v1/messages"


class NarratorBrain:
    """桌面旁白导演大脑：支持双协议、60秒真实轨迹事实锚定与单轮文字反驳反击。"""

    def __init__(self, cfg: AppConfig) -> None:
        self._cfg = cfg
        self._client_lock = threading.Lock()
        self._openai_client: Optional[OpenAI] = None
        self._client_cache_key: Optional[tuple[str, str, float]] = None

    def _get_openai_client(self, provider: ProviderConfig) -> OpenAI:
        timeout_sec = float(self._cfg.request_timeout_sec)
        cache_key = (provider.base_url, provider.api_key, timeout_sec)
        with self._client_lock:
            if self._openai_client is None or self._client_cache_key != cache_key:
                self._openai_client = OpenAI(
                    base_url=provider.base_url,
                    api_key=provider.api_key or "ollama",
                    timeout=timeout_sec,
                )
                self._client_cache_key = cache_key
            return self._openai_client

    def _format_persona_examples(self, persona: dict[str, Any]) -> str:
        """优先拼装当前人设（内置或自定义）专属的 Few-shot 口癖范例，缺失时回落通用高水准范例。"""
        examples = persona.get("examples")
        if isinstance(examples, list):
            clean_examples = [str(item).strip() for item in examples if str(item).strip()][:3]
            if clean_examples:
                lines = [
                    "【当前人设专属口癖范例（优先模仿此语气与节奏，严禁照抄原句或编造画面中不存在的细节）】"
                ]
                for idx, ex in enumerate(clean_examples, start=1):
                    lines.append(
                        f'范例{idx}：{{"action": "SPEAK", "mood": "sarcastic", "style_instruction": "贴合{persona["name"]}人设的语气与停顿反差", "text": {json.dumps(ex, ensure_ascii=False)}}}'
                    )
                return "\n".join(lines)
        return FEW_SHOT_EXAMPLES

    def _build_system_prompt(self, use_vision: bool) -> str:
        persona = self._cfg.get_persona()
        mode_note = (
            "你会收到当前桌面截图、前台进程/窗口标题以及最近 60 秒真实操作轨迹。"
            if use_vision
            else "当前模型为纯文本模式（没有桌面截图），请仅依据前台窗口标题和最近 60 秒真实操作轨迹进行吐槽。"
        )
        banned_str = "、".join(BANNED_CLICHE_WORDS)
        examples_block = self._format_persona_examples(persona)
        return (
            f"你是桌面实时旁白工具 DeskNarrator（当前人设：{persona['name']}）。\n"
            f"{persona['style_prompt']}\n"
            f"{mode_note}\n\n"
            "【严格事实锚定铁律（严禁凭空瞎编）】\n"
            "- 你的吐槽必须严格锚定在“当前截图肉眼清晰可见的内容”或“60秒真实操作轨迹中明确记录的动作与停留时长”上。\n"
            "- 严禁编造轨迹里没发生过的动作（轨迹没写狂删就不能编删字，画面没看到报错或某网页就绝不臆造），也不要对看不清的文字瞎猜。\n"
            "- 如果画面与轨迹确实平淡无奇、找不到真实槽点，必须果断返回 SKIP，绝不靠胡编乱造凑笑点！\n\n"
            "【强制三步写词法（每句开口都必须执行）】\n"
            "第一步：从截图或 60 秒轨迹里挑出一个**真实发生的具体细节**（具体网页/文件名、停留秒数、切窗路线、可见报错、连续滚轮/狂删/发呆）；\n"
            "第二步：用符合当前人设的独特腔调把这件实事放大定性；\n"
            "第三步：精准补一刀，善用省略号“……”、破折号“——”和逗号制造停顿反差。\n\n"
            "【硬性输出规则】\n"
            "1. 全程简体中文、保持当前人设口吻，严禁以AI自居。\n"
            "2. 字数铁律：text 必须短平快、一针见血，严格控制在 **15–32 个汉字**。\n"
            f"3. 禁词表：严禁出现“{banned_str}”等客服味、鸡汤味或说教词；严禁 URL、“旁白：”前缀、emoji 或 *动作* 描写。\n"
            "4. style_instruction 写一句给配音员的具体中文语气指导。\n"
            "5. 只输出纯 JSON，不要任何解释：\n"
            '{"action": "SPEAK" | "SKIP", "mood": "sarcastic" | "exasperated" | "dramatic" | "smug", "style_instruction": "给配音员的一句具体语气指导", "text": "15-32字高讽刺台词"}\n\n'
            f"{examples_block}"
        )

    def _build_reply_system_prompt(self) -> str:
        persona = self._cfg.get_persona()
        banned_str = "、".join(BANNED_CLICHE_WORDS)
        examples = persona.get("examples")
        ex_hint = ""
        if isinstance(examples, list):
            clean_ex = [str(item).strip() for item in examples if str(item).strip()][:2]
            if clean_ex:
                ex_hint = "\n【参考人设口癖】\n" + "\n".join(f"- {item}" for item in clean_ex) + "\n"
        return (
            f"你是桌面实时旁白工具 DeskNarrator（当前人设：{persona['name']}）。\n"
            f"{persona['style_prompt']}\n"
            f"{ex_hint}\n"
            "【单轮对喷反击规则】\n"
            "1. 主角刚刚打字反驳了你的吐槽！请继续保持你的人设腔调（可以偶尔用第二人称“你”打破第四面墙回怼，或继续高傲拆台），"
            "结合【最近 60 秒真实操作轨迹】的铁证，优雅而毒舌地反击他的借口。\n"
            "2. 严格事实锚定：引用行为证据时只能引用轨迹里真实记录的内容，绝不编造。\n"
            "3. 本次为单轮必回反击，action 必须为 \"SPEAK\"，text 严格控制在 **15–34 个汉字**，一针见血。\n"
            f"4. 严禁出现“{banned_str}”、URL、角色前缀、emoji 或星号动作描写。\n"
            "5. 只输出纯 JSON：\n"
            '{"action": "SPEAK", "mood": "sarcastic" | "exasperated" | "dramatic" | "smug", "style_instruction": "给配音员的具体语气指导", "text": "15-34字毒舌反击"}'
        )

    def _build_user_text(
        self,
        *,
        event_type: str,
        event_detail: str,
        window: WindowInfo,
        trajectory: str,
        recent_lines: list[str],
        use_vision: bool,
    ) -> str:
        event_desc = EVENT_DESCRIPTIONS.get(event_type, event_type)
        history_block = (
            "\n".join(f"- {line}" for line in recent_lines[-5:])
            if recent_lines
            else "（暂无历史吐槽）"
        )
        force_hint = (
            "\n特别提示：本次为用户手动点名触发，请务必基于画面或轨迹里的真实细节吐槽一句，不要轻易 SKIP。"
            if event_type == "MANUAL_FORCE"
            else ""
        )
        ending = (
            "请严格基于附图可见事实与 60 秒真实轨迹决定 SPEAK 或 SKIP，仅输出 JSON（15-32字）。"
            if use_vision
            else "当前无附图，请严格基于窗口标题与 60 秒真实轨迹决定 SPEAK 或 SKIP，仅输出 JSON（15-32字）。"
        )
        return (
            f"【触发事件】{event_type}：{event_desc}\n"
            f"【事件补充】{event_detail or '无'}\n"
            f"【当前窗口】进程={window.process_name} | 标题={window.window_title or '（无标题）'}\n"
            f"【最近 60 秒真实操作轨迹（客观事实，严禁违背或瞎编）】\n{trajectory or '（暂无轨迹）'}\n"
            f"【最近 5 条吐槽历史（严禁重复类似意思或句式）】\n{history_block}"
            f"{force_hint}\n\n"
            f"{ending}"
        )

    def _call_openai_compat(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_text: str,
        image_b64: Optional[str],
    ) -> str:
        """通过标准 openai SDK 调用 OpenAI 兼容接口（透传非空 extra_body，不强传 response_format）。"""
        client = self._get_openai_client(provider)

        if image_b64:
            user_content: Any = [
                {"type": "text", "text": user_text},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"},
                },
            ]
        else:
            user_content = user_text

        effective_max_tokens = max(256, min(8192, int(self._cfg.max_tokens or 2048)))
        kwargs: dict[str, Any] = {
            "model": provider.model,
            "max_tokens": effective_max_tokens,
            "temperature": 0.9,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        if provider.extra_body:
            kwargs["extra_body"] = provider.extra_body

        response = client.chat.completions.create(**kwargs)
        content = response.choices[0].message.content if response.choices else ""
        if isinstance(content, list):
            return "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
                and part.get("type") in (None, "text", "output_text")
            )
        return str(content or "")

    def _call_anthropic(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_text: str,
        image_b64: Optional[str],
    ) -> str:
        """复用已有的 httpx / httpx2 调用 Anthropic 原生 Messages 接口。"""
        url = _normalize_anthropic_url(provider.base_url)
        headers = {
            "x-api-key": provider.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

        content_blocks: list[dict[str, Any]] = []
        if image_b64:
            content_blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": image_b64,
                    },
                }
            )
        content_blocks.append({"type": "text", "text": user_text})

        effective_max_tokens = max(256, min(8192, int(self._cfg.max_tokens or 2048)))
        payload: dict[str, Any] = {
            "model": provider.model,
            "max_tokens": effective_max_tokens,
            "temperature": 0.9,
            "system": system_prompt,
            "messages": [{"role": "user", "content": content_blocks}],
        }
        if provider.extra_body:
            payload.update(provider.extra_body)

        with httpx.Client(timeout=self._cfg.request_timeout_sec) as http_client:
            resp = http_client.post(url, headers=headers, json=payload)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Anthropic 接口返回 HTTP {resp.status_code}: {resp.text[:240]}"
                )
            body = resp.json()

        blocks = body.get("content", [])
        if not isinstance(blocks, list):
            return ""
        return "".join(
            str(block.get("text", ""))
            for block in blocks
            if isinstance(block, dict) and block.get("type") == "text"
        )

    def _dispatch_request(
        self,
        provider: ProviderConfig,
        system_prompt: str,
        user_text: str,
        image_b64: Optional[str],
    ) -> str:
        if provider.protocol == "anthropic":
            return self._call_anthropic(provider, system_prompt, user_text, image_b64)
        return self._call_openai_compat(provider, system_prompt, user_text, image_b64)

    def decide_and_narrate(
        self,
        *,
        event_type: str,
        event_detail: str,
        window: WindowInfo,
        image_b64: Optional[str],
        recent_lines: list[str],
        trajectory: str = "",
    ) -> NarrationResult:
        """结合截图与 60 秒真实轨迹生成旁白决策，任何异常安全降级为 SKIP。"""
        provider = self._cfg.get_active_provider()
        if not self._cfg.is_api_configured():
            logger.warning(
                "当前服务商 [%s] 尚未配置有效 api_key，请编辑 config.json 或在控制台配置",
                provider.provider_id,
            )
            return NarrationResult(
                action="SKIP", mood="sarcastic", style_instruction="", text="", failed=True
            )

        effective_image_b64 = image_b64 if (provider.supports_vision and image_b64) else None
        use_vision = effective_image_b64 is not None

        system_prompt = self._build_system_prompt(use_vision=use_vision)
        user_text = self._build_user_text(
            event_type=event_type,
            event_detail=event_detail,
            window=window,
            trajectory=trajectory,
            recent_lines=recent_lines,
            use_vision=use_vision,
        )

        try:
            raw_content = self._dispatch_request(
                provider, system_prompt, user_text, effective_image_b64
            )
            return _parse_llm_json(raw_content, max_chars=36)
        except Exception as exc:
            logger.error(
                "调用模型失败 [%s/%s]（已安全降级为 SKIP）: %s",
                provider.provider_id,
                provider.model,
                exc,
            )
            return NarrationResult(
                action="SKIP", mood="sarcastic", style_instruction="", text="", failed=True
            )

    def narrate_reply(
        self,
        *,
        user_reply: str,
        last_narration: str,
        window: WindowInfo,
        trajectory: str,
        recent_lines: list[str],
    ) -> NarrationResult:
        """针对用户的文字反驳进行单轮毒舌反击（纯文本高速响应，基于真实轨迹拆台）。"""
        provider = self._cfg.get_active_provider()
        if not self._cfg.is_api_configured():
            logger.warning("当前服务商 [%s] 未配置有效 api_key，无法生成反驳反击", provider.provider_id)
            return NarrationResult(
                action="SKIP", mood="sarcastic", style_instruction="", text="", failed=True
            )

        history_block = (
            "\n".join(f"- {line}" for line in recent_lines[-5:])
            if recent_lines
            else "（暂无）"
        )
        user_text = (
            f"【你刚才说过的旁白】{last_narration or '（刚上线还没来得及吐槽他）'}\n"
            f"【主角刚刚顶嘴反驳】{user_reply}\n"
            f"【当前前台窗口】进程={window.process_name} | 标题={window.window_title or '（无标题）'}\n"
            f"【最近 60 秒真实操作轨迹（客观铁证）】\n{trajectory or '（暂无轨迹）'}\n"
            f"【最近台词历史】\n{history_block}\n\n"
            "请以当前人设优雅毒舌地反击他这一句，仅输出严格 JSON。"
        )

        try:
            raw_content = self._dispatch_request(
                provider,
                self._build_reply_system_prompt(),
                user_text,
                None,
            )
            return _parse_llm_json(raw_content, max_chars=38)
        except Exception as exc:
            logger.error(
                "反驳反击模型调用失败 [%s/%s]: %s",
                provider.provider_id,
                provider.model,
                exc,
            )
            return NarrationResult(
                action="SKIP", mood="sarcastic", style_instruction="", text="", failed=True
            )
