"""Keeps the local catalog of Frame-ready works up to date."""
import logging
import threading
import time

from . import config, db, fit, net
from .sources import SOURCES
from .sources.common import Unavailable

log = logging.getLogger("indexer")
status = {"running": False, "source": None, "errors": {}, "crawls": {}}
BATCH = 20


def prepare(raw: dict) -> dict | None:
    """Add fit information, or drop works that would not look good."""
    result = fit.assess(raw["width"], raw["height"])
    if result is None or not raw.get("type"):
        return None
    return {**raw, "fit": result.kind, "can_fill": int(result.can_fill), "crop_loss": result.crop_loss}


def sync_source(name: str):
    started = time.time()
    status["source"] = name
    for page in SOURCES[name].pages(net.session()):
        db.upsert_works([w for w in map(prepare, page) if w])
    # Only reached when every page succeeded, so unseen rows really are gone.
    with db.connect() as con:
        con.execute("DELETE FROM works WHERE source=? AND seen<?", (name, started))
    db.set_setting(f"synced:{name}", time.time())


def _save(works, checked):
    db.upsert_works(works)
    with db.connect() as con:
        con.executemany("INSERT OR REPLACE INTO checked VALUES (?,?)", [(c, time.time()) for c in checked])
    works.clear()
    checked.clear()


def crawl(name: str, pause=time.sleep):
    """Work through a one-at-a-time source. Safe to interrupt; it resumes where it was."""
    source, session = SOURCES[name], net.session()
    scope, rate = getattr(config, f"{name.upper()}_SCOPE"), getattr(config, f"{name.upper()}_PER_SECOND")
    # Listing can take a while, so say we are busy before it starts.
    progress = status["crawls"][name] = {"label": source.LABEL, "done": 0, "total": 0, "paused": False}
    wanted = {f"{name}:{i}": i for i in source.ids(session, scope)}
    cutoff = time.time() - config.RECHECK_DAYS * 86400
    with db.connect() as con:
        fresh = {r[0] for r in con.execute("SELECT id FROM checked WHERE at>?", (cutoff,))}
        gone = [(r[0],) for r in con.execute("SELECT id FROM works WHERE source=?", (name,))
                if r[0] not in wanted]
        if wanted:
            con.executemany("DELETE FROM works WHERE id=?", gone)
    todo = [key for key in wanted if key not in fresh]
    progress.update(done=len(wanted) - len(todo), total=len(wanted))
    works, checked, wait, failures = [], [], 60, 0
    i = 0
    while i < len(todo):
        key = todo[i]
        try:
            raw = source.fetch(session, wanted[key])
        except Unavailable as e:
            # Back off and respect the refusal; give up on one work after a few tries.
            _save(works, checked)
            failures += 1
            progress["paused"] = True
            log.warning("%s unavailable (%s), waiting %ds", name, e, wait)
            pause(wait)
            wait = min(wait * 2, 3600)
            if failures >= 3:
                i, failures = i + 1, 0
            continue
        progress["paused"] = False
        wait, failures = 60, 0
        work = prepare(raw) if raw else None
        if work:
            works.append(work)
        else:
            with db.connect() as con:  # no longer suitable
                con.execute("DELETE FROM works WHERE id=?", (key,))
        checked.append(key)
        i += 1
        progress["done"] += 1
        if len(checked) >= BATCH:
            _save(works, checked)
        pause(1 / rate)
    _save(works, checked)
    db.set_setting(f"synced:{name}", time.time())


def sync_due():
    status["running"] = True
    for name, source in SOURCES.items():
        if getattr(source, "INCREMENTAL", False):
            continue
        hours = getattr(source, "SYNC_HOURS", config.SYNC_HOURS)  # some catalogs are big
        if time.time() - float(db.get_setting(f"synced:{name}", 0)) < hours * 3600:
            continue
        try:
            sync_source(name)
            status["errors"].pop(name, None)
        except Exception as e:
            log.exception("sync failed for %s", name)
            status["errors"][name] = str(e)[:200]
    status.update(running=False, source=None)


def _loop():
    while True:
        sync_due()
        time.sleep(900)


def _crawl_loop(name):
    while True:
        if time.time() - float(db.get_setting(f"synced:{name}", 0)) >= config.SYNC_HOURS * 3600:
            try:
                crawl(name)
                status["errors"].pop(name, None)
            except Exception as e:
                log.exception("crawl failed for %s", name)
                status["errors"][name] = str(e)[:200]
            status["crawls"].pop(name, None)
        time.sleep(900)


def start():
    threading.Thread(target=_loop, daemon=True, name="indexer").start()
    # Crawls take hours, so they get their own thread and don't hold up the others.
    for name, source in SOURCES.items():
        if getattr(source, "INCREMENTAL", False) and getattr(config, f"{name.upper()}_SCOPE"):
            threading.Thread(target=_crawl_loop, args=(name,), daemon=True, name=f"crawl-{name}").start()
