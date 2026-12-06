"""The rotation rules: what plays when, and the moments the picture will change.

A day plan is a list of scenes (days, a time range, and a playlist or "hold") with a fallback for
everything else. Starting a scene changes the picture at once; within a scene the playlist's own
interval applies. Everything here is arithmetic on timestamps, so the Schedule tab's forecast and
the worker that does the changing cannot disagree.
"""
import json
import re
import time
from datetime import datetime, time as dtime, timedelta, tzinfo
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from . import db

HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
FAVORITES = 1
LOOKAHEAD_DAYS = 15


def _clock(v):
    if not isinstance(v, str) or not HHMM.match(v):
        raise ValueError("times look like 07:30")
    return v


class Scene(BaseModel):
    days: list[int] = [0, 1, 2, 3, 4, 5, 6]  # Monday is 0
    start: str = "18:00"
    end: str = "23:00"
    playlist: int | None = None  # None means hold: nothing changes

    @field_validator("start", "end")
    @classmethod
    def _hm(cls, v):
        return _clock(v)

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if not v or any(d not in range(7) for d in v):
            raise ValueError("pick at least one day")
        return sorted(set(v))

    @model_validator(mode="after")
    def _differ(self):
        if self.start == self.end:
            raise ValueError("a scene needs different start and end times")
        return self


class Override(BaseModel):
    """Someone chose a playlist by hand, until the day plan next moves on."""
    playlist: int
    start: float
    until: float | None = None


class Config(BaseModel):
    enabled: bool = False
    mode: Literal["interval", "times"] = "interval"
    every: float = Field(6, ge=1 / 12, le=24 * 30)  # hours between changes
    times: list[str] = ["08:00", "20:00"]  # clock times, for mode "times"
    order: Literal["sequence", "shuffle", "stale"] = "sequence"
    otherwise: int | None = FAVORITES  # what plays outside every scene; None holds
    scenes: list[Scene] = Field([], max_length=24)  # the first that matches wins
    override: Override | None = None
    tz: str = ""  # empty means the server's own zone

    @field_validator("times")
    @classmethod
    def _times(cls, v):
        return sorted({_clock(t) for t in v})

    @field_validator("tz")
    @classmethod
    def _tz(cls, v):
        if v:
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                raise ValueError("unknown time zone") from None
        return v

    @model_validator(mode="after")
    def _consistent(self):
        if self.mode == "times" and not self.times:
            raise ValueError("add at least one time")
        return self


def load():
    raw = db.get_setting("schedule")
    if raw:
        try:
            data = json.loads(raw)
            if data.pop("window", False) and "scenes" not in data:  # the old "only change between"
                data["scenes"] = [{"days": data.get("days", list(range(7))), "playlist": FAVORITES,
                                   "start": data.get("start", "08:00"), "end": data.get("end", "22:00")}]
                data["otherwise"] = None
            cfg = Config(**data)
            if cfg.override and cfg.override.until and cfg.override.until <= time.time():
                cfg.override = None
            return cfg
        except Exception:
            pass
    hours = float(db.get_setting("rotation_hours", 0))  # from before there was a schedule
    return Config(enabled=hours > 0, every=hours or 6)


def save(cfg):
    db.set_setting("schedule", json.dumps(cfg.model_dump()))


def timing(cfg):
    """The parts that start the countdown over when they change."""
    return (cfg.enabled, cfg.mode, cfg.every, cfg.times)


def playlist_rules():
    with db.connect() as con:
        return {r["id"]: {"every": r["every"], "ordering": r["ordering"]}
                for r in con.execute("SELECT id, every, ordering FROM playlists")}


def effective(cfg, playlist, rules=None):
    """The timing and order that apply while this playlist plays."""
    r = (rules or {}).get(playlist) or {}
    return {"mode": "interval" if r.get("every") else cfg.mode, "every": r.get("every") or cfg.every,
            "order": r.get("ordering") or cfg.order}


def zone(cfg) -> tzinfo:
    if cfg.tz:
        try:
            return ZoneInfo(cfg.tz)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return datetime.now().astimezone().tzinfo


def _minutes(s):
    return int(s[:2]) * 60 + int(s[3:])


def _covers(scene, d):
    now, start, end = d.hour * 60 + d.minute, _minutes(scene.start), _minutes(scene.end)
    if start < end:
        return start <= now < end and d.weekday() in scene.days
    if now >= start:  # a scene that runs past midnight belongs to the day it opened
        return d.weekday() in scene.days
    return now < end and (d.weekday() - 1) % 7 in scene.days


def active(cfg, t):
    """What plays at this moment: a playlist id, or None for hold."""
    o = cfg.override
    if o and o.start <= t and (o.until is None or t < o.until):
        return o.playlist
    d = datetime.fromtimestamp(t, zone(cfg))
    for scene in cfg.scenes:
        if _covers(scene, d):
            return scene.playlist
    return cfg.otherwise


def _edges(cfg, after):
    """Every moment in the next fortnight when a scene starts or ends."""
    tz, out = zone(cfg), set()
    base = datetime.fromtimestamp(after, tz).date()
    for scene in cfg.scenes:
        s, e = _minutes(scene.start), _minutes(scene.end)
        for i in range(-1, LOOKAHEAD_DAYS + 1):
            day = base + timedelta(days=i)
            if day.weekday() in scene.days:
                end_day = day if s < e else day + timedelta(days=1)
                out.add(datetime.combine(day, dtime(s // 60, s % 60), tz).timestamp())
                out.add(datetime.combine(end_day, dtime(e // 60, e % 60), tz).timestamp())
    if cfg.override:
        out.update(t for t in (cfg.override.start, cfg.override.until) if t)
    return sorted(t for t in out if after < t <= after + LOOKAHEAD_DAYS * 86400)


def _arrival(cfg, after):
    """The first moment after `after` when a different playlist starts playing."""
    for e in _edges(cfg, after):
        a = active(cfg, e)
        if a is not None and a != active(cfg, e - 1):
            return e
    return None


def next_active(cfg, t):
    """The first moment at or after t when changing is allowed (not on hold), or None."""
    if active(cfg, t) is not None:
        return t
    for e in _edges(cfg, t):
        if active(cfg, e) is not None:
            return e
    return None


def next_scene_change(cfg, t):
    """When what the day plan wants next differs from now, ignoring any hand-picked playlist."""
    plain = cfg.model_copy(update={"override": None})
    now = active(plain, t)
    return next((e for e in _edges(plain, t) if active(plain, e) != now), None)


def next_change(cfg, after, hold=None, rules=None):
    """When the picture changes next, given it last changed at `after`: when a different playlist
    starts, or when the current one is due. `hold` overrides the interval for the work now showing."""
    current = active(cfg, after)
    arrival = _arrival(cfg, after)
    due = None
    if current is not None:
        how = effective(cfg, current, rules)
        limit = arrival or after + LOOKAHEAD_DAYS * 86400
        if how["mode"] == "interval":
            at = after + (hold or how["every"]) * 3600
            due = at if at < limit and active(cfg, at) == current else None
        else:
            tz = zone(cfg)
            day = datetime.fromtimestamp(after, tz).date()
            for i in range(LOOKAHEAD_DAYS + 1):
                for hm in cfg.times:
                    at = datetime.combine(day + timedelta(days=i), dtime(int(hm[:2]), int(hm[3:])), tz).timestamp()
                    if after < at < limit and active(cfg, at) == current:
                        due = at
                        break
                if due:
                    break
    return min((t for t in (arrival, due) if t is not None), default=None)
