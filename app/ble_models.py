"""Xiaomi device model intelligence: Bluetooth gateway detection & floor/zone inference."""

from __future__ import annotations

import re

# Verified Xiaomi models WITH built-in Bluetooth / BLE Mesh Gateway
BLE_GATEWAY_MODELS: list[tuple[str, str]] = [
    ("chuangmi.plug.212a01", "米家智能插座2 蓝牙网关版（内置蓝牙网关，插电连 Wi-Fi 即可收温湿度）"),
    ("xiaomi.wifispeaker.lx04", "小爱触屏音箱 LX04（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.lx06", "小爱音箱 Pro（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.l05", "小爱音箱 Play 系列（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.l09", "小爱音箱 Art（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.l15", "小米 AI 音箱第二代（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.x08", "小爱触屏音箱 Pro 8（内置蓝牙 Mesh 网关）"),
    ("xiaomi.wifispeaker.x10", "家庭屏 10（内置蓝牙 Mesh 网关）"),
    ("zimi.clock.myk01", "小米小爱智能闹钟（内置蓝牙网关）"),
    ("mgl03", "小米多模网关（内置蓝牙 Mesh 网关）"),
    ("mgl001", "小米多模网关 2（内置蓝牙 Mesh 网关）"),
    ("cn001", "小米中枢网关（最强本地蓝牙 Mesh 网关）"),
    ("gateway", "小米专用网关（内置蓝牙网关）"),
    ("hub", "小米智能中枢（内置蓝牙 Mesh 网关）"),
    ("wifispeaker", "小爱智能音箱（内置蓝牙网关）"),
]

# Models explicitly WITHOUT Bluetooth gateway (common confusion traps!)
NON_GATEWAY_EXACT: dict[str, str] = {
    "cuco.plug.v3": "米家智能插座3（注意：3代取消了蓝牙网关，仅支持 Wi-Fi 开关）",
}


def detect_ble_gateway(model: str, name: str = "") -> tuple[bool, str]:
    """Return (has_ble_gateway, reason_text)."""
    m = (model or "").lower()
    if m in NON_GATEWAY_EXACT:
        return False, NON_GATEWAY_EXACT[m]

    if any(k in m for k in ("sensor_ht", ".flood.", ".lock.", ".printer.", ".fryer.", ".doorbell.")):
        return False, ""

    for pattern, reason in BLE_GATEWAY_MODELS:
        if pattern in m:
            return True, reason

    return False, ""


def infer_floor(name: str, room: str = "") -> str:
    """Infer floor/zone label cleanly from Xiaomi room & device name.

    Explicit floor numbers always take precedence over room keywords (e.g. '二楼客厅' -> '二楼').
    """
    r = (room or "").strip()
    n = (name or "").strip()
    text = f"{n} {r}"
    # 1. Explicit floor markers first
    if re.search(r"(负一|地下|B1|b1|-1\s*楼)", text):
        return "地下室"
    if re.search(r"(四楼|4\s*楼|4F|4f|四层)", text):
        return "四楼"
    if re.search(r"(三楼|3\s*楼|3F|3f|三层)", text):
        return "三楼"
    if re.search(r"(二楼|2\s*楼|2F|2f|二层)", text):
        return "二楼"
    if re.search(r"(一楼|1\s*楼|1F|1f|一层)", text):
        return "一楼"
    # 2. Room-name fallbacks only when no explicit floor number was given
    if re.search(r"(阁楼|露台)", text):
        return "三楼"
    if re.search(r"(玄关|客厅|厨房|餐厅)", text):
        return "一楼"
    return "未分组"
