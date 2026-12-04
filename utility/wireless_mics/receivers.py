"""What the receivers say, read into one shape per receiver channel:

    {"name", "battery" (% or None), "minutes" (or None), "rf" (text or None), "muted" (or None), "pack" (bool)}

Shure ULX-D, QLX-D, SLX-D, Axient Digital: text over TCP 2202, "< GET 0 ALL >" → "< REP 1 BATT_BARS 004 >".
Sennheiser EW-DX, Digital 6000: SSC, JSON over UDP 45, {"rx1": {"name": null}} → {"rx1": {"name": "Vox"}}.
Sennheiser ew G4: text over UDP 53212, "Push 60 100 1" → pushed lines "Name Vox", "Bat 3".
"""

import asyncio
import json
import re
import socket

SHURE_PORT, SSC_PORT, G4_PORT = 2202, 45, 53212

SHURE_REP = re.compile(r"<\s*REP\s+(\d+)\s+(\w+)\s+(.*?)\s*>")


def channel() -> dict:
    return {"name": "", "battery": None, "minutes": None, "rf": None, "muted": None, "pack": False}


def shure(text: str, chans: dict[int, dict]) -> None:
    for ch, key, value in SHURE_REP.findall(text):
        ch = int(ch)
        if ch == 0:
            continue
        c = chans.setdefault(ch, channel())
        value = value.strip("{} ").strip()
        if key == "CHAN_NAME":
            c["name"] = value
        elif key == "BATT_BARS" and value.isdigit():
            bars = int(value)
            c["battery"], c["pack"] = (None, False) if bars == 255 else (bars * 20, True)
        elif key == "BATT_RUN_TIME" and value.isdigit():
            c["minutes"] = None if int(value) >= 65533 else int(value)   # 65533-65535: unknown or calculating
        elif key == "RF_ANTENNA":
            c["rf"] = None if value in ("XX", "") else " ".join(value)
        elif key == "TX_MUTE_STATUS":
            c["muted"] = {"ON": True, "OFF": False}.get(value)


def _flat(tree, prefix="") -> dict[str, object]:
    if not isinstance(tree, dict):
        return {prefix: tree}
    out = {}
    for k, v in tree.items():
        out.update(_flat(v, f"{prefix}.{k}" if prefix else k))
    return out


def ssc_queries(n: int) -> list[bytes]:
    """One query per path: a path the model doesn't know answers with an error and spoils the rest."""
    rx, tx = f"rx{n}", f"tx{n}"
    paths = [{rx: {"name": None}}, {rx: {"mute": None}}, {rx: {"rf_quality": None}},
             {"mates": {tx: {"bat_gauge": None}}}, {"mates": {tx: {"bat_lifetime": None}}},
             {"mates": {tx: {"battery": {"gauge": None, "lifetime": None}}}}]
    return [json.dumps(p).encode() for p in paths]


def ssc(reply: bytes, chans: dict[int, dict]) -> None:
    try:
        tree = json.loads(reply)
    except ValueError:
        return
    for path, value in _flat(tree).items():
        m = re.fullmatch(r"(?:rx(\d+)|mates\.tx(\d+))\.(.+)", path)
        if not m or value is None:
            continue
        c = chans.setdefault(int(m.group(1) or m.group(2)), channel())
        field = m.group(3)
        if field == "name":
            c["name"] = str(value)
        elif field == "mute":
            c["muted"] = bool(value)
        elif field == "rf_quality" and isinstance(value, (int, float)):
            c["rf"] = f"{int(value)}%"
        elif field in ("bat_gauge", "battery.gauge") and isinstance(value, (int, float)):
            c["battery"], c["pack"] = (int(value), True) if value >= 0 else (None, False)
        elif field in ("bat_lifetime", "battery.lifetime") and isinstance(value, (int, float)):
            c["minutes"] = int(value) if value >= 0 else None


def g4(text: str, chans: dict[int, dict]) -> None:
    c = chans.setdefault(1, channel())   # a G4 receiver is one channel
    for line in text.splitlines():
        key, _, value = line.strip().partition(" ")
        value = value.strip()
        if key == "Name":
            c["name"] = value
        elif key == "Bat":
            c["battery"], c["pack"] = (round(int(value) / 3 * 100), True) if value.isdigit() else (None, False)
        elif key == "Mute" and value.isdigit():
            c["muted"] = value != "0"
        elif key in ("RF", "Rf", "RF1") and value.split()[0].isdigit():
            c["rf"] = f"{value.split()[0]}%"


# ──── Talking to them ────

async def poll_shure(host: str, chans: dict[int, dict]) -> None:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, SHURE_PORT), 3)
    try:
        writer.write(b"< GET 0 ALL >")
        await writer.drain()
        text, loop = "", asyncio.get_running_loop()
        end = loop.time() + 1.5   # ALL answers in a burst of REP lines
        while (left := end - loop.time()) > 0:
            try:
                text += (await asyncio.wait_for(reader.read(65536), left)).decode(errors="replace")
            except asyncio.TimeoutError:
                break
        if "REP" not in text:
            raise OSError("no answer")
        chans.clear()
        shure(text, chans)
    finally:
        writer.close()


async def _udp(host: str, port: int, messages: list[bytes], listen: float) -> list[bytes]:
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setblocking(False)
        s.connect((host, port))
        for m in messages:
            s.send(m)
        replies, end = [], loop.time() + listen
        while (left := end - loop.time()) > 0:
            try:
                replies.append(await asyncio.wait_for(loop.sock_recv(s, 65536), left))
            except (asyncio.TimeoutError, ConnectionRefusedError):
                break
        return replies


async def poll_ssc(host: str, chans: dict[int, dict]) -> None:
    channels = sorted(chans) or [1, 2, 3, 4]   # first time: ask for four, keep those that answer
    replies = await _udp(host, SSC_PORT, [q for n in channels for q in ssc_queries(n)], 1.0)
    if not replies:
        raise OSError("no answer")
    fresh: dict[int, dict] = {}
    for r in replies:
        ssc(r, fresh)
    chans.clear()
    chans.update(fresh)


async def poll_g4(host: str, chans: dict[int, dict]) -> None:
    replies = await _udp(host, G4_PORT, [b"Push 60 100 1\r"], 1.0)
    if not replies:
        raise OSError("no answer")
    g4(b"\n".join(replies).decode(errors="replace"), chans)


POLL = {"shure": poll_shure, "sennheiser": poll_ssc, "g4": poll_g4}
