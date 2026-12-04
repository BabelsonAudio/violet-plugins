"""
Wireless Mics for dMix Companion

Battery, RF and mute of every wireless pack, next to the dMix128 channel it feeds, on any panel or phone;
a pack running out raises a Show Guard alert (Setup, the crew page, Telegram).

Receivers (Settings, one per line):  shure 192.168.1.50 1=5 2=6
    brand: shure (ULX-D, QLX-D, SLX-D, Axient Digital), sennheiser (EW-DX, Digital 6000) or g4 (ew G4);
    then its address; then, if wanted, receiver channel = dMix128 channel.

State (plugin.wireless_mics.*): mics (JSON rows for the panel), summary, guard_level, guard_text.
"""

import asyncio
import json

from . import receivers

POLL_EVERY = 3.0
OFFLINE_AFTER = 3          # missed polls
ALARM_MINUTES, ALARM_PERCENT = 15, 10


def parse_receivers(text: str) -> list[dict]:
    out = []
    for n, line in enumerate((text or "").splitlines(), 1):
        words = line.split("#")[0].split()
        if not words:
            continue
        if len(words) < 2 or words[0].lower() not in receivers.POLL:
            raise ValueError(f"line {n}: '{line.strip()}' — start with shure, sennheiser or g4, then the address")
        patch = {}
        for pair in words[2:]:
            rx, _, console = pair.partition("=")
            if not (rx.isdigit() and console.isdigit()):
                raise ValueError(f"line {n}: '{pair}' — write receiver channel=dMix128 channel, such as 1=5")
            patch[int(rx)] = int(console)
        out.append({"brand": words[0].lower(), "host": words[1], "patch": patch})
    return out


def level(c: dict, low_minutes: int, low_percent: int) -> str:
    if not c["pack"]:
        return ""
    minutes, battery = c["minutes"], c["battery"]
    if (minutes is not None and minutes <= ALARM_MINUTES) or (battery is not None and battery <= ALARM_PERCENT):
        return "alarm"
    if (minutes is not None and minutes <= low_minutes) or (battery is not None and battery <= low_percent):
        return "warn"
    return ""


class WirelessMicsPlugin:

    PLUGIN_INFO = {
        "id": "wireless_mics",
        "name": "Wireless Mics",
        "version": "1.0.0",
        "author": "Violet Audio",
        "description": "Battery, RF and mute of Shure and Sennheiser wireless packs, with an alert before one runs out.",
        "category": "integration",
        "license": "MIT",
        "platforms": ["all"],
        "min_openavc_version": "0.10.3",
        "capabilities": ["state_read", "state_write"],
        "usage": (
            "**1. Add your receivers** in Settings, one per line: the brand (`shure`, `sennheiser` for EW-DX "
            "and Digital 6000, `g4` for ew G4), the address, then which dMix128 channel each receiver channel "
            "feeds:\n\n`shure 192.168.1.50 1=5 2=6`\n\n"
            "On the receiver, turn its network control on (Shure: on by default; Sennheiser: SSC / "
            "Wireless Systems Manager control).\n\n"
            "**2. Show them.** In **UI Builder**, drag **Plugins → Wireless Mics** onto a panel or phone page.\n\n"
            "A pack under the low-battery setting turns amber; under 15 minutes (or 10 %) it turns red and "
            "Show Guard alerts in Setup, on the crew page and by Telegram."
        ),
    }

    CONFIG_SCHEMA = {
        "receivers": {
            "type": "text", "label": "Receivers", "default": "",
            "description": "One per line: shure | sennheiser | g4, the address, then rx=console pairs (1=5 2=6).",
            "placeholder": "shure 192.168.1.50 1=5 2=6\nsennheiser 192.168.1.60 1=7",
        },
        "low_minutes": {"type": "integer", "label": "Low battery (minutes left)", "default": 60, "min": 0, "max": 600},
        "low_percent": {"type": "integer", "label": "Low battery (%)", "default": 25, "min": 0, "max": 100},
    }

    EXTENSIONS = {
        "panel_elements": [
            {"type": "wireless_mics", "label": "Wireless Mics", "renderer": "iframe", "default_size": {"w": 50, "h": 45}},
        ],
        "status_cards": [
            {
                "id": "wireless_mics_status",
                "label": "Wireless Mics",
                "icon": "mic",
                "metrics": [
                    {"key": "plugin.wireless_mics.summary", "label": "Packs"},
                    {"key": "plugin.wireless_mics.guard_text", "label": "Alert"},
                ],
            },
        ],
    }

    def __init__(self):
        self.api = None
        self.receivers: list[dict] = []

    async def start(self, api):
        self.api = api
        self.receivers = [{**r, "chans": {}, "missed": OFFLINE_AFTER} for r in parse_receivers(api.config.get("receivers", ""))]
        await self.publish()
        self.api.create_periodic_task(self.poll, POLL_EVERY, name="wireless_mics_poll")
        self.api.log(f"Wireless Mics started — {len(self.receivers)} receiver(s)")

    async def stop(self):
        pass

    async def health_check(self):
        offline = [r["host"] for r in self.receivers if r["missed"] >= OFFLINE_AFTER]
        if offline:
            return {"status": "degraded", "message": f"no answer from {', '.join(offline)}"}
        return {"status": "ok", "message": f"{len(self.receivers)} receiver(s)"}

    async def poll(self) -> None:
        async def one(r):
            try:
                await receivers.POLL[r["brand"]](r["host"], r["chans"])
                r["missed"] = 0
            except (OSError, asyncio.TimeoutError):
                r["missed"] += 1

        await asyncio.gather(*(one(r) for r in self.receivers))
        await self.publish()

    async def publish(self) -> None:
        cfg = self.api.config
        low_minutes, low_percent = int(cfg.get("low_minutes", 60)), int(cfg.get("low_percent", 25))
        rows, alerts = [], []

        for r in self.receivers:
            rx = f"{r['brand'].capitalize()} {r['host']}"
            if r["missed"] >= OFFLINE_AFTER:
                rows.append({"rx": rx, "online": False})
                if r["chans"]:   # it answered before: losing it matters
                    alerts.append(("warn", f"{rx} doesn't answer"))
                continue

            for ch, c in sorted(r["chans"].items()):
                console = r["patch"].get(ch)
                name = c["name"] or f"Ch {console or ch}"
                lv = level(c, low_minutes, low_percent)
                rows.append({"rx": rx, "online": True, "ch": ch, "console": console, **c, "name": name, "level": lv})
                if lv:
                    left = f"{c['minutes']} min" if c["minutes"] is not None else f"{c['battery']} %"
                    where = f" (ch {console})" if console else ""
                    alerts.append((lv, f"{name}{where}: battery {left}"))

        alerts.sort(key=lambda a: a[0] != "alarm")
        packs = sum(1 for row in rows if row.get("pack"))
        low = sum(1 for row in rows if row.get("level"))

        await self.api.state_set("mics", json.dumps(rows))
        await self.api.state_set("summary", f"{packs} on" + (f", {low} low" if low else ""))
        await self.api.state_set("guard_level", alerts[0][0] if alerts else "")
        await self.api.state_set("guard_text", "; ".join(text for _, text in alerts))
