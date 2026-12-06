"""The rotation rules: when the picture may change, and the moments it will.

Everything here is pure arithmetic on timestamps, so the Schedule tab's forecast and the worker
that does the changing cannot disagree.
"""
import json
import re
from datetime import datetime, time as dtime, timedelta, tzinfo
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator

from . import db

HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Config(BaseModel):
    enabled: bool = False
    mode: Literal["interval", "times"] = "interval"
    every: float = Field(6, ge=1 / 12, le=24 * 30)  # hours between changes
    times: list[str] = ["08:00", "20:00"]  # clock times, for mode "times"
    order: Literal["sequence", "shuffle", "stale"] = "sequence"
    window: bool = False  # only change inside the hours below
    start: str = "08:00"
    end: str = "22:00"
    days: list[int] = [0, 1, 2, 3, 4, 5, 6]  # Monday is 0
    tz: str = ""  # empty means the server's own zone

    @field_validator("times", "start", "end", mode="before")
    @classmethod
    def _clock(cls, v):
        for t in v if isinstance(v, list) else [v]:
            if not isinstance(t, str) or not HHMM.match(t):
                raise ValueError("times look like 07:30")
        return sorted(set(v)) if isinstance(v, list) else v

    @field_validator("days")
    @classmethod
    def _days(cls, v):
        if any(d not in range(7) for d in v):
            raise ValueError("days are 0 to 6")
        return sorted(set(v))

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
        if self.window and not self.days:
            raise ValueError("pick at least one day")
        if self.window and self.start == self.end:
            raise ValueError("the window needs different start and end times")
        return self


def load():
    raw = db.get_setting("schedule")
    if raw:
        try:
            return Config(**json.loads(raw))
        except Exception:
            pass
    hours = float(db.get_setting("rotation_hours", 0))  # from before there was a schedule
    return Config(enabled=hours > 0, every=hours or 6)


def save(cfg):
    db.set_setting("schedule", json.dumps(cfg.model_dump()))


def timing(cfg):
    """The parts that start the countdown over when they change."""
    return (cfg.enabled, cfg.mode, cfg.every, cfg.times, cfg.window, cfg.start, cfg.end, cfg.days)


def zone(cfg) -> tzinfo:
    if cfg.tz:
        try:
            return ZoneInfo(cfg.tz)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return datetime.now().astimezone().tzinfo


def _minutes(s):
    return int(s[:2]) * 60 + int(s[3:])


def allowed(cfg, t):
    """May the picture change at this moment?"""
    if not cfg.window:
        return True
    d = datetime.fromtimestamp(t, zone(cfg))
    now, start, end = d.hour * 60 + d.minute, _minutes(cfg.start), _minutes(cfg.end)
    if start < end:
        return start <= now < end and d.weekday() in cfg.days
    if now >= start:  # a window that runs past midnight belongs to the day it opened
        return d.weekday() in cfg.days
    return now < end and (d.weekday() - 1) % 7 in cfg.days


def opening(cfg, t):
    """The first moment at or after t when changing is allowed, or None."""
    if allowed(cfg, t):
        return t
    tz, start = zone(cfg), _minutes(cfg.start)
    day = datetime.fromtimestamp(t, tz).date()
    for i in range(9):
        d = day + timedelta(days=i)
        at = datetime.combine(d, dtime(start // 60, start % 60), tz).timestamp()
        if at >= t and d.weekday() in cfg.days:
            return at
    return None


def next_change(cfg, after, hold=None):
    """When the change after one at `after` happens. `hold` overrides the interval for this one."""
    if cfg.mode == "interval":
        return opening(cfg, after + (hold or cfg.every) * 3600)
    tz = zone(cfg)
    day = datetime.fromtimestamp(after, tz).date()
    for i in range(15):
        for hm in cfg.times:
            at = datetime.combine(day + timedelta(days=i), dtime(int(hm[:2]), int(hm[3:])), tz).timestamp()
            if at > after and allowed(cfg, at):
                return at
    return None
