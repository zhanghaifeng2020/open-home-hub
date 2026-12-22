"""Optional family password gate for Open Home Hub.

- If no `family_password_sha256` is configured, the console is open on the local LAN
  so first-time setup and local family use work immediately with zero friction.
- Once a family password is set (in Setup Wizard or config.json), every private route
  requires a signed HttpOnly session cookie.
- `/demo`, `/api/health`, `/login`, and `/setup` (before setup completes) remain reachable.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

import config_store

COOKIE_NAME = "hub_session"
SESSION_DAYS = 30
PUBLIC_PATHS = {
    "/login",
    "/logout",
    "/demo",
    "/api/health",
    "/favicon.ico",
    "/apple-touch-icon.png",
    "/static/logo.svg",
    "/static/favicon.ico",
    "/static/apple-touch-icon.png",
    "/static/icon-192.png",
    "/static/icon-512.png",
    "/static/manifest.json",
    "/static/styles.css",
}

_SECRET_FILE = Path(__file__).resolve().parent / "data" / "auth_secret"


def _load_secret() -> bytes:
    _SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    if _SECRET_FILE.exists():
        return _SECRET_FILE.read_bytes()
    s = secrets.token_bytes(32)
    _SECRET_FILE.write_bytes(s)
    try:
        _SECRET_FILE.chmod(0o600)
    except OSError:
        pass
    return s


_SECRET = _load_secret()


def current_password_hash() -> str:
    cfg = config_store.load_config()
    return (cfg.get("family_password_sha256") or "").strip()


def password_enabled() -> bool:
    return bool(current_password_hash())


def is_demo_server() -> bool:
    return os.getenv("DEMO_MODE", "").strip().lower() in ("1", "true", "yes")


def is_demo_request(request: Request) -> bool:
    if is_demo_server():
        return True
    if request.query_params.get("demo") in ("1", "true"):
        return True
    if request.headers.get("x-demo-mode") == "1":
        return True
    if request.cookies.get("hub_demo") == "1" and request.url.path.startswith(("/api/", "/static/", "/demo")):
        return True
    return False


def _sign(expires: int, pw_hash: str) -> str:
    msg = f"{expires}:{pw_hash}".encode()
    return hmac.new(_SECRET, msg, hashlib.sha256).hexdigest()


def make_token() -> str:
    pw_hash = current_password_hash()
    exp = int(time.time()) + SESSION_DAYS * 86400
    return f"{exp}.{_sign(exp, pw_hash)}"


def token_valid(token: str | None) -> bool:
    pw_hash = current_password_hash()
    if not pw_hash:
        return True
    if not token or "." not in token:
        return False
    exp_s, sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(exp, pw_hash))


def check_password(pw: str) -> bool:
    pw_hash = current_password_hash()
    if not pw_hash:
        return True
    h = hashlib.sha256((pw or "").strip().encode()).hexdigest()
    return hmac.compare_digest(h, pw_hash)


_fails: dict[str, list[float]] = {}
MAX_FAILS = 8
WINDOW_SEC = 15 * 60


def client_ip(req: Request) -> str:
    fwd = req.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return req.headers.get("x-real-ip") or (req.client.host if req.client else "?")


def is_locked(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _fails.get(ip, []) if now - t < WINDOW_SEC]
    _fails[ip] = lst
    return len(lst) >= MAX_FAILS


def note_fail(ip: str) -> None:
    _fails.setdefault(ip, []).append(time.time())


def clear_fails(ip: str) -> None:
    _fails.pop(ip, None)


def is_https(req: Request) -> bool:
    return req.headers.get("x-forwarded-proto", req.url.scheme) == "https"


def safe_next(nxt: str | None) -> str:
    if not nxt or not nxt.startswith("/") or nxt.startswith("//"):
        return "/"
    return nxt


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if is_demo_server() and request.method != "GET" and (
            path.startswith("/api/setup/") or path == "/api/config"
        ):
            return JSONResponse(
                {
                    "ok": False,
                    "error": "当前为公开演示站（仅展示界面与交互），已禁用在线保存与内网探测；请从 GitHub 下载到自己电脑安装后即可接入真实设备！",
                },
                status_code=200,
            )
        if not password_enabled():
            return await call_next(request)
        if path in PUBLIC_PATHS or path.startswith("/api/demo/") or is_demo_request(request):
            return await call_next(request)
        # Allow first-time setup before completion even if password was just saved mid-wizard
        cfg = config_store.load_config()
        if not cfg.get("setup_completed") and (path == "/setup" or path.startswith("/api/setup/")):
            return await call_next(request)
        if token_valid(request.cookies.get(COOKIE_NAME)):
            return await call_next(request)
        if path.startswith("/api/") or path.startswith("/static/"):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        target = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target)}", status_code=303)


def login_page(error: str = "", nxt: str = "/") -> HTMLResponse:
    cfg = config_store.load_config()
    home_name = cfg.get("home_name") or "全屋智能中控"
    err_html = f'<p class="err">{error}</p>' if error else '<p class="err"></p>'
    html = (
        LOGIN_HTML.replace("{{ERROR}}", err_html)
        .replace("{{NEXT}}", quote(nxt, safe="/?=&#"))
        .replace("{{HOME_NAME}}", home_name)
    )
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


LOGIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-title" content="{{HOME_NAME}}" />
<title>{{HOME_NAME}} · 登录</title>
<style>
  :root { --bg: #F5F2EB; --card: #FFFFFF; --ink: #1C1B18; --muted: #78746B; --line: #E6E0D5; --accent: #B85D3B; }
  * { box-sizing: border-box; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: var(--bg); color: var(--ink);
         font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif; padding: 20px; }
  .card { width: 100%; max-width: 380px; background: var(--card); border: 1px solid var(--line);
          border-radius: 18px; padding: 32px 28px; box-shadow: 0 12px 32px rgba(28,27,24,0.06); }
  .brand { display: flex; align-items: center; gap: 12px; margin-bottom: 20px; }
  .brand img { width: 40px; height: 40px; }
  h1 { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -0.01em; }
  .sub { margin: 4px 0 0; font-size: 13px; color: var(--muted); }
  label { display: block; font-size: 13px; color: var(--muted); margin: 18px 0 8px; }
  input { width: 100%; padding: 12px 14px; font-size: 16px; border: 1px solid var(--line); border-radius: 10px;
          outline: none; background: #FAF8F4; }
  input:focus { border-color: var(--accent); background: #fff; }
  button { width: 100%; margin-top: 16px; padding: 12px; font-size: 15px; font-weight: 600; color: #fff;
           background: var(--ink); border: 0; border-radius: 10px; cursor: pointer; }
  button:hover { opacity: 0.92; }
  .err { min-height: 18px; margin: 10px 0 0; font-size: 13px; color: #C0392B; }
  .demo-link { display: block; text-align: center; margin-top: 16px; font-size: 13px; color: var(--muted); text-decoration: none; }
  .demo-link:hover { color: var(--accent); }
</style>
</head>
<body>
  <form class="card" method="post" action="/login?next={{NEXT}}">
    <div class="brand">
      <img src="/static/logo.svg" alt="logo" />
      <div>
        <h1>{{HOME_NAME}}</h1>
        <p class="sub">请输入家庭访问密码进入控制台</p>
      </div>
    </div>
    <label for="pw">访问密码</label>
    <input id="pw" name="password" type="password" autocomplete="current-password" autofocus required placeholder="输入密码…" />
    {{ERROR}}
    <button type="submit">进入控制台</button>
    <a class="demo-link" href="/demo">想先看看界面？点此进入样板间演示 →</a>
  </form>
</body>
</html>"""
