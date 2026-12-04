"""
Venue Schedule for dMix Companion

Opens and closes the venue on its days: at the opening time it runs the opening macro (power-up scene,
background music), at the closing time the closing one (safe scene). A closing time earlier than the
opening time is after midnight and belongs to the night before. A time missed while the server was off
is not run late: a restart mid-show never recalls a scene.

State (plugin.venue_schedule.*): open (bool), status ("Open until 23:00", "Closed, opens Sat 10:00").
"""

import datetime

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
LATE = datetime.timedelta(minutes=2)    # how late a tick may still run its time


def parse_days(text: str) -> set[int]:
    """'mon-fri, sun' → {0, 1, 2, 3, 4, 6}"""
    out = set()
    for part in (text or "").lower().replace(",", " ").split():
        first, _, last = part.partition("-")
        if first not in DAYS or (last and last not in DAYS):
            raise ValueError(f"'{part}' — use mon, tue, … sun, or a range like mon-fri")
        a, b = DAYS.index(first), DAYS.index(last or first)
        out.update((a + i) % 7 for i in range((b - a) % 7 + 1))
    return out


def parse_time(text: str) -> datetime.time:
    try:
        return datetime.datetime.strptime(text.strip(), "%H:%M").time()
    except ValueError:
        raise ValueError(f"'{text}' is not a time like 09:30")


def events(day: datetime.date, days: set[int], opens: datetime.time, closes: datetime.time) -> list:
    """The (when, "open"/"close") on this calendar day."""
    out = []
    if day.weekday() in days:
        out.append((datetime.datetime.combine(day, opens), "open"))
    night_before = (day - datetime.timedelta(days=1)).weekday() in days
    if (closes > opens and day.weekday() in days) or (closes <= opens and night_before):
        out.append((datetime.datetime.combine(day, closes), "close"))
    return sorted(out)


def is_open(now: datetime.datetime, days, opens, closes) -> bool:
    """What the schedule says now: the last event of today or yesterday."""
    past = [e for d in (now.date() - datetime.timedelta(days=1), now.date())
            for e in events(d, days, opens, closes) if e[0] <= now]
    return bool(past) and past[-1][1] == "open"


def next_event(now: datetime.datetime, days, opens, closes):
    for i in range(8):
        for when, what in events(now.date() + datetime.timedelta(days=i), days, opens, closes):
            if when > now:
                return when, what
    return None


class VenueSchedulePlugin:

    PLUGIN_INFO = {
        "id": "venue_schedule",
        "name": "Venue Schedule",
        "version": "1.0.0",
        "author": "Violet Audio",
        "description": "Opens and closes the venue on its days: a macro at opening time, another at closing time.",
        "category": "utility",
        "license": "MIT",
        "platforms": ["all"],
        "min_openavc_version": "0.10.3",
        "capabilities": ["state_read", "state_write", "macro_execute"],
        "usage": (
            "**1. Make two macros**: one that opens the venue (recall the power-up scene, start the background "
            "music) and one that closes it (the safe scene, the music off).\n\n"
            "**2. In Settings**, set the opening and closing times, the days (`mon-sat`, or `mon-fri, sun`) "
            "and the two macros. A closing time earlier than the opening time (02:00) is after midnight.\n\n"
            "**Open Now** and **Close Now** (macro actions) run them by hand. A time missed while dMix "
            "Companion was off is not run later."
        ),
    }

    CONFIG_SCHEMA = {
        "opens": {"type": "string", "label": "Opens at", "default": "10:00", "placeholder": "10:00"},
        "closes": {"type": "string", "label": "Closes at", "default": "23:00", "placeholder": "23:00"},
        "days": {"type": "string", "label": "Days", "default": "mon-sun", "placeholder": "mon-sat"},
        "open_macro": {"type": "macro_ref", "label": "At opening, run", "default": ""},
        "close_macro": {"type": "macro_ref", "label": "At closing, run", "default": ""},
    }

    EXTENSIONS = {
        "status_cards": [
            {
                "id": "venue_schedule_status",
                "label": "Venue Schedule",
                "icon": "calendar-clock",
                "metrics": [{"key": "plugin.venue_schedule.status", "label": "Venue"}],
            },
        ],
    }

    MACRO_ACTIONS = {
        "venue_schedule.open": {"label": "Open Now", "icon": "door-open", "handler": "action_open", "params": []},
        "venue_schedule.close": {"label": "Close Now", "icon": "door-closed", "handler": "action_close", "params": []},
    }

    def __init__(self):
        self.api = None
        self.ran: set[datetime.datetime] = set()

    async def start(self, api):
        self.api = api
        cfg = api.config
        self.days = parse_days(cfg.get("days", "mon-sun"))
        self.opens, self.closes = parse_time(cfg.get("opens", "10:00")), parse_time(cfg.get("closes", "23:00"))
        self.open = is_open(datetime.datetime.now(), self.days, self.opens, self.closes)
        await self.publish()
        self.api.create_periodic_task(self.tick, 20.0, name="venue_schedule_tick")

    async def stop(self):
        pass

    async def health_check(self):
        return {"status": "ok", "message": "open" if self.open else "closed"}

    async def action_open(self, _params: dict, _context: dict) -> None:
        await self.run("open")

    async def action_close(self, _params: dict, _context: dict) -> None:
        await self.run("close")

    async def run(self, what: str) -> None:
        self.open = what == "open"
        await self.publish()
        macro = self.api.config.get(f"{what}_macro")
        if macro:
            await self.api.macro_execute(macro)
        self.api.log(f"Venue {'opened' if self.open else 'closed'}")

    async def tick(self) -> None:
        now = datetime.datetime.now()
        for when, what in events(now.date(), self.days, self.opens, self.closes):
            if when <= now < when + LATE and when not in self.ran:
                self.ran.add(when)
                await self.run(what)
        await self.publish()

    async def publish(self) -> None:
        nxt = next_event(datetime.datetime.now(), self.days, self.opens, self.closes)
        if self.open:
            status = f"Open until {nxt[0]:%H:%M}" if nxt else "Open"
        else:
            status = f"Closed, opens {nxt[0]:%a %H:%M}" if nxt and nxt[1] == "open" else "Closed"
        await self.api.state_set("open", self.open)
        await self.api.state_set("status", status)
