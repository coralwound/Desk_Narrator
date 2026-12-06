"""本地极简暗黑控制台后端：FastAPI + uvicorn 后台守护线程，支持端口顺延与配置热生效。"""
from __future__ import annotations

import logging
import secrets
import socket
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from config import CONFIG_PATH, LATEST_ERROR_LOG, PANEL_HTML_PATH, PROVIDER_PRESETS, AppConfig
from version import APP_VERSION

logger = logging.getLogger("DeskNarrator.web")

SESSION_COOKIE_NAME = "dn_session"
TOKEN_HEADER_NAME = "x-desknarrator-token"
HTML_TOKEN_PLACEHOLDER = "__DN_AUTH_TOKEN__"
HTML_VERSION_PLACEHOLDER = "__DN_APP_VERSION__"

_FORBIDDEN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <title>DeskNarrator · 访问受限</title>
  <style>
    body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0D0E11; color: #ECEEF2; font-family: "Microsoft YaHei UI", sans-serif; }
    .box { max-width: 460px; padding: 24px 28px; border-radius: 10px; background: #13151A; border: 1px solid #23262F; line-height: 1.7; }
    h3 { margin: 0 0 8px; font-size: 16px; }
    p { margin: 0; font-size: 13px; color: #8A8F98; }
  </style>
</head>
<body>
  <div class="box">
    <h3>安全拦截：缺少有效的本地会话凭据</h3>
    <p>为防止跨站请求伪造（CSRF）或 DNS 重绑定窃取本地 API Key，DeskNarrator 控制台仅允许通过桌面主窗口或右下角系统托盘菜单「打开主窗口」访问。</p>
  </div>
</body>
</html>"""


class RealtimeLogBuffer(logging.Handler):
    """线程安全的内存环形日志收集器，为 Web 控制台提供实时等宽日志流。"""

    def __init__(self, maxlen: int = 120) -> None:
        super().__init__(level=logging.INFO)
        self._lock = threading.Lock()
        self._records: deque[dict[str, str]] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        # 仅收录 DeskNarrator 自身日志，过滤第三方噪声
        if not record.name.startswith("DeskNarrator"):
            return
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        item = {
            "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "module": record.name.replace("DeskNarrator.", ""),
            "message": msg,
        }
        with self._lock:
            self._records.append(item)

    def push_custom(self, module: str, level: str, message: str) -> None:
        item = {
            "time": time.strftime("%H:%M:%S"),
            "level": level,
            "module": module,
            "message": message,
        }
        with self._lock:
            self._records.append(item)

    def snapshot(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._records)


class ReplyPayload(BaseModel):
    text: str


def _find_available_port(host: str = "127.0.0.1", start_port: int = 18923, max_tries: int = 20) -> int:
    """从 start_port 开始探测真实可用端口（兼容 Windows，避免 SO_REUSEADDR 误判已被占用的端口）。"""
    exclusive_opt = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    for port in range(start_port, start_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if exclusive_opt is not None:
                try:
                    s.setsockopt(socket.SOL_SOCKET, exclusive_opt, 1)
                except OSError:
                    pass
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    return start_port


class WebPanelServer:
    """后台守护线程运行的本地 FastAPI 控制台服务（127.0.0.1:18923 起自动顺延）。"""

    def __init__(
        self,
        *,
        cfg: AppConfig,
        log_buffer: RealtimeLogBuffer,
        is_paused_fn: Callable[[], bool],
        get_trajectory_fn: Callable[[], tuple[str, list[dict[str, object]]]],
        on_force_narrate: Callable[[], None],
        on_toggle_pause: Callable[[], bool],
        on_submit_reply: Callable[[str], bool],
        on_apply_config: Callable[[dict[str, Any]], None],
        on_personas_changed: Optional[Callable[[], None]] = None,
        on_exit: Optional[Callable[[], None]] = None,
    ) -> None:
        self._cfg = cfg
        self._log_buffer = log_buffer
        self._is_paused = is_paused_fn
        self._get_trajectory = get_trajectory_fn
        self._on_force_narrate = on_force_narrate
        self._on_toggle_pause = on_toggle_pause
        self._on_submit_reply = on_submit_reply
        self._on_apply_config = on_apply_config
        self._on_personas_changed = on_personas_changed
        self._on_exit = on_exit

        self._host = "127.0.0.1"
        self._port = _find_available_port(self._host, 18923)
        # 每次启动生成独立 256 位随机会话密钥，阻断 CSRF、DNS 重绑定与未授权本地读取
        self._auth_token = secrets.token_urlsafe(32)
        self._allowed_hosts = {
            f"127.0.0.1:{self._port}",
            f"localhost:{self._port}",
        }
        self._allowed_origins = {
            f"http://127.0.0.1:{self._port}",
            f"http://localhost:{self._port}",
        }
        self._app = self._build_app()
        self._server: Optional[uvicorn.Server] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def url(self) -> str:
        """无敏感参数的控制台基础地址（用于安全日志展示）。"""
        return f"http://{self._host}:{self._port}"

    @property
    def auth_token(self) -> str:
        """当前运行周期的随机会话 Token（仅传给原生主窗口或受控兜底浏览器）。"""
        return self._auth_token

    @property
    def auth_url(self) -> str:
        """携带一次性引导 Token 的本地入口 URL（首次访问后自动写入 HttpOnly Cookie 并剥离 URL 参数）。"""
        return f"http://{self._host}:{self._port}/?token={self._auth_token}"

    def _is_valid_token(self, candidate: Optional[str]) -> bool:
        if not candidate or not isinstance(candidate, str):
            return False
        return secrets.compare_digest(candidate.strip(), self._auth_token)

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="DeskNarrator 控制台", docs_url=None, redoc_url=None)

        @app.middleware("http")
        async def security_guard_middleware(request: Request, call_next):
            # 1. 严格校验 Host 头：彻底阻断 DNS Rebinding 攻击
            host_header = (request.headers.get("host") or "").strip().lower()
            if host_header not in self._allowed_hosts:
                return JSONResponse(
                    {"detail": "非法 Host 请求头，已拦截"},
                    status_code=403,
                )

            # 2. 严格校验 Origin 头：阻断跨站脚本与沙箱 iframe（Origin: null）请求
            origin = request.headers.get("origin")
            if origin is not None:
                if origin.strip().lower() not in self._allowed_origins:
                    return JSONResponse(
                        {"detail": "非法跨域 Origin，已拦截"},
                        status_code=403,
                    )

            # 3. 校验 Fetch Metadata（现代浏览器自动附带，不可被网页 JS 伪造）
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                return JSONResponse(
                    {"detail": "禁止跨站请求本地控制台"},
                    status_code=403,
                )

            # 4. 写操作额外校验 Referer 来源
            if request.method.upper() in ("POST", "PUT", "DELETE", "PATCH"):
                referer = (request.headers.get("referer") or "").strip()
                if referer:
                    parsed = urlparse(referer)
                    ref_origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
                    if ref_origin not in self._allowed_origins:
                        return JSONResponse(
                            {"detail": "非法 Referer 来源，已拦截"},
                            status_code=403,
                        )

            # 5. 所有 /api/* 接口强制校验随机会话 Token 请求头
            if request.url.path.startswith("/api/"):
                provided_token = request.headers.get(TOKEN_HEADER_NAME)
                if not self._is_valid_token(provided_token):
                    return JSONResponse(
                        {"detail": "缺少或无效的本地会话令牌，请通过主窗口或托盘打开控制台"},
                        status_code=401,
                    )

            response = await call_next(request)
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Referrer-Policy"] = "no-referrer"
            if request.url.path == "/" or request.url.path.startswith("/api/"):
                response.headers["Cache-Control"] = "no-store, max-age=0"
            return response

        @app.get("/", response_class=HTMLResponse)
        def serve_index(request: Request) -> HTMLResponse:
            query_token = request.query_params.get("token")
            cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
            if not (self._is_valid_token(query_token) or self._is_valid_token(cookie_token)):
                return HTMLResponse(_FORBIDDEN_HTML, status_code=403)

            if not PANEL_HTML_PATH.exists():
                return HTMLResponse("<h3>未找到 panel.html</h3>", status_code=404)
            html = (
                PANEL_HTML_PATH.read_text(encoding="utf-8")
                .replace(HTML_TOKEN_PLACEHOLDER, self._auth_token, 1)
                .replace(HTML_VERSION_PLACEHOLDER, APP_VERSION)
            )
            resp = HTMLResponse(html)
            # 写入 HttpOnly + SameSite=Strict 会话 Cookie，支持页面刷新同时防脚本窃取与跨站携带
            resp.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=self._auth_token,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return resp

        @app.get("/api/state")
        def api_state() -> dict[str, Any]:
            provider = self._cfg.get_active_provider()
            persona = self._cfg.get_persona()
            traj_text, traj_items = self._get_trajectory()
            return {
                "version": APP_VERSION,
                "paused": self._is_paused(),
                "api_configured": self._cfg.is_api_configured(),
                "persona_id": persona["id"],
                "persona_name": persona["name"],
                "persona_tag": persona.get("tag", ""),
                "provider_id": provider.provider_id,
                "provider_name": provider.display_name,
                "model": provider.model,
                "supports_vision": provider.supports_vision,
                "tts_engine": self._cfg.get_active_tts_engine(),
                "subtitle_enabled": self._cfg.subtitle_enabled,
                "ui_settings": dict(self._cfg.ui_settings),
                "trajectory_text": traj_text,
                "trajectory_items": traj_items,
                "logs": self._log_buffer.snapshot(),
                "panel_url": self.url,
            }

        @app.get("/api/config")
        def api_get_config() -> dict[str, Any]:
            return {
                "config": self._cfg.to_dict(),
                "meta": {
                    "personas": self._cfg.get_all_personas(),
                    "providers": [
                        {
                            "id": k,
                            "name": v["name"],
                            "protocol": v["protocol"],
                            "default_model": v["model"],
                        }
                        for k, v in PROVIDER_PRESETS.items()
                    ],
                },
            }

        @app.post("/api/config")
        def api_update_config(patch: dict[str, Any]) -> dict[str, Any]:
            try:
                self._on_apply_config(patch)
                return {
                    "ok": True,
                    "config": self._cfg.to_dict(),
                    "personas": self._cfg.get_all_personas(),
                }
            except Exception as exc:
                logger.error("控制台保存配置失败: %s", exc, exc_info=True)
                raise HTTPException(status_code=400, detail=str(exc))

        @app.post("/api/personas")
        def api_upsert_persona(payload: dict[str, Any]) -> dict[str, Any]:
            """新建或编辑自定义人设，保存即写入 config.json 并热刷新托盘与控制台。"""
            try:
                activate = bool(payload.get("activate", False))
                saved = self._cfg.upsert_custom_persona(payload, CONFIG_PATH)
                if activate:
                    self._cfg.apply_patch({"persona": saved["id"]}, CONFIG_PATH)
                if self._on_personas_changed is not None:
                    self._on_personas_changed()
                return {
                    "ok": True,
                    "persona": saved,
                    "active_persona": self._cfg.persona,
                    "personas": self._cfg.get_all_personas(),
                    "config": self._cfg.to_dict(),
                }
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            except Exception as exc:
                logger.error("保存自定义人设失败: %s", exc, exc_info=True)
                raise HTTPException(status_code=500, detail=str(exc))

        @app.delete("/api/personas/{persona_id}")
        def api_delete_persona(persona_id: str) -> dict[str, Any]:
            """删除指定自定义人设（如正被使用则自动回退到 stanley 并同步托盘）。"""
            deleted = self._cfg.delete_custom_persona(persona_id, CONFIG_PATH)
            if not deleted:
                raise HTTPException(status_code=404, detail="未找到该自定义人设（内置人设不可删除）")
            if self._on_personas_changed is not None:
                self._on_personas_changed()
            return {
                "ok": True,
                "active_persona": self._cfg.persona,
                "personas": self._cfg.get_all_personas(),
                "config": self._cfg.to_dict(),
            }

        @app.post("/api/action/force")
        def api_force() -> dict[str, Any]:
            self._on_force_narrate()
            return {"ok": True}

        @app.post("/api/action/toggle_pause")
        def api_toggle_pause() -> dict[str, Any]:
            paused = self._on_toggle_pause()
            return {"ok": True, "paused": paused}

        @app.post("/api/action/reply")
        def api_reply(body: ReplyPayload) -> dict[str, Any]:
            ok = self._on_submit_reply(body.text)
            return {"ok": ok}

        @app.post("/api/action/exit")
        def api_exit() -> dict[str, Any]:
            if self._on_exit is not None:
                threading.Timer(0.15, self._on_exit).start()
            return {"ok": True}

        @app.get("/api/error_log")
        def api_error_log() -> dict[str, Any]:
            if not LATEST_ERROR_LOG.exists():
                return {"path": str(LATEST_ERROR_LOG), "content": "（暂无错误日志记录）"}
            try:
                text = LATEST_ERROR_LOG.read_text(encoding="utf-8", errors="replace")
                lines = text.splitlines()
                tail = "\n".join(lines[-150:]) if lines else "（错误日志文件为空）"
                return {"path": str(LATEST_ERROR_LOG), "content": tail}
            except Exception as exc:
                return {"path": str(LATEST_ERROR_LOG), "content": f"读取日志失败: {exc}"}

        return app

    def start(self) -> None:
        """在后台守护线程启动 uvicorn 服务（关闭默认信号安装避免与主线程冲突）。"""
        if self._thread is not None:
            return

        uv_config = uvicorn.Config(
            app=self._app,
            host=self._host,
            port=self._port,
            log_level="warning",
            access_log=False,
        )
        self._server = uvicorn.Server(uv_config)
        # 禁用 uvicorn 的信号接管，信号统一由 main.py 主线程管理
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        self._thread = threading.Thread(
            target=self._server.run,
            daemon=True,
            name="WebPanelServerThread",
        )
        self._thread.start()
        logger.info("本地控制台已启动：%s", self.url)

    def stop(self) -> None:
        """优雅关闭后台 Web 服务并释放端口。"""
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None
        self._server = None
