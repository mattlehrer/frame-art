"""One worker that puts art on the TV: requests, retries, cleanup and rotation."""
import hashlib
import logging
import threading
import time

from . import config, db, images, schedule

log = logging.getLogger("display")
RETRY_SECONDS = 30
MESSAGES = {
    "tv": "Someone is watching TV. It will appear when art mode is back.",
    "on": "Waiting for art mode.",
    "standby": "The TV is in standby. It will appear when art mode is on.",
    "off": "The TV is off. It will appear when art mode is on.",
    "unreachable": f"Can't reach the TV at {config.TV_HOST}. Still trying.",
}


def caption(work) -> str:
    """Text for the TV's corner overlay. The TV shows the upload's "date" field verbatim."""
    title = (work["title"] or "Untitled").strip()
    artist = (work["artist"] or "").strip()
    text = f"{title} — {artist}" if artist else title
    return text if len(text) <= 80 else text[:79] + "…"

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
        except images.Cancelled:
            # A newer request arrived; the loop wakes straight away to handle it.
            log.info("dropped %s for a newer request", req["work_id"])
            return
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
            superseded = lambda: self.pending is not req  # noqa: E731
            src = images.load(images.cached(work["image_url"], "originals",
                                            for_tv=True, stop=superseded))
            jpg = images.jpeg(images.render(src, req["layout"], req["mat"], req["pos"]))
            if superseded():
                raise images.Cancelled()
            image_date = caption(work)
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
            con.execute("DELETE FROM queue WHERE work_id=?", (work["id"],))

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
        cfg = schedule.load()
        if not cfg.enabled or self.pending or not self.tv.paired():
            return
        plan = rotation_plan(roll=True)
        if not plan["upcoming"] or not plan["due"]:
            return
        if self.tv.state() != "art":
            log.info("rotation is due but the TV is not in art mode")
            return
        work = db.get_work(plan["upcoming"][0])
        log.info("rotating to %s", work["id"])
        self.request(work["id"], *rotation_look(work))


def rotation_look(work, prefs=None):
    """How rotation shows a work: what was chosen for it, else the usual: fill if it fits, else a mat."""
    p = prefs if prefs is not None else db.get_prefs([work["id"]]).get(work["id"], {})
    layout = p.get("layout") or ("fill" if work["fit"] == "full" else "mat")
    if layout == "fill" and not work["can_fill"]:
        layout = "mat"
    mat = p.get("mat") if p.get("mat") in images.MATS else "ivory"
    pos = p["pos"] if p.get("pos") is not None else 0.5
    return layout, mat, pos


def _rank(seed, work_id):
    return hashlib.sha1(f"{seed}:{work_id}".encode()).hexdigest()


def members(con, playlist):
    """The works a playlist rotates through, in the order they were added, minus any left out."""
    if playlist == schedule.FAVORITES:
        sql = ("SELECT f.work_id FROM favorites f JOIN works w ON w.id=f.work_id "
               "WHERE f.work_id NOT IN (SELECT work_id FROM left_out WHERE playlist_id=?1) ORDER BY f.added, f.work_id")
    else:
        sql = ("SELECT i.work_id FROM playlist_items i JOIN works w ON w.id=i.work_id WHERE i.playlist_id=?1 "
               "AND i.work_id NOT IN (SELECT work_id FROM left_out WHERE playlist_id=?1) ORDER BY i.added, i.work_id")
    return [r[0] for r in con.execute(sql, (playlist,))]


def rotation_plan(roll=False, now=None, playlist=None):
    """What rotation does next, and in what order, for one playlist (default: the one playing now).

    sequence: in the order works were added, carrying on from the last one shown.
    shuffle: a random order that shows every work once before any comes round again.
    stale: whatever has been on screen longest ago, or never.
    Works moved to the front by hand come first. `roll` lets a finished shuffle lap be recorded."""
    now = now or time.time()
    cfg = schedule.load()
    rules = schedule.playlist_rules()
    playing = schedule.active(cfg, now)
    pid = playlist if playlist is not None else playing
    with db.connect() as con:
        favorites = members(con, pid) if pid is not None else []
        last = con.execute("SELECT work_id, shown_at FROM history ORDER BY id DESC LIMIT 1").fetchone()
        queued = [r[0] for r in con.execute("SELECT work_id FROM queue WHERE playlist_id=? ORDER BY pos", (pid,))]
        shown = dict(con.execute("SELECT work_id, max(shown_at) FROM history GROUP BY work_id").fetchall())
    how = schedule.effective(cfg, pid, rules)["order"] if pid is not None else cfg.order
    if how == "shuffle":
        seed_key, began_key = f"shuffle_seed:{pid}", f"shuffle_began:{pid}"
        seed, began = int(db.get_setting(seed_key, 1)), float(db.get_setting(began_key, 0))
        left = [w for w in favorites if shown.get(w, -1) < began]
        if favorites and not left:  # every work has had its turn: start a new lap
            seed, began, left = seed + 1, now, list(favorites)
            if roll:
                db.set_setting(seed_key, seed)
                db.set_setting(began_key, began)
        order = sorted(left, key=lambda w: _rank(seed, w))
        order += [w for w in sorted(favorites, key=lambda w: _rank(seed + 1, w)) if w not in left]
    elif how == "stale":
        order = sorted(favorites, key=lambda w: shown.get(w, 0))  # ties keep the order they were added
    else:
        # Carry on from the last work shown, even if someone showed something else in between.
        done = [w for w in favorites if w in shown]
        last_fav = max(done, key=lambda w: shown[w]) if done else None
        start = favorites.index(last_fav) + 1 if last_fav else 0
        order = favorites[start:] + favorites[:start]
    if last and order and order[0] == last["work_id"]:
        order = order[1:] + order[:1][:len(order) - 1]  # never "change" to what is already showing
    here = set(order)
    order = [w for w in queued if w in here] + [w for w in order if w not in set(queued)]
    since = max(last["shown_at"] if last else 0, float(db.get_setting("rotation_set", 0)))
    prefs = db.get_prefs([last["work_id"]]) if last else {}
    hold = (prefs.get(last["work_id"]) or {}).get("hold_hours") if last else None
    raw = schedule.next_change(cfg, since, hold, rules) if cfg.enabled else None
    if raw is None:
        next_at = None
    elif raw > now:
        next_at = raw
    else:  # due: now, unless the day plan has it on hold
        next_at = schedule.next_active(cfg, now)
    return {"cfg": cfg, "rules": rules, "since": since, "next_at": next_at, "playlist": pid, "playing": playing,
            "due": bool(raw is not None and raw <= now and playing is not None),
            "upcoming": order, "favorites": len(favorites)}
