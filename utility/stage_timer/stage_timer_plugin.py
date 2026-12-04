"""
Stage Timer for dMix Companion

A countdown (to a time, or for a length), the clock, the current song's time and a short message,
shown on any panel or phone page. The server ticks once a second and publishes values ready to show,
so every screen shows the same thing from this Mac's clock.

State (plugin.stage_timer.*): label, countdown (seconds, negative in overtime), level (ok, amber, red,
over, or empty with no countdown), running, display ("Set 12:34"), clock, song, song_time, message.
The song comes from the setlist (violet.show.index / violet.show.song): each GO restarts its time.
"""

import datetime
import math
import time


def _mmss(seconds: int) -> str:
    sign, seconds = ("+" if seconds < 0 else ""), abs(seconds)
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m}:{s:02d}"


def _until(hhmm: str) -> float:
    """The next time the clock shows hh:mm (tomorrow when it has passed today: a curfew at 00:30)."""
    try:
        h, m = (int(x) for x in hhmm.strip().split(":"))
        now = datetime.datetime.now()
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    except ValueError:
        raise ValueError(f"'{hhmm}' is not a time like 23:00")
    if at <= now:
        at += datetime.timedelta(days=1)
    return at.timestamp()


class StageTimerPlugin:

    PLUGIN_INFO = {
        "id": "stage_timer",
        "name": "Stage Timer",
        "version": "1.0.0",
        "author": "Violet Audio",
        "description": "Countdown, clock, song time and messages for the stage, on any panel or phone.",
        "category": "utility",
        "license": "MIT",
        "platforms": ["all"],
        "min_openavc_version": "0.10.3",
        "capabilities": ["state_read", "state_write", "macro_execute"],
        "usage": (
            "**1. Put it on a page.** In **UI Builder**, drag **Plugins → Stage Timer** onto a panel or a "
            "phone page. Choose what it shows: everything, the countdown, the clock or the song.\n\n"
            "**2. Start a countdown from a macro.** **+ Add Step → Plugin Actions → Stage Timer → Start "
            "Countdown**: a name (\"Set\", \"Doors\") and either minutes (45) or a time (23:00).\n\n"
            "**3. Messages.** **Show Message** puts a line on every timer (\"2 more\"); **Clear Message** "
            "takes it away.\n\n"
            "The song's time restarts at each GO on the Show page. Colours follow the settings: amber in "
            "the last minutes, red in the last minute, then overtime counting up."
        ),
    }

    CONFIG_SCHEMA = {
        "amber_minutes": {
            "type": "integer", "label": "Amber from (minutes left)", "default": 5, "min": 0, "max": 120,
        },
        "red_minutes": {
            "type": "integer", "label": "Red from (minutes left)", "default": 1, "min": 0, "max": 120,
        },
        "clock_24h": {"type": "boolean", "label": "24-hour clock", "default": True},
        "zero_macro": {
            "type": "macro_ref", "label": "At zero, run",
            "description": "Optional: a macro to run once when the countdown reaches zero.", "default": "",
        },
    }

    EXTENSIONS = {
        "panel_elements": [
            {
                "type": "stage_timer",
                "label": "Stage Timer",
                "renderer": "iframe",
                "default_size": {"w": 40, "h": 30},
                "config_schema": [
                    {
                        "key": "show", "label": "Shows", "type": "select",
                        "options": ["everything", "countdown", "clock", "song"], "default": "everything",
                    },
                ],
            },
        ],
        "status_cards": [
            {
                "id": "stage_timer_status",
                "label": "Stage Timer",
                "icon": "timer",
                "metrics": [
                    {"key": "plugin.stage_timer.display", "label": "Countdown"},
                    {"key": "plugin.stage_timer.song", "label": "Song"},
                    {"key": "plugin.stage_timer.message", "label": "Message"},
                ],
            },
        ],
    }

    MACRO_ACTIONS = {
        "stage_timer.start": {
            "label": "Start Countdown",
            "description": "Count down for some minutes, or to a time of day.",
            "icon": "timer",
            "handler": "action_start",
            "params": [
                {"key": "label", "type": "text", "label": "Name", "default": "Set"},
                {"key": "minutes", "type": "float", "label": "Minutes", "default": 0, "min": 0,
                 "description": "A length, such as 45. Leave 0 to count to a time instead."},
                {"key": "until", "type": "text", "label": "Until (hh:mm)", "default": "",
                 "description": "A time of day, such as 23:00."},
            ],
        },
        "stage_timer.pause": {
            "label": "Pause Countdown", "icon": "pause", "handler": "action_pause", "params": [],
        },
        "stage_timer.resume": {
            "label": "Resume Countdown", "icon": "play", "handler": "action_resume", "params": [],
        },
        "stage_timer.reset": {
            "label": "Clear Countdown", "icon": "rotate-ccw", "handler": "action_reset", "params": [],
        },
        "stage_timer.add": {
            "label": "Add Minutes",
            "description": "Add time to the countdown (a negative number takes it away).",
            "icon": "plus",
            "handler": "action_add",
            "params": [{"key": "minutes", "type": "float", "label": "Minutes", "default": 1}],
        },
        "stage_timer.message": {
            "label": "Show Message",
            "icon": "message-square",
            "handler": "action_message",
            "params": [{"key": "text", "type": "text", "label": "Message", "required": True}],
        },
        "stage_timer.clear_message": {
            "label": "Clear Message", "icon": "x", "handler": "action_clear_message", "params": [],
        },
    }

    def __init__(self):
        self.api = None
        self.label = ""
        self.ends_at = None     # running: when it reaches zero
        self.left = None        # paused: the seconds left
        self.fired = False
        self.song_started = None

    async def start(self, api):
        self.api = api
        await self.api.state_set("message", "")
        await self.api.state_set("song", await self.api.state_get("violet.show.song") or "")
        await self.api.state_subscribe("violet.show.index", self._on_song)
        await self.tick()
        self.api.create_periodic_task(self.tick, 1.0, name="stage_timer_tick")

    async def stop(self):
        pass

    async def health_check(self):
        return {"status": "ok", "message": "running" if self.ends_at else "idle"}

    # ──── Actions ────

    async def action_start(self, params: dict, _context: dict) -> None:
        minutes, until = float(params.get("minutes") or 0), (params.get("until") or "").strip()
        if not minutes and not until:
            raise ValueError("give minutes or a time (hh:mm)")

        self.label = params.get("label") or ""
        self.ends_at = time.time() + minutes * 60 if minutes else _until(until)
        self.left, self.fired = None, False
        await self.tick()

    async def action_pause(self, _params: dict, _context: dict) -> None:
        if self.ends_at is None:
            return
        self.left, self.ends_at = self.ends_at - time.time(), None
        await self.tick()

    async def action_resume(self, _params: dict, _context: dict) -> None:
        if self.left is None:
            return
        self.ends_at, self.left = time.time() + self.left, None
        await self.tick()

    async def action_reset(self, _params: dict, _context: dict) -> None:
        self.label, self.ends_at, self.left = "", None, None
        await self.tick()

    async def action_add(self, params: dict, _context: dict) -> None:
        seconds = float(params.get("minutes") or 0) * 60
        if self._remaining() is None:
            return
        if self.ends_at is not None:
            self.ends_at += seconds
        elif self.left is not None:
            self.left += seconds
        if self._remaining() > 0:
            self.fired = False
        await self.tick()

    async def action_message(self, params: dict, _context: dict) -> None:
        await self.api.state_set("message", str(params.get("text") or ""))

    async def action_clear_message(self, _params: dict, _context: dict) -> None:
        await self.api.state_set("message", "")

    # ──── The tick ────

    def _remaining(self) -> float | None:
        if self.ends_at is not None:
            return self.ends_at - time.time()
        return self.left

    async def tick(self) -> None:
        cfg, now = self.api.config, time.time()
        remaining = self._remaining()
        seconds = None if remaining is None else math.ceil(remaining)

        level = ""
        if seconds is not None:
            amber, red = int(cfg.get("amber_minutes", 5)) * 60, int(cfg.get("red_minutes", 1)) * 60
            level = "over" if seconds <= 0 else "red" if seconds <= red else "amber" if seconds <= amber else "ok"

        clock = time.strftime("%H:%M" if cfg.get("clock_24h", True) else "%-I:%M %p", time.localtime(now))
        display = "" if seconds is None else f"{self.label} {_mmss(seconds)}".strip()

        values = {
            "label": self.label, "countdown": seconds, "level": level, "running": self.ends_at is not None,
            "display": display, "clock": clock,
            "song_time": "" if self.song_started is None else _mmss(int(now - self.song_started)),
        }
        for key, value in values.items():
            await self.api.state_set(key, value)

        if seconds is not None and seconds <= 0 and self.ends_at is not None and not self.fired:
            self.fired = True
            if cfg.get("zero_macro"):
                await self.api.macro_execute(cfg["zero_macro"])

    async def _on_song(self, _key: str, index, _old) -> None:
        self.song_started = time.time() if isinstance(index, int) and index >= 0 else None
        await self.api.state_set("song", await self.api.state_get("violet.show.song") or "")
        await self.tick()
