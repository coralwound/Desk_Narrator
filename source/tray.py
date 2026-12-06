"""Windows 系统托盘模块：统一加载原创 app.ico，动态同步内置与自定义人设子菜单。"""
from __future__ import annotations

import logging
from typing import Callable, Iterator, Optional

import pystray
from PIL import Image, ImageDraw, ImageEnhance
from pystray import Menu, MenuItem

from config import APP_ICON_PATH, AppConfig

logger = logging.getLogger("DeskNarrator.tray")

TTS_ENGINE_LABELS: list[tuple[str, str]] = [
    ("edge_tts", "Edge-TTS（免费）"),
    ("fish_audio", "Fish Audio（高表现力）"),
    ("openai_tts", "OpenAI TTS / CosyVoice2"),
]


def _load_tray_icon(paused: bool = False) -> Image.Image:
    """优先加载原创多尺寸 assets/app.ico 作为托盘图标，暂停态做克制降饱和与角标提示。"""
    img: Optional[Image.Image] = None
    try:
        if APP_ICON_PATH.exists():
            with Image.open(APP_ICON_PATH) as raw_ico:
                img = raw_ico.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
    except Exception as exc:
        logger.warning("加载托盘图标 %s 失败，将使用备用图标: %s", APP_ICON_PATH, exc)

    if img is None:
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([(3, 3), (60, 60)], radius=14, fill=(16, 18, 24, 255), outline=(64, 72, 92, 255), width=2)
        d.ellipse([(20, 20), (44, 44)], fill=(94, 106, 210, 255))

    if paused:
        img = ImageEnhance.Color(img).enhance(0.25)
        img = ImageEnhance.Brightness(img).enhance(0.75)
        d = ImageDraw.Draw(img)
        d.ellipse([(38, 38), (61, 61)], fill=(20, 22, 28, 255), outline=(245, 183, 79, 255), width=2)
        d.rectangle([(45, 44), (48, 55)], fill=(245, 183, 79, 255))
        d.rectangle([(51, 44), (54, 55)], fill=(245, 183, 79, 255))
    return img


class SystemTray:
    """独立后台线程运行的 Windows 系统托盘管理器（绝不阻塞主线程 tkinter）。"""

    def __init__(
        self,
        *,
        cfg: AppConfig,
        on_open_window: Callable[[], None],
        is_paused_fn: Callable[[], bool],
        on_force_narrate: Callable[[], None],
        on_open_reply: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_select_persona: Callable[[str], None],
        on_select_tts_engine: Callable[[str], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._cfg = cfg
        self._on_open_window = on_open_window
        self._is_paused = is_paused_fn
        self._on_force_narrate = on_force_narrate
        self._on_open_reply = on_open_reply
        self._on_toggle_pause = on_toggle_pause
        self._on_select_persona = on_select_persona
        self._on_select_tts_engine = on_select_tts_engine
        self._on_exit = on_exit

        self._icon: Optional[pystray.Icon] = None
        # 缓存运行态/暂停态 64x64 图标，避免每次 refresh() 重复读盘缩放 app.ico
        self._icon_normal: Optional[Image.Image] = None
        self._icon_paused: Optional[Image.Image] = None
        self._last_paused: Optional[bool] = None

    def _get_cached_icon(self, paused: bool) -> Image.Image:
        if paused:
            if self._icon_paused is None:
                self._icon_paused = _load_tray_icon(paused=True)
            return self._icon_paused
        if self._icon_normal is None:
            self._icon_normal = _load_tray_icon(paused=False)
        return self._icon_normal

    def _iter_persona_items(self) -> Iterator[MenuItem]:
        """动态遍历全部内置 + 自定义人设，增删改后调用 update_menu() 即刻同步。"""
        all_personas = self._cfg.get_all_personas()
        custom_started = False
        for item in all_personas:
            if not item.get("builtin", True) and not custom_started:
                custom_started = True
                yield Menu.SEPARATOR
            pid = str(item["id"])
            title = str(item["name"])
            if not item.get("builtin", True):
                title = f"{title} [自定义]"
            yield MenuItem(
                title,
                self._make_persona_handler(pid),
                checked=self._make_persona_checker(pid),
                radio=True,
            )

    def _build_menu(self) -> Menu:
        tts_items = [
            MenuItem(
                label,
                self._make_tts_handler(engine_id),
                checked=self._make_tts_checker(engine_id),
                radio=True,
            )
            for engine_id, label in TTS_ENGINE_LABELS
        ]

        return Menu(
            MenuItem("打开主窗口", self._handle_open_window, default=True),
            MenuItem("立刻吐槽一次 (Ctrl+Alt+N)", lambda _icon, _item: self._on_force_narrate()),
            MenuItem("反驳对喷 (Ctrl+Alt+R)", lambda _icon, _item: self._on_open_reply()),
            Menu.SEPARATOR,
            MenuItem(
                lambda _item: "恢复旁白 (Ctrl+Alt+M)" if self._is_paused() else "暂停旁白 (Ctrl+Alt+M)",
                lambda _icon, _item: self._on_toggle_pause(),
            ),
            # 传入动态生成器函数，自定义人设增删后热刷新托盘子菜单无需重启
            MenuItem("切换人设", Menu(self._iter_persona_items)),
            MenuItem("切换语音引擎", Menu(*tts_items)),
            Menu.SEPARATOR,
            MenuItem("退出 DeskNarrator", self._handle_exit),
        )

    def _make_persona_handler(self, persona_key: str) -> Callable[[pystray.Icon, MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: MenuItem) -> None:
            self._on_select_persona(persona_key)

        return _handler

    def _make_persona_checker(self, persona_key: str) -> Callable[[MenuItem], bool]:
        return lambda _item: self._cfg.persona == persona_key

    def _make_tts_handler(self, engine_id: str) -> Callable[[pystray.Icon, MenuItem], None]:
        def _handler(_icon: pystray.Icon, _item: MenuItem) -> None:
            self._on_select_tts_engine(engine_id)

        return _handler

    def _make_tts_checker(self, engine_id: str) -> Callable[[MenuItem], bool]:
        return lambda _item: self._cfg.get_active_tts_engine() == engine_id

    def _handle_open_window(self, _icon: pystray.Icon, _item: MenuItem) -> None:
        self._on_open_window()

    def _handle_exit(self, _icon: pystray.Icon, _item: MenuItem) -> None:
        self._on_exit()

    def start(self) -> None:
        """在独立后台线程启动托盘图标（run_detached 绝不阻塞主线程 tkinter）。"""
        if self._icon is not None:
            return
        try:
            paused = self._is_paused()
            self._last_paused = paused
            self._icon = pystray.Icon(
                name="DeskNarrator",
                icon=self._get_cached_icon(paused),
                title="DeskNarrator - 桌面旁白君",
                menu=self._build_menu(),
            )
            self._icon.run_detached()
            logger.info("Windows 系统托盘已启动（已应用原创应用图标）")
        except Exception as exc:
            logger.error("启动系统托盘失败: %s", exc)
            self._icon = None

    def refresh(self) -> None:
        """同步更新托盘图标状态（暂停/运行）、悬停标题与动态人设子菜单。"""
        if self._icon is None:
            return
        try:
            paused = self._is_paused()
            if paused != self._last_paused:
                self._icon.icon = self._get_cached_icon(paused)
                self._last_paused = paused
            self._icon.title = (
                "DeskNarrator - 已暂停"
                if paused
                else f"DeskNarrator - {self._cfg.get_persona()['name']}"
            )
            self._icon.update_menu()
        except Exception:
            pass

    def stop(self) -> None:
        """退出时彻底销毁托盘图标。"""
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
