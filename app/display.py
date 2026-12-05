"""One worker that puts art on the TV: requests, retries, cleanup and rotation."""
import hashlib
import logging
import random
import threading
import time
from datetime import datetime

from . import config, db, images

log = logging.getLogger("display")
RETRY_SECONDS = 30
MESSAGES = {
    "tv": "Someone is watching TV. It will appear when art mode is back.",
    "on": "Waiting for art mode.",
    "standby": "The TV is in standby. It will appear when art mode is on.",
    "off": "The TV is off. It will appear when art mode is on.",
    "unreachable": "Can't reach the TV. Still trying.",
}


class Display:
    def __init__(self, tv):
        self.tv = tv
        self.pending = None
        self.job = {"state": "idle", "message": "", "work_id": None}
        self._wake = threading.Event()
        self._lock = threading.Lock()

    def request(self, work_id, layout, mat, pos):
        """The newest request wins."""
        with self._lock:
            self.pending = {"work_id": work_id, "layout": layout, "mat": mat, "pos": pos}
            self._set("queued", "Sending to the TV…", work_id)
        self._wake.set()

    def _set(self, state, message, work_id):
        self.job = {"state": state, "message": message, "work_id": work_id}

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="display").start()

    def _loop(self):
        while True:
            try:
                self.step()
                self.rotate()
            except Exception:
                log.exception("display worker")
            self._wake.wait(RETRY_SECONDS)
            self._wake.clear()

    def step(self):
        """Handle the pending request, if the TV is ready for it."""
        with self._lock:
            req = self.pending
        if not req:
            return
        if not self.tv.paired():
            return self._finish(req, "error", "Pair with the TV first.")
        state = self.tv.state()
        if state != "art":
            # Never interrupt what someone is watching; keep the request.
            return self._set("waiting", MESSAGES.get(state, "Waiting for the TV."), req["work_id"])
        try:
            self._set("working", "Preparing the picture…", req["work_id"])
            self._show(req)
        except Exception as e:
            log.exception("could not show %s", req["work_id"])
            return self._finish(req, "error", f"Couldn't show it: {e}"[:200])
        self._finish(req, "done", "On the TV now.")
        try:
            self.prune()
        except Exception:
            log.exception("cleanup failed")

    def _finish(self, req, state, message):
        with self._lock:
            if self.pending is req:  # a newer request keeps its own status
                self.pending = None
                self._set(state, message, req["work_id"])

    def _show(self, req):
        work = db.get_work(req["work_id"])
        if not work:
            raise RuntimeError("that work is no longer in the catalog")
        key = hashlib.sha256(
            f"{work['image_url']}|{req['layout']}|{req['mat']}|{req['pos']:.3f}".encode()).hexdigest()
        content_id = self._already_uploaded(key)
        if not content_id:
            src = images.load(images.cached(work["image_url"], "originals"))
            jpg = images.jpeg(images.render(src, req["layout"], req["mat"], req["pos"]))
            image_date = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
            self._set("working", "Uploading to the TV…", work["id"])
            content_id = self.tv.upload(jpg, image_date)
            with db.connect() as con:
                con.execute("INSERT OR REPLACE INTO uploads VALUES (?,?,?,?)",
                            (content_id, image_date, key, time.time()))
        # Rendering and uploading take a while; check again before changing the screen.
        if self.tv.state() != "art":
            raise RuntimeError("the TV left art mode, so nothing was changed")
        self.tv.show(content_id)
        with db.connect() as con:
            con.execute("UPDATE uploads SET used_at=? WHERE content_id=?", (time.time(), content_id))
            con.execute("INSERT INTO history (work_id,layout,mat,pos,shown_at) VALUES (?,?,?,?,?)",
                        (work["id"], req["layout"], req["mat"], req["pos"], time.time()))

    def _already_uploaded(self, key):
        with db.connect() as con:
            row = con.execute("SELECT content_id, image_date FROM uploads WHERE render_key=?",
                              (key,)).fetchone()
        if row and self.tv.my_photos().get(row["content_id"]) == row["image_date"]:
            return row["content_id"]
        return None

    def prune(self):
        """Delete our older uploads. Anything we did not put there is left alone."""
        with db.connect() as con:
            old = con.execute("SELECT content_id, image_date FROM uploads ORDER BY used_at DESC "
                              "LIMIT -1 OFFSET ?", (max(1, config.KEEP_UPLOADS),)).fetchall()
        if not old:
            return
        on_tv = self.tv.my_photos()
        current = self.tv.current()
        doomed, forget = [], []
        for row in old:
            cid = row["content_id"]
            if cid == current:
                continue
            # Both id and date must match, in case the TV reused an id for someone's photo.
            if on_tv.get(cid) == row["image_date"]:
                doomed.append(cid)
            forget.append(cid)
        if doomed:
            self.tv.delete(doomed)
        with db.connect() as con:
            con.executemany("DELETE FROM uploads WHERE content_id=?", [(c,) for c in forget])

    def rotate(self):
        hours = float(db.get_setting("rotation_hours", 0))
        if hours <= 0 or self.pending or not self.tv.paired():
            return
        with db.connect() as con:
            last = con.execute("SELECT work_id, shown_at FROM history ORDER BY id DESC LIMIT 1").fetchone()
            favorites = [r[0] for r in con.execute(
                "SELECT f.work_id FROM favorites f JOIN works w ON w.id=f.work_id")]
        since = max(last["shown_at"] if last else 0, float(db.get_setting("rotation_set", 0)))
        if time.time() - since < hours * 3600:
            return
        choices = [f for f in favorites if not last or f != last["work_id"]]
        if not choices or self.tv.state() != "art":
            return
        work = db.get_work(random.choice(choices))
        self.request(work["id"], "fill" if work["fit"] == "full" else "mat", "ivory", 0.5)
