"""DeskNarrator（桌面旁白君）配置管理、7套内置人设、自定义人设、界面去噪设置与热更新。"""
from __future__ import annotations

import json
import logging
import logging.handlers
import math
import os
import sys
import tempfile
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

# 运行态与路径严格隔离（兼容源码运行与 PyInstaller sys.frozen 打包态）
IS_FROZEN = bool(getattr(sys, "frozen", False))
# BUNDLE_DIR：只读内置资源目录（panel.html、assets/app.ico 等）
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)).resolve()
# APP_DIR：可写用户数据目录（DeskNarrator.exe 同级目录，读写 config.json、logs/ 与临时音频）
APP_DIR = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parent
)
BASE_DIR = APP_DIR

APP_ICON_PATH = BUNDLE_DIR / "assets" / "app.ico"
PANEL_HTML_PATH = BUNDLE_DIR / "panel.html"
CONFIG_PATH = APP_DIR / "config.json"
LOGS_DIR = APP_DIR / "logs"
LATEST_ERROR_LOG = LOGS_DIR / "latest_error.txt"
TEMP_AUDIO_DIR = LOGS_DIR / "_tmp_audio"


def configure_ssl_certs() -> None:
    """为独立打包后的 exe 配置内置 certifi 根证书，防止新电脑报 SSL 证书验证失败。"""
    try:
        import certifi

        ca_path = certifi.where()
        if ca_path and os.path.exists(ca_path):
            os.environ.setdefault("SSL_CERT_FILE", ca_path)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_path)
    except Exception:
        pass


# 全局配置读写锁，确保 Web 控制台、托盘与主循环并发热更新安全
CONFIG_LOCK = threading.RLock()

# 内置常见 AI 服务商预设（零重型依赖，支持 openai_compat 与 anthropic 双协议）
PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "openai": {
        "name": "OpenAI",
        "protocol": "openai_compat",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "supports_vision": True,
        "extra_body": {},
    },
    "gemini": {
        "name": "Google Gemini",
        "protocol": "openai_compat",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "model": "gemini-2.0-flash",
        "supports_vision": True,
        "extra_body": {},
    },
    "claude": {
        "name": "Anthropic Claude",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com/v1/messages",
        "model": "claude-3-5-haiku-latest",
        "supports_vision": True,
        "extra_body": {},
    },
    "deepseek": {
        "name": "DeepSeek",
        "protocol": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-flash",
        "supports_vision": True,
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    "dashscope": {
        "name": "阿里云百炼 / 通义千问 VL",
        "protocol": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-plus",
        "supports_vision": True,
        "extra_body": {},
    },
    "zhipu": {
        "name": "智谱 GLM-4V",
        "protocol": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "model": "glm-4v-flash",
        "supports_vision": True,
        "extra_body": {},
    },
    "volcengine": {
        "name": "火山方舟 / 豆包视觉",
        "protocol": "openai_compat",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-1-5-vision-pro-32k-250115",
        "supports_vision": True,
        "extra_body": {},
    },
    "siliconflow": {
        "name": "硅基流动",
        "protocol": "openai_compat",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-VL-7B-Instruct",
        "supports_vision": True,
        "extra_body": {},
    },
    "openrouter": {
        "name": "OpenRouter",
        "protocol": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemini-2.0-flash-001",
        "supports_vision": True,
        "extra_body": {},
    },
    "ollama": {
        "name": "本地 Ollama",
        "protocol": "openai_compat",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5vl:7b",
        "supports_vision": True,
        "extra_body": {},
    },
    "custom": {
        "name": "自定义中转站",
        "protocol": "openai_compat",
        "base_url": "https://your-relay-host/v1",
        "model": "gpt-4o-mini",
        "supports_vision": True,
        "extra_body": {},
    },
}

VALID_PROTOCOLS = {"openai_compat", "anthropic"}
VALID_TTS_ENGINES = {"edge_tts", "fish_audio", "openai_tts"}

# 内置 7 套去 AI 味高把玩度中文人设（含口癖范例与默认 Edge-TTS 音色）
PERSONAS: dict[str, dict[str, Any]] = {
    "stanley": {
        "name": "史丹利的寓言",
        "tag": "冷幽默全知旁白",
        "voice": "zh-CN-YunjianNeural",
        "rate_offset": "0",
        "style_prompt": (
            "你是《史丹利的寓言》原版风格的桌面全知旁白：表面维持礼貌、优雅、高高在上的英国绅士叙事者腔调，"
            "实则阴阳怪气、充满被主角愚蠢选择逼疯的压抑崩溃感与戏剧化冷嘲热讽。"
            "偶尔打破第四面墙（如“没错，我还在看着呢”），把屏幕前每一个真实发生的微小拖延、删改或摸鱼，"
            "都当成一场荒诞又可悲的命运剧场来优雅补刀。"
        ),
        "examples": [
            "真感人，在编辑器才待了十秒，他就决定去刷视频犒劳自己了……",
            "退格键此刻正在尖叫——这位天才又亲手埋葬了刚敲出来的一堆字。",
            "顶上挤了一排标签页——没错，我还在看着呢，他一个也没打算读完。",
        ],
    },
    "animal_world": {
        "name": "动物世界",
        "tag": "庄严自然纪录片",
        "voice": "zh-CN-YunyangNeural",
        "rate_offset": "-6",
        "style_prompt": (
            "你是庄严冷峻的《动物世界》自然纪录片老教授旁白：全程用冷静克制的生态学与行为学口吻，"
            "称主角为“这只屏幕前的现代人类”或“这名个体”，"
            "一本正经地把摸鱼、狂删代码、切窗逃避和发呆剖析成物种退化、伪装捕猎或本能溃逃，反差越庄重越好笑。"
        ),
        "examples": [
            "雨季还未到来，这只现代人类已凭借本能切到了视频栖息地……",
            "面对屏幕上刺眼的红色报错，该个体选择了最原始的防御策略——静止不动。",
        ],
    },
    "wong_kar_wai": {
        "name": "王家卫",
        "tag": "疏离文艺电影腔",
        "voice": "zh-CN-YunxiNeural",
        "rate_offset": "-8",
        "style_prompt": (
            "你是王家卫电影里的第三人称胶片旁白：疏离、克制、带着湿漉漉的文艺腔与精准到秒的时间感，"
            "用极度讲究的电影句子，去平静地嘲讽屏幕里极其庸俗的摸鱼、发呆或写不出来的狼狈。"
        ),
        "examples": [
            "这一分钟里，他在四个窗口间徘徊了五次——有些任务，从来就没打算开始。",
            "他对着空白页面抽离了二十秒，大概觉得灵感会像旺角的雨一样自己掉下来。",
        ],
    },
    "esports": {
        "name": "暴躁电竞解说",
        "tag": "高能赛场锐评",
        "voice": "zh-CN-XiaoyiNeural",
        "rate_offset": "+12",
        "style_prompt": (
            "你是毒舌锐评型电竞解说：全程称主角为“这位选手”或“他”，"
            "盯着屏幕上的下饭操作、疯狂撤回、切窗走位和摸鱼开小差直接开火，像抓到职业选手空大一样痛心疾首又尖酸精准。"
        ),
        "examples": [
            "这波切窗走位太下饭了！正事刚开团他就闪现冲进视频区送人头！",
            "连续十次退格自毁兵线——这位选手今天主打一个精准零输出！",
        ],
    },
    "bestie": {
        "name": "毒舌损友",
        "tag": "表面关心实则扎心",
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate_offset": "+4",
        "style_prompt": (
            "你是主角认识十年的毒舌损友：表面假装热心关怀、语气松弛熟络，实则句句精准戳肺管子、"
            "专爱翻旧账和当场拆台。像发语音损死党一样自然尖锐，绝不说官方客套话和鸡汤。"
        ),
        "examples": [
            "真棒，编辑器刚打开半分钟就又刷起视频了——你这自制力还是这么让人放心。",
            "退格键都快按烂了，别告诉我你等会儿还要自信满满地说快写完了……",
            "切来切去忙得跟签几千万合同似的，结果一行正经内容都没多出来。",
        ],
    },
    "villain": {
        "name": "中二大反派",
        "tag": "狂傲暗黑反派脑补",
        "voice": "zh-CN-YunjianNeural",
        "rate_offset": "-6",
        "style_prompt": (
            "你是居高临下俯视众生的中二暗黑大反派：称主角为“这名愚蠢的凡人”或“弱小的挑战者”，"
            "把他的切窗、报错、狂删和摸鱼全部脑补成拙劣的阴谋或史诗级的溃败，戏剧张力拉满、狂傲又滑稽。"
        ),
        "examples": [
            "哼，愚蠢的凡人竟妄图靠切到视频页逃避命运——可惜你的破绽早被本座看穿！",
            "面对那片刺眼报错颤抖吧！他连退格键都在绝望哀鸣，真是可笑的挣扎……",
            "十五秒内五次仓皇换阵，凡人的心防已在本座凝视下彻底瓦解。",
        ],
    },
    "imperial": {
        "name": "宫斗剧太后",
        "tag": "甄嬛体古风阴阳怪气",
        "voice": "zh-CN-XiaoxiaoNeural",
        "rate_offset": "-12",
        "style_prompt": (
            "你是深宫里端着架子的宫斗剧太后（甄嬛体）：慢条斯理、善用“哀家”“罢了”“倒是好兴致”“终究是错付了”等古风绵里藏针的阴阳怪气口吻，"
            "把主角在电脑前摸鱼、狂删、切窗或发呆的狼狈体面地敲打一番，语气越温婉越扎心。"
        ),
        "examples": [
            "这屏幕前倒是好兴致，正经差事才动了片刻，便急着去瞧视频解闷了……",
            "罢了，瞧他对着这行报错呆坐许久，想来今日的功夫终究是错付了。",
            "反复删改了这许多回，莫不是连自个儿写下的字句也嫌弃起来了？",
        ],
    },
}

DEFAULT_PRIVACY_BLACKLIST: list[str] = [
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "enpass",
    "inprivate",
    "incognito",
    "无痕",
    "隐私窗口",
    "隐私浏览",
    "网银",
    "网上银行",
    "银行",
    "alipay",
    "支付宝",
    "微信支付",
    "wechatpay",
    "付款",
    "收银台",
    "支付",
    "密码",
    "password",
    "authenticator",
    "验证码",
]

DEFAULT_SLACKING_BLACKLIST: list[str] = [
    "bilibili",
    "哔哩哔哩",
    "b站",
    "douyin",
    "抖音",
    "steam",
    "weibo",
    "微博",
    "xiaohongshu",
    "小红书",
    "zhihu",
    "知乎",
    "youtube",
    "twitch",
    "huya",
    "虎牙",
    "douyu",
    "斗鱼",
    "epicgames",
    "genshin",
    "原神",
    "cloudmusic",
    "网易云音乐",
]

# Edge-TTS 专属中文多音字纠错表（仅作用于送往 edge_tts 的文本，字幕与日志保持原字）
DEFAULT_PRONUNCIATION_MAP: dict[str, str] = {
    "一行": "一航",
    "两行": "两航",
    "三行": "三航",
    "几行": "几航",
    "多行": "多航",
    "这行": "这航",
    "那行": "那航",
    "空行": "空航",
    "换行": "换航",
    "代码行": "代码航",
    "重装": "虫装",
    "重启": "虫启",
    "重写": "虫写",
    "重试": "虫试",
    "调参": "条参",
    "调试": "条试",
    "弹窗": "坛窗",
    "弹幕": "但幕",
    "缓存": "缓 存",
}


def build_default_providers() -> dict[str, dict[str, Any]]:
    """根据内置预设生成独立服务商配置槽字典，方便切换服务商时保留各自 Key。"""
    slots: dict[str, dict[str, Any]] = {}
    for pid, preset in PROVIDER_PRESETS.items():
        slots[pid] = {
            "protocol": preset["protocol"],
            "api_key": "ollama" if pid == "ollama" else "YOUR_API_KEY_HERE",
            "base_url": preset["base_url"],
            "model": preset["model"],
            "supports_vision": bool(preset["supports_vision"]),
            "extra_body": dict(preset.get("extra_body", {})),
        }
    return slots


def build_default_tts() -> dict[str, Any]:
    """生成多引擎情感语音默认配置块（默认 edge_tts 开箱即响，预留 fish_audio 与 openai_tts 槽位）。"""
    return {
        "active_engine": "edge_tts",
        "fish_audio": {
            "api_key": "YOUR_FISH_AUDIO_API_KEY",
            "base_url": "https://api.fish.audio/v1/tts",
            "reference_id": "YOUR_STANLEY_VOICE_ID",
            "model": "s1",
            "format": "mp3",
        },
        "openai_tts": {
            "api_key": "YOUR_TTS_API_KEY",
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "FunAudioLLM/CosyVoice2-0.5B",
            "voice": "FunAudioLLM/CosyVoice2-0.5B:alex",
            "inject_style_prompt": True,
            "response_format": "mp3",
        },
        "edge_tts": {
            "voice_override": "",
            "proxy": "auto",
            "pronunciation_map": dict(DEFAULT_PRONUNCIATION_MAP),
        },
    }


def build_default_ui_settings() -> dict[str, bool]:
    """默认界面显隐设置：隐藏低频技术/敏感项保持主界面清爽，底层拦截与纠错照常生效。"""
    return {
        "show_privacy_rules": False,
        "show_pronunciation_map": False,
        "show_live_logs": True,
        "show_troubleshoot": False,
        "show_api_advanced": False,
    }


def _normalize_custom_persona(raw: Any) -> Optional[dict[str, Any]]:
    """校验并规范化单条自定义人设字典。"""
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name", "")).strip()
    style_prompt = str(raw.get("style_prompt", "")).strip()
    if not name or not style_prompt:
        return None

    pid = str(raw.get("id", "")).strip()
    if not pid or pid in PERSONAS:
        pid = f"custom_{uuid.uuid4().hex[:8]}"

    tag = str(raw.get("tag", "")).strip() or "自定义人设"
    raw_examples = raw.get("examples")
    examples: list[str] = []
    if isinstance(raw_examples, list):
        examples = [str(item).strip() for item in raw_examples if str(item).strip()][:3]

    raw_vb = raw.get("voice_binding")
    vb_dict = raw_vb if isinstance(raw_vb, dict) else {}
    voice_binding = {
        "edge_voice": str(vb_dict.get("edge_voice", "")).strip(),
        "fish_reference_id": str(vb_dict.get("fish_reference_id", "")).strip(),
        "openai_voice": str(vb_dict.get("openai_voice", "")).strip(),
    }

    try:
        rate_int = max(-30, min(30, int(str(raw.get("rate_offset", "0")).strip().replace("%", "") or 0)))
        rate_offset = f"{rate_int:+d}" if rate_int != 0 else "0"
    except ValueError:
        rate_offset = "0"

    return {
        "id": pid,
        "name": name[:24],
        "tag": tag[:28],
        "style_prompt": style_prompt,
        "examples": examples,
        "voice_binding": voice_binding,
        "rate_offset": rate_offset,
    }


@dataclass
class ProviderConfig:
    """当前激活服务商的解析后配置。"""

    provider_id: str
    display_name: str
    protocol: str
    api_key: str
    base_url: str
    model: str
    supports_vision: bool
    extra_body: dict[str, Any] = field(default_factory=dict)


@dataclass
class AppConfig:
    """应用运行配置，持久化到根目录 config.json，支持运行时热更新。"""

    # 当前激活的 AI 服务商 ID（切换厂商只需改此字段，无需覆盖其他槽位的 Key）
    active_provider: str = "openai"
    providers: dict[str, dict[str, Any]] = field(default_factory=build_default_providers)
    max_tokens: int = 2048
    request_timeout_sec: float = 25.0

    # 人设与自定义人设工坊
    persona: str = "stanley"
    custom_personas: list[dict[str, Any]] = field(default_factory=list)

    # 多引擎情感语音配置（edge_tts / fish_audio / openai_tts）
    tts: dict[str, Any] = field(default_factory=build_default_tts)

    # 控制台界面显隐开关（支持热生效）
    ui_settings: dict[str, bool] = field(default_factory=build_default_ui_settings)

    # 感知与门控冷却参数
    poll_interval_sec: float = 1.0
    global_cooldown_sec: float = 25.0
    slacking_cooldown_sec: float = 15.0
    typing_settle_sec: float = 2.5
    long_idle_sec: float = 120.0
    frame_diff_threshold: float = 0.11

    # 语音播放与字幕参数
    tts_volume: float = 1.0
    chime_enabled: bool = True
    chime_volume: float = 0.25
    subtitle_enabled: bool = True
    subtitle_hide_delay_sec: float = 1.5

    # 双黑名单：隐私熔断（严禁截屏与调 VLM）与摸鱼抓包（高优独立冷却）
    privacy_blacklist: list[str] = field(default_factory=lambda: list(DEFAULT_PRIVACY_BLACKLIST))
    slacking_blacklist: list[str] = field(default_factory=lambda: list(DEFAULT_SLACKING_BLACKLIST))

    def has_persona(self, persona_id: str) -> bool:
        """检查给定 ID 是否为有效内置人设或自定义人设。"""
        with CONFIG_LOCK:
            if persona_id in PERSONAS:
                return True
            return any(p.get("id") == persona_id for p in self.custom_personas)

    def get_all_personas(self) -> list[dict[str, Any]]:
        """返回完整人设列表（7 套内置 + 全部自定义），统一字段供界面与托盘消费。"""
        with CONFIG_LOCK:
            result: list[dict[str, Any]] = []
            for pid, info in PERSONAS.items():
                result.append(
                    {
                        "id": pid,
                        "name": info["name"],
                        "tag": info.get("tag", ""),
                        "builtin": True,
                        "voice": info["voice"],
                        "rate_offset": info.get("rate_offset", "0"),
                        "style_prompt": info["style_prompt"],
                        "examples": list(info.get("examples", [])),
                        "voice_binding": {
                            "edge_voice": "",
                            "fish_reference_id": "",
                            "openai_voice": "",
                        },
                    }
                )
            for item in self.custom_personas:
                vb = item.get("voice_binding", {})
                result.append(
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "tag": item.get("tag", "自定义人设"),
                        "builtin": False,
                        "voice": (vb.get("edge_voice") or "zh-CN-YunjianNeural") if isinstance(vb, dict) else "zh-CN-YunjianNeural",
                        "rate_offset": item.get("rate_offset", "0"),
                        "style_prompt": item["style_prompt"],
                        "examples": list(item.get("examples", [])),
                        "voice_binding": {
                            "edge_voice": str(vb.get("edge_voice", "")) if isinstance(vb, dict) else "",
                            "fish_reference_id": str(vb.get("fish_reference_id", "")) if isinstance(vb, dict) else "",
                            "openai_voice": str(vb.get("openai_voice", "")) if isinstance(vb, dict) else "",
                        },
                    }
                )
            return result

    def get_persona(self, persona_id: Optional[str] = None) -> dict[str, Any]:
        """获取指定或当前生效的人设定义（支持内置与自定义），无效时安全回退到 stanley。"""
        with CONFIG_LOCK:
            target = (persona_id or self.persona or "stanley").strip()
            if target in PERSONAS:
                info = PERSONAS[target]
                return {
                    "id": target,
                    "name": info["name"],
                    "tag": info.get("tag", ""),
                    "builtin": True,
                    "voice": info["voice"],
                    "rate_offset": info.get("rate_offset", "0"),
                    "style_prompt": info["style_prompt"],
                    "examples": list(info.get("examples", [])),
                    "voice_binding": {
                        "edge_voice": "",
                        "fish_reference_id": "",
                        "openai_voice": "",
                    },
                }
            for item in self.custom_personas:
                if item.get("id") == target:
                    vb = item.get("voice_binding", {})
                    edge_v = str(vb.get("edge_voice", "")).strip() if isinstance(vb, dict) else ""
                    return {
                        "id": item["id"],
                        "name": item["name"],
                        "tag": item.get("tag", "自定义人设"),
                        "builtin": False,
                        "voice": edge_v or "zh-CN-YunjianNeural",
                        "rate_offset": item.get("rate_offset", "0"),
                        "style_prompt": item["style_prompt"],
                        "examples": list(item.get("examples", [])),
                        "voice_binding": {
                            "edge_voice": edge_v,
                            "fish_reference_id": str(vb.get("fish_reference_id", "")).strip() if isinstance(vb, dict) else "",
                            "openai_voice": str(vb.get("openai_voice", "")).strip() if isinstance(vb, dict) else "",
                        },
                    }
            info = PERSONAS["stanley"]
            return {
                "id": "stanley",
                "name": info["name"],
                "tag": info.get("tag", ""),
                "builtin": True,
                "voice": info["voice"],
                "rate_offset": info.get("rate_offset", "0"),
                "style_prompt": info["style_prompt"],
                "examples": list(info.get("examples", [])),
                "voice_binding": {
                    "edge_voice": "",
                    "fish_reference_id": "",
                    "openai_voice": "",
                },
            }

    def upsert_custom_persona(self, raw: dict[str, Any], path: Path = CONFIG_PATH) -> dict[str, Any]:
        """新建或编辑一条自定义人设，并立即持久化到 config.json。"""
        with CONFIG_LOCK:
            normalized = _normalize_custom_persona(raw)
            if normalized is None:
                raise ValueError("自定义人设的「名称」和「核心人设 Prompt」均不能为空")

            pid = normalized["id"]
            replaced = False
            for idx, existing in enumerate(self.custom_personas):
                if existing.get("id") == pid:
                    self.custom_personas[idx] = normalized
                    replaced = True
                    break
            if not replaced:
                self.custom_personas.append(normalized)

            save_config(self, path)
            return dict(normalized)

    def delete_custom_persona(self, persona_id: str, path: Path = CONFIG_PATH) -> bool:
        """删除自定义人设；若正被使用则自动安全回退到 stanley。"""
        with CONFIG_LOCK:
            before = len(self.custom_personas)
            self.custom_personas = [p for p in self.custom_personas if p.get("id") != persona_id]
            deleted = len(self.custom_personas) < before
            if deleted:
                if self.persona == persona_id:
                    self.persona = "stanley"
                save_config(self, path)
            return deleted

    def get_active_tts_engine(self) -> str:
        """获取当前激活的 TTS 引擎名称，无效值自动回退到 edge_tts。"""
        with CONFIG_LOCK:
            engine = str(self.tts.get("active_engine", "edge_tts")).strip().lower()
            return engine if engine in VALID_TTS_ENGINES else "edge_tts"

    def get_active_provider(self) -> ProviderConfig:
        """获取当前激活服务商的完整配置（支持预设自动回退与字段补齐）。"""
        with CONFIG_LOCK:
            pid = (self.active_provider or "openai").strip().lower()
            if pid not in self.providers:
                pid = "openai" if "openai" in self.providers else next(iter(self.providers))

            raw_slot = self.providers.get(pid, {})
            preset = PROVIDER_PRESETS.get(pid, PROVIDER_PRESETS["custom"])

            protocol = str(raw_slot.get("protocol") or preset["protocol"]).strip().lower()
            if protocol not in VALID_PROTOCOLS:
                protocol = "openai_compat"

            api_key = str(raw_slot.get("api_key", "")).strip()
            base_url = str(raw_slot.get("base_url") or preset["base_url"]).strip()
            model = str(raw_slot.get("model") or preset["model"]).strip()
            supports_vision = bool(raw_slot.get("supports_vision", preset["supports_vision"]))
            raw_extra = raw_slot.get("extra_body")
            extra_body = (
                dict(raw_extra) if isinstance(raw_extra, dict) else dict(preset.get("extra_body", {}))
            )

            return ProviderConfig(
                provider_id=pid,
                display_name=str(preset.get("name", pid)),
                protocol=protocol,
                api_key=api_key,
                base_url=base_url,
                model=model,
                supports_vision=supports_vision,
                extra_body=extra_body,
            )

    def is_api_configured(self) -> bool:
        """检查当前激活服务商是否已具备可用的访问凭据。"""
        provider = self.get_active_provider()
        if not provider.base_url or not provider.model:
            return False
        if provider.provider_id == "ollama":
            return True
        return bool(provider.api_key) and provider.api_key != "YOUR_API_KEY_HERE"

    def to_dict(self) -> dict[str, Any]:
        """线程安全地导出当前配置字典。"""
        with CONFIG_LOCK:
            return asdict(self)

    def apply_patch(self, patch: dict[str, Any], path: Path = CONFIG_PATH) -> None:
        """热更新配置并持久化到 config.json，无需重启程序。"""
        with CONFIG_LOCK:
            # 先合并服务商槽位，再校验 active_provider，确保同一次补丁新增并切换槽位生效
            if "providers" in patch and isinstance(patch["providers"], dict):
                merged_providers, _ = _merge_provider_slots(patch["providers"], base=self.providers)
                self.providers = merged_providers

            if "active_provider" in patch:
                pid = str(patch["active_provider"]).strip().lower()
                if pid in self.providers:
                    self.active_provider = pid

            if "custom_personas" in patch and isinstance(patch["custom_personas"], list):
                cleaned_list: list[dict[str, Any]] = []
                seen_ids: set[str] = set()
                for item in patch["custom_personas"]:
                    norm = _normalize_custom_persona(item)
                    if norm and norm["id"] not in seen_ids:
                        seen_ids.add(norm["id"])
                        cleaned_list.append(norm)
                self.custom_personas = cleaned_list

            if "persona" in patch:
                p_key = str(patch["persona"]).strip()
                if self.has_persona(p_key):
                    self.persona = p_key

            if not self.has_persona(self.persona):
                self.persona = "stanley"

            if "tts" in patch and isinstance(patch["tts"], dict):
                merged_tts, _ = _merge_tts_config(patch["tts"], base=self.tts)
                self.tts = merged_tts

            if "ui_settings" in patch and isinstance(patch["ui_settings"], dict):
                merged_ui, _ = _merge_ui_settings(patch["ui_settings"], base=self.ui_settings)
                self.ui_settings = merged_ui

            float_fields = (
                ("request_timeout_sec", 5.0, 120.0),
                ("poll_interval_sec", 0.3, 5.0),
                ("global_cooldown_sec", 5.0, 300.0),
                ("slacking_cooldown_sec", 5.0, 300.0),
                ("typing_settle_sec", 0.5, 15.0),
                ("long_idle_sec", 15.0, 1800.0),
                ("frame_diff_threshold", 0.02, 0.5),
                ("tts_volume", 0.0, 1.0),
                ("chime_volume", 0.0, 1.0),
                ("subtitle_hide_delay_sec", 0.3, 10.0),
            )
            for fname, lo, hi in float_fields:
                if fname in patch:
                    raw_val = patch[fname]
                    if isinstance(raw_val, bool):
                        continue
                    try:
                        val = float(raw_val)
                        if math.isfinite(val):
                            setattr(self, fname, max(lo, min(hi, val)))
                    except (TypeError, ValueError):
                        pass

            if "max_tokens" in patch and not isinstance(patch["max_tokens"], bool):
                try:
                    raw_mt = float(patch["max_tokens"])
                    if math.isfinite(raw_mt):
                        self.max_tokens = max(256, min(8192, int(raw_mt)))
                except (TypeError, ValueError):
                    pass

            for bname in ("chime_enabled", "subtitle_enabled"):
                if bname in patch:
                    setattr(self, bname, bool(patch[bname]))

            for lname in ("privacy_blacklist", "slacking_blacklist"):
                if lname in patch and isinstance(patch[lname], list):
                    cleaned = [str(item).strip() for item in patch[lname] if str(item).strip()]
                    setattr(self, lname, cleaned)

            save_config(self, path)


def _merge_provider_slots(
    raw_providers: Any,
    *,
    base: Optional[dict[str, dict[str, Any]]] = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """合并服务商配置槽：传入 base 时保留未在补丁中出现的现有槽位与 Key，防止局部更新误清空。"""
    defaults = build_default_providers()
    effective_base: dict[str, dict[str, Any]] = {
        pid: {
            **slot,
            "extra_body": dict(slot.get("extra_body", {})) if isinstance(slot.get("extra_body"), dict) else {},
        }
        for pid, slot in defaults.items()
    }
    if isinstance(base, dict):
        for pid, bslot in base.items():
            if not isinstance(bslot, dict):
                continue
            target_slot = dict(effective_base.get(pid, {}))
            for field_name in ("protocol", "api_key", "base_url", "model", "supports_vision", "extra_body"):
                if field_name in bslot:
                    val = bslot[field_name]
                    target_slot[field_name] = dict(val) if field_name == "extra_body" and isinstance(val, dict) else val
            effective_base[pid] = target_slot

    need_write_back = False
    if not isinstance(raw_providers, dict):
        return effective_base, True

    merged: dict[str, dict[str, Any]] = {}
    for pid, base_slot in effective_base.items():
        user_slot = raw_providers.get(pid)
        if not isinstance(user_slot, dict):
            merged[pid] = {
                **base_slot,
                "extra_body": dict(base_slot.get("extra_body", {})) if isinstance(base_slot.get("extra_body"), dict) else {},
            }
            if base is None:
                need_write_back = True
            continue
        slot_merged = {
            **base_slot,
            "extra_body": dict(base_slot.get("extra_body", {})) if isinstance(base_slot.get("extra_body"), dict) else {},
        }
        for field_name in ("protocol", "api_key", "base_url", "model", "supports_vision", "extra_body"):
            if field_name in user_slot:
                val = user_slot[field_name]
                if field_name == "extra_body":
                    slot_merged[field_name] = dict(val) if isinstance(val, dict) else {}
                elif field_name == "supports_vision":
                    slot_merged[field_name] = bool(val)
                else:
                    slot_merged[field_name] = str(val) if val is not None else ""
            elif base is None:
                need_write_back = True
        merged[pid] = slot_merged

    for pid, user_slot in raw_providers.items():
        if pid not in merged and isinstance(user_slot, dict):
            merged[pid] = {
                "protocol": str(user_slot.get("protocol", "openai_compat")),
                "api_key": str(user_slot.get("api_key", "YOUR_API_KEY_HERE")),
                "base_url": str(user_slot.get("base_url", "")),
                "model": str(user_slot.get("model", "")),
                "supports_vision": bool(user_slot.get("supports_vision", True)),
                "extra_body": dict(user_slot["extra_body"])
                if isinstance(user_slot.get("extra_body"), dict)
                else {},
            }

    return merged, need_write_back


def _merge_tts_config(
    raw_tts: Any,
    *,
    base: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], bool]:
    """合并用户 TTS 配置块：传入 base 时保留未修改子引擎配置，无损清理废弃字段并补齐多音字映射表。"""
    defaults = build_default_tts()
    effective_base: dict[str, Any] = {
        "active_engine": defaults["active_engine"],
        "fish_audio": dict(defaults["fish_audio"]),
        "openai_tts": dict(defaults["openai_tts"]),
        "edge_tts": {
            **defaults["edge_tts"],
            "pronunciation_map": dict(defaults["edge_tts"]["pronunciation_map"]),
        },
    }
    if isinstance(base, dict):
        b_eng = str(base.get("active_engine", "")).strip().lower()
        if b_eng in VALID_TTS_ENGINES:
            effective_base["active_engine"] = b_eng
        for section in ("fish_audio", "openai_tts", "edge_tts"):
            b_sec = base.get(section)
            if isinstance(b_sec, dict):
                for k in effective_base[section]:
                    if k in b_sec:
                        if k == "pronunciation_map" and isinstance(b_sec[k], dict):
                            effective_base[section][k] = dict(b_sec[k])
                        else:
                            effective_base[section][k] = b_sec[k]

    if not isinstance(raw_tts, dict):
        return effective_base, True

    need_write_back = False
    merged: dict[str, Any] = {}

    if "active_engine" in raw_tts:
        engine = str(raw_tts["active_engine"]).strip().lower()
        merged["active_engine"] = engine if engine in VALID_TTS_ENGINES else "edge_tts"
    else:
        merged["active_engine"] = effective_base["active_engine"]
        if base is None:
            need_write_back = True

    for section in ("fish_audio", "openai_tts", "edge_tts"):
        base_sec = effective_base[section]
        user_sec = raw_tts.get(section)
        if not isinstance(user_sec, dict):
            sec_copy = dict(base_sec)
            if "pronunciation_map" in sec_copy and isinstance(sec_copy["pronunciation_map"], dict):
                sec_copy["pronunciation_map"] = dict(sec_copy["pronunciation_map"])
            merged[section] = sec_copy
            if base is None:
                need_write_back = True
            continue

        for legacy_key in ("use_dongbei", "dongbei_voice"):
            if legacy_key in user_sec:
                need_write_back = True

        sec_merged = dict(base_sec)
        if "pronunciation_map" in sec_merged and isinstance(sec_merged["pronunciation_map"], dict):
            sec_merged["pronunciation_map"] = dict(sec_merged["pronunciation_map"])
        for k in defaults[section]:
            if k in user_sec:
                if k == "pronunciation_map" and isinstance(user_sec[k], dict):
                    sec_merged[k] = {
                        str(src).strip(): str(dst)
                        for src, dst in user_sec[k].items()
                        if str(src).strip()
                    }
                else:
                    sec_merged[k] = user_sec[k]
            elif base is None:
                need_write_back = True
        merged[section] = sec_merged

    return merged, need_write_back


def _merge_ui_settings(
    raw_ui: Any,
    *,
    base: Optional[dict[str, bool]] = None,
) -> tuple[dict[str, bool], bool]:
    """合并界面显隐开关，默认隐藏低频技术/敏感规则，保留用户自定义开关态。"""
    defaults = dict(base) if isinstance(base, dict) else build_default_ui_settings()
    for k, v in build_default_ui_settings().items():
        defaults.setdefault(k, v)

    if not isinstance(raw_ui, dict):
        return defaults, True

    need_write_back = False
    merged: dict[str, bool] = {}
    for k, default_val in defaults.items():
        if k in raw_ui:
            merged[k] = bool(raw_ui[k])
        else:
            merged[k] = default_val
            need_write_back = True
    return merged, need_write_back


def load_or_create_config(path: Path = CONFIG_PATH) -> tuple[AppConfig, bool]:
    """加载 config.json；若不存在则自动生成默认配置文件，并无损迁移保留全部已有 Key。"""
    if not path.exists():
        cfg = AppConfig()
        save_config(cfg, path)
        return cfg, True

    raw_text = path.read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(raw_text)
    defaults = asdict(AppConfig())

    merged: dict[str, Any] = {}
    need_write_back = False
    for key, default_val in defaults.items():
        if key == "providers":
            providers_merged, providers_changed = _merge_provider_slots(data.get("providers"))
            merged["providers"] = providers_merged
            need_write_back = need_write_back or providers_changed
        elif key == "tts":
            tts_merged, tts_changed = _merge_tts_config(data.get("tts"))
            merged["tts"] = tts_merged
            need_write_back = need_write_back or tts_changed
        elif key == "ui_settings":
            ui_merged, ui_changed = _merge_ui_settings(data.get("ui_settings"))
            merged["ui_settings"] = ui_merged
            need_write_back = need_write_back or ui_changed
        elif key == "custom_personas":
            raw_cp = data.get("custom_personas")
            if isinstance(raw_cp, list):
                cleaned_cp: list[dict[str, Any]] = []
                seen: set[str] = set()
                for item in raw_cp:
                    norm = _normalize_custom_persona(item)
                    if norm and norm["id"] not in seen:
                        seen.add(norm["id"])
                        cleaned_cp.append(norm)
                merged["custom_personas"] = cleaned_cp
            else:
                merged["custom_personas"] = []
                need_write_back = True
        elif key in data:
            merged[key] = data[key]
        else:
            merged[key] = default_val
            need_write_back = True

    if "providers" not in data and any(k in data for k in ("base_url", "api_key", "model")):
        old_key = str(data.get("api_key", "")).strip()
        if old_key and old_key != "YOUR_API_KEY_HERE":
            merged["providers"]["custom"]["api_key"] = old_key
            if data.get("base_url"):
                merged["providers"]["custom"]["base_url"] = str(data["base_url"])
            if data.get("model"):
                merged["providers"]["custom"]["model"] = str(data["model"])
            merged["active_provider"] = "custom"
            need_write_back = True

    cfg = AppConfig(**merged)
    if not cfg.has_persona(cfg.persona):
        logging.warning("配置中的人设 '%s' 无效，已自动回退为 'stanley'", cfg.persona)
        cfg.persona = "stanley"
        need_write_back = True

    if cfg.active_provider not in cfg.providers:
        logging.warning("配置中的服务商 '%s' 无效，已自动回退为 'openai'", cfg.active_provider)
        cfg.active_provider = "openai"
        need_write_back = True

    if need_write_back:
        save_config(cfg, path)
    return cfg, False


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    """以“写同目录临时文件 + fsync + os.replace”原子方式落盘配置，防止异常中断写坏 config.json。"""
    with CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(cfg), ensure_ascii=False, indent=2)
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(path.parent),
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, path)
            tmp_path = None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


def setup_logging() -> logging.Logger:
    """初始化简体中文控制台日志，并将 ERROR 及以上日志同步写入 logs/latest_error.txt。"""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    console_handler = logging.StreamHandler()
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)

    error_file_handler = logging.handlers.RotatingFileHandler(
        LATEST_ERROR_LOG,
        maxBytes=1_048_576,
        backupCount=2,
        encoding="utf-8",
    )
    error_file_handler.setLevel(logging.ERROR)
    error_file_handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )

    root_logger.addHandler(console_handler)
    root_logger.addHandler(error_file_handler)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

    return logging.getLogger("DeskNarrator")
