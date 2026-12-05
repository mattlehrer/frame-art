"""Keeps the local catalog of Frame-ready works up to date."""
import logging
import threading
import time

from . import config, db, fit, net
from .sources import SOURCES

log = logging.getLogger("indexer")
status = {"running": False, "source": None, "errors": {}}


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


def sync_due():
    status["running"] = True
    for name in SOURCES:
        if time.time() - float(db.get_setting(f"synced:{name}", 0)) < config.SYNC_HOURS * 3600:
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


def start():
    threading.Thread(target=_loop, daemon=True, name="indexer").start()
