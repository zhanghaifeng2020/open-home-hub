"""Hikvision live 1080p snapshot, interactive credential test & on-demand FFmpeg RTSP->MJPEG stream."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import quote, urlparse

import httpx


def _normalize_http_url(host_or_url: str, http_port: int = 80) -> str:
    raw = (host_or_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urlparse(raw)
        if parsed.port:
            return f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
        if http_port and http_port != (443 if parsed.scheme == "https" else 80):
            return f"{parsed.scheme}://{parsed.hostname}:{http_port}"
        return f"{parsed.scheme}://{parsed.hostname}"
    if ":" in raw:
        return f"http://{raw}"
    return f"http://{raw}" if http_port == 80 else f"http://{raw}:{http_port}"


def _derive_rtsp_host(http_url: str, rtsp_port: int = 554) -> str:
    parsed = urlparse(http_url)
    host = parsed.hostname or ""
    if not host:
        return ""
    return f"{host}:{rtsp_port}"


def _get_hik_creds(config_file: Path) -> tuple[str, str, str, str, int] | None:
    """Return (username, password, http_url, rtsp_host, channel) from saved config.json."""
    if not config_file.exists():
        return None
    try:
        cfg = json.loads(config_file.read_text(encoding="utf-8"))
        http_url = (cfg.get("hik_http_url") or "").strip().rstrip("/")
        if not http_url:
            return None
        channel = int(cfg.get("hik_channel") or 101)
        user = (cfg.get("hik_user") or "").strip()
        pwd = cfg.get("hik_pass") or ""
        if not (user and pwd):
            raw = cfg.get("hik_auth")
            if not raw:
                return None
            b64_str = raw
            if raw.startswith("{"):
                obj = json.loads(raw)
                b64_str = obj.get("auth") or obj.get("userInfo") or ""
            decoded = base64.b64decode(b64_str).decode("utf-8")
            if decoded.startswith(":"):
                decoded = decoded[1:]
            if ":" not in decoded:
                return None
            user, pwd = decoded.split(":", 1)
        rtsp_host = (cfg.get("hik_rtsp_host") or "").strip() or _derive_rtsp_host(http_url, 554)
        return (user, pwd, http_url, rtsp_host, channel)
    except Exception:
        return None


async def test_camera_connection(
    host_or_url: str,
    user: str,
    password: str,
    http_port: int = 80,
    rtsp_port: int = 554,
    channel: int = 101,
) -> dict[str, Any]:
    """Validate camera IP + credentials live and return a base64 JPEG preview on success."""
    http_url = _normalize_http_url(host_or_url, http_port)
    if not http_url:
        return {"ok": False, "error": "请输入摄像头 IP 地址（例如 192.168.1.21）"}
    if not user or not password:
        return {"ok": False, "error": "请输入摄像头管理员用户名和密码"}

    rtsp_host = _derive_rtsp_host(http_url, rtsp_port)
    url = f"{http_url}/ISAPI/Streaming/channels/{channel}/picture"
    try:
        async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
            r = await client.get(url, auth=httpx.DigestAuth(user, password))
            if r.status_code == 401:
                r = await client.get(url, auth=httpx.BasicAuth(user, password))
            if r.status_code == 401:
                return {"ok": False, "error": "摄像头用户名或密码错误（401 Unauthorized），请核对后重试"}
            if r.status_code == 404:
                return {"ok": False, "error": f"摄像头已连上，但通道 {channel} 不存在（请尝试 101 或 102）"}
            r.raise_for_status()
            data = r.content
            if not data.startswith(b"\xff\xd8"):
                return {"ok": False, "error": "摄像头返回的不是有效 JPEG 画面，请检查是否为海康 ISAPI 协议"}
            b64_img = base64.b64encode(data).decode("ascii")
            return {
                "ok": True,
                "http_url": http_url,
                "rtsp_host": rtsp_host,
                "channel": channel,
                "size_kb": round(len(data) / 1024, 1),
                "preview_data_url": f"data:image/jpeg;base64,{b64_img}",
                "message": f"连接成功！实时画面抓拍正常（{round(len(data) / 1024, 1)} KB）",
            }
    except httpx.TimeoutException:
        return {"ok": False, "error": f"连接 {http_url} 超时，请检查摄像头 IP 是否正确或是否开机"}
    except httpx.ConnectError:
        return {"ok": False, "error": f"无法连接到 {http_url}，请检查 IP、端口或是否在同一局域网"}
    except Exception as exc:
        return {"ok": False, "error": f"摄像头连接失败: {exc}"}


async def fetch_hik_snapshot(config_file: Path, channel: int | None = None) -> bytes:
    creds = _get_hik_creds(config_file)
    if not creds:
        raise RuntimeError("尚未配置海康摄像头认证信息")
    user, pwd, http_url, _, default_ch = creds
    ch = channel or default_ch
    url = f"{http_url}/ISAPI/Streaming/channels/{ch}/picture"
    async with httpx.AsyncClient(timeout=8.0, trust_env=False) as client:
        r = await client.get(url, auth=httpx.DigestAuth(user, pwd))
        if r.status_code == 401:
            r = await client.get(url, auth=httpx.BasicAuth(user, pwd))
        r.raise_for_status()
        return r.content


async def probe_camera_online(config_file: Path, timeout: float = 0.8) -> bool:
    creds = _get_hik_creds(config_file)
    if not creds:
        return False
    _, _, http_url, _, _ = creds
    parsed = urlparse(http_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        return False
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


_active_procs: dict[str, asyncio.subprocess.Process] = {}


async def _terminate_proc(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=1.5)
        except Exception:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass


async def stop_stream(sid: str) -> int:
    proc = _active_procs.pop(sid, None)
    if proc is None:
        return 0
    was_running = proc.returncode is None
    await _terminate_proc(proc)
    return 1 if was_running else 0


async def stop_all_streams() -> int:
    items = list(_active_procs.items())
    _active_procs.clear()
    stopped = 0
    for _sid, proc in items:
        if proc.returncode is None:
            stopped += 1
            await _terminate_proc(proc)
    return stopped


def _find_ffmpeg() -> str:
    return shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"


async def stream_hik_mjpeg(
    config_file: Path,
    channel: int | None = None,
    fps: int = 8,
    request: Any = None,
    sid: str | None = None,
) -> AsyncIterator[bytes]:
    creds = _get_hik_creds(config_file)
    if not creds:
        return
    user, pwd, _, rtsp_host, default_ch = creds
    ch = channel or default_ch
    rtsp_url = f"rtsp://{quote(user, safe='')}:{quote(pwd, safe='')}@{rtsp_host}/Streaming/Channels/{ch}"

    stream_key = sid or f"anon_{id(request)}_{asyncio.get_running_loop().time()}"
    prev = _active_procs.pop(stream_key, None)
    if prev is not None:
        await _terminate_proc(prev)

    proc = await asyncio.create_subprocess_exec(
        _find_ffmpeg(),
        "-nostdin",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-i",
        rtsp_url,
        "-vf",
        f"fps={fps},scale=1280:-1",
        "-q:v",
        "5",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    _active_procs[stream_key] = proc

    buf = bytearray()
    SOI = b"\xff\xd8"
    EOI = b"\xff\xd9"
    try:
        assert proc.stdout is not None
        while True:
            if request is not None and await request.is_disconnected():
                break
            chunk = await proc.stdout.read(16384)
            if not chunk:
                break
            buf.extend(chunk)
            while True:
                s = buf.find(SOI)
                if s == -1:
                    buf.clear()
                    break
                e = buf.find(EOI, s + 2)
                if e == -1:
                    if s > 0:
                        del buf[:s]
                    break
                frame = bytes(buf[s : e + 2])
                del buf[: e + 2]
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(frame)}\r\n\r\n".encode()
                    + frame
                    + b"\r\n"
                )
    finally:
        if _active_procs.get(stream_key) is proc:
            _active_procs.pop(stream_key, None)
        await _terminate_proc(proc)
