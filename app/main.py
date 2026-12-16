import hashlib
import logging
import os
import sys
import threading
import time
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import artists, config, db, display, images, indexer, schedule, search, tv, uploads
from .sources import SOURCES

LABELS = {**{k: m.LABEL for k, m in SOURCES.items()}, uploads.SOURCE: uploads.LABEL}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"
frame = tv.FrameTV()
screen = display.Display(frame)
_tv_state = {"value": "unknown", "at": 0.0}
STARTED = time.time()


def _code_hash():
    """A fingerprint of the running code, to tell which build is deployed when no commit was given.
    The same as: cd app && find . -name '*.py' | sort | xargs cat | shasum -a 256"""
    root = Path(__file__).parent
    h = hashlib.sha256()
    for path in sorted(root.rglob("*.py"), key=lambda p: "./" + p.relative_to(root).as_posix()):
        h.update(path.read_bytes())
    return h.hexdigest()[:12]


VERSION = {"commit": os.environ.get("SOURCE_COMMIT", "").strip()[:12] or None, "code": _code_hash()}


@asynccontextmanager
async def lifespan(app):
    if not config.TV_HOST:
        raise RuntimeError("Set TV_HOST to the IP address of your Frame TV.")
    db.init()
    if config.BACKGROUND:
        indexer.start()
        screen.start()
    yield


app = FastAPI(title="Frame Art", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def revalidate_page(request, call_next):
    """Make browsers check for a new page and script, so a redeploy takes effect at once."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, **VERSION, "up_seconds": round(time.time() - STARTED)}


@app.get("/api/debug")
def debug():
    """What the TV worker is doing, and where every thread is, for when a push hangs."""
    worker = screen.worker
    frame_ = sys._current_frames().get(worker.ident) if worker else None
    return {**VERSION, "up_seconds": round(time.time() - STARTED), "job": screen.job,
            "worker": screen.health(),
            "worker_stack": "".join(traceback.format_stack(frame_)).splitlines() if frame_ else None}


@app.get("/api/debug/threads", response_class=PlainTextResponse)
def debug_threads():
    frames = sys._current_frames()
    return "\n".join(f"--- {t.name}\n" + "".join(traceback.format_stack(frames[t.ident]))
                     for t in threading.enumerate() if t.ident in frames)


def work_or_404(work_id):
    work = db.get_work(work_id)
    if not work:
        raise HTTPException(404, "unknown work")
    return work


def is_favorite(work_id):
    with db.connect() as con:
        return bool(con.execute("SELECT 1 FROM favorites WHERE work_id=?", (work_id,)).fetchone())


@app.get("/api/works")
def works(q: str = Query("", max_length=200), shelf: str = "", type: str = "", source: str = "",
          full_only: bool = False, seed: int = 1, offset: int = Query(0, ge=0),
          limit: int = Query(48, ge=1, le=100), artist: str = Query("", max_length=300)):
    return search.search(q, shelf, type, source, full_only, seed, offset, limit, artist)


@app.get("/api/works/{work_id}")
def work(work_id: str):
    w = work_or_404(work_id)
    with db.connect() as con:
        member = [r[0] for r in con.execute("SELECT playlist_id FROM playlist_items WHERE work_id=?", (work_id,))]
    return {**w, "source_label": LABELS.get(w["source"], w["source"]), "favorite": is_favorite(work_id), "playlists": member,
            "similar": search.similar(w),
            "artist_searchable": bool(artists.key(w["artist"]))}


@app.get("/api/meta")
def meta():
    return {"shelves": [{"id": k, "label": v[0]} for k, v in search.SHELVES.items()],
            "sources": [{"id": k, "label": label} for k, label in LABELS.items()],
            "mats": {k: "#%02x%02x%02x" % v for k, v in images.MATS.items()}}


def _image(data: bytes, max_age=86400):
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": f"max-age={max_age}"})


@app.get("/img/thumb/{work_id}")
def thumb(work_id: str):
    w = work_or_404(work_id)
    try:
        return _image(images.thumbnail(w["thumb_url"]))
    except Exception as e:
        raise HTTPException(502, "image unavailable") from e


Layout = Literal["mat", "fill"]


def check_layout(w, layout):
    if layout == "fill" and not w["can_fill"]:
        raise HTTPException(422, "this work can't fill the screen without losing too much")


@app.get("/img/preview/{work_id}")
def preview(work_id: str, layout: Layout = "mat", mat: str = "ivory", pos: float = Query(0.5, ge=0, le=1)):
    w = work_or_404(work_id)
    check_layout(w, layout)
    try:
        src = images.load(images.cached(w["thumb_url"], "thumbs"))
    except Exception as e:
        raise HTTPException(502, "image unavailable") from e
    return _image(images.jpeg(images.render(src, layout, mat, pos, width=1280), 85))


class ShowRequest(BaseModel):
    id: str
    layout: Layout = "mat"
    mat: str = "ivory"
    pos: float = Field(0.5, ge=0, le=1)


@app.post("/api/show", status_code=202)
def show(req: ShowRequest):
    check_layout(work_or_404(req.id), req.layout)
    if not frame.paired():
        raise HTTPException(409, "Pair with the TV first.")
    screen.request(req.id, req.layout, req.mat if req.mat in images.MATS else "ivory", req.pos)
    return screen.job


@app.get("/api/status")
def status():
    if time.time() - _tv_state["at"] > 15:
        _tv_state.update(at=time.time())
        _tv_state["value"] = frame.state() if frame.paired() else "unpaired"
    with db.connect() as con:
        count = con.execute("SELECT count(*) FROM works").fetchone()[0]
        last = con.execute(
            "SELECT w.id, w.title, w.artist FROM history h JOIN works w ON w.id=h.work_id "
            "ORDER BY h.id DESC LIMIT 1").fetchone()
    return {"tv": _tv_state["value"], "paired": frame.paired(), "job": screen.job,
            "last_shown": dict(last) if last else None,
            "index": {"count": count, **indexer.status}}


@app.post("/api/tv/pair")
def pair():
    try:
        frame.pair()
    except Exception as e:
        raise HTTPException(502, "Pairing failed. Turn the TV on, then press Allow when it asks.") from e
    _tv_state["at"] = 0
    return {"paired": frame.paired()}


@app.get("/api/favorites")
def favorites():
    with db.connect() as con:
        rows = con.execute(f"SELECT {search.CARD} FROM favorites f JOIN works w ON w.id=f.work_id "
                           "ORDER BY f.added DESC").fetchall()
    return {"works": [dict(r) for r in rows]}


@app.put("/api/favorites/{work_id}")
def add_favorite(work_id: str):
    work_or_404(work_id)
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO favorites VALUES (?,?)", (work_id, time.time()))
    return {"favorite": True}


@app.delete("/api/favorites/{work_id}")
def remove_favorite(work_id: str):
    with db.connect() as con:
        con.execute("DELETE FROM favorites WHERE work_id=?", (work_id,))
    return {"favorite": False}


@app.get("/api/history")
def history():
    with db.connect() as con:
        rows = con.execute(
            f"SELECT {search.CARD}, max(h.shown_at) shown_at FROM history h JOIN works w ON w.id=h.work_id "
            "GROUP BY w.id ORDER BY shown_at DESC LIMIT 60").fetchall()
    return {"works": [dict(r) for r in rows]}


def _playlist_row(con, row):
    count = (con.execute("SELECT count(*) FROM favorites").fetchone()[0] if row["id"] == schedule.FAVORITES else
             con.execute("SELECT count(*) FROM playlist_items WHERE playlist_id=?", (row["id"],)).fetchone()[0])
    return {"id": row["id"], "name": row["name"], "count": count, "every": row["every"], "ordering": row["ordering"]}


def playlists_list():
    with db.connect() as con:
        return [_playlist_row(con, r) for r in con.execute("SELECT * FROM playlists ORDER BY id")]


def playlist_or_404(pid):
    with db.connect() as con:
        row = con.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
        if not row:
            raise HTTPException(404, "unknown playlist")
        return _playlist_row(con, row)


def _upcoming_cards(ids):
    with db.connect() as con:
        cards = {r["id"]: dict(r) for r in con.execute(
            f"SELECT {search.CARD} FROM works w WHERE w.id IN ({','.join('?' * len(ids))})", ids)}
    prefs = db.get_prefs(ids)
    out = []
    for i in ids:
        if i in cards:
            p = prefs.get(i, {})
            layout, mat, pos = display.rotation_look(cards[i], p)
            out.append({**cards[i], "look": {"layout": p.get("layout"), "mat": p.get("mat"), "pos": p.get("pos")},
                        "shows": {"layout": layout, "mat": mat, "pos": pos}, "hold_hours": p.get("hold_hours")})
    return out


def _check_plan(cfg):
    known = {p["id"] for p in playlists_list()}
    used = [cfg.otherwise] + [sc.playlist for sc in cfg.scenes]
    if any(u is not None and u not in known for u in used):
        raise HTTPException(422, "that playlist no longer exists")


@app.get("/api/schedule/settings")
def get_schedule_settings():
    return schedule.load().model_dump()


@app.put("/api/schedule/settings")
def put_schedule_settings(cfg: schedule.Config):
    old = schedule.load()
    cfg.override = old.override  # changed only by the override endpoints
    _check_plan(cfg)
    schedule.save(cfg)
    if schedule.timing(old) != schedule.timing(cfg):
        db.set_setting("rotation_set", time.time())  # the countdown starts over
    return cfg.model_dump()


class Choice(BaseModel):
    playlist: int


@app.put("/api/schedule/override")
def put_override(body: Choice):
    """Play this playlist now, until the day plan next changes what it wants."""
    playlist_or_404(body.playlist)
    cfg = schedule.load()
    now = time.time()
    cfg.override = schedule.Override(playlist=body.playlist, start=now, until=schedule.next_scene_change(cfg, now))
    schedule.save(cfg)
    return cfg.override.model_dump()


@app.delete("/api/schedule/override")
def delete_override():
    cfg = schedule.load()
    cfg.override = None
    schedule.save(cfg)
    return {"ok": True}


def _forecast(cfg, rules, pid, cards, start):
    """The works that will show, with their times, while this playlist is the one playing, and the
    moment another takes over (or None)."""
    out, at = [], start
    for w in cards:
        if at is None or schedule.active(cfg, at) != pid:
            break
        out.append({**w, "at": at})
        at = schedule.next_change(cfg, at, w["hold_hours"], rules)
    switch = at if at is not None and schedule.active(cfg, at) != pid else None
    return out, switch


@app.get("/api/schedule")
def get_schedule(limit: int = Query(40, ge=1, le=100)):
    now = time.time()
    plan = display.rotation_plan(now=now)
    cfg, rules, pid = plan["cfg"], plan["rules"], plan["playlist"]
    lists = {p["id"]: p for p in playlists_list()}
    cards = _upcoming_cards(plan["upcoming"][:limit])
    timed, switch = _forecast(cfg, rules, pid, cards, plan["next_at"])
    # Works that won't come round before another playlist takes over are listed without a time.
    upcoming = timed + [{**w, "at": None} for w in cards[len(timed):]]
    later = None
    if cfg.enabled and switch:
        later = {"at": switch, "playlist": lists.get(schedule.active(cfg, switch))}
    o = cfg.override
    with db.connect() as con:
        showing = con.execute(
            f"SELECT {search.CARD}, h.shown_at FROM history h JOIN works w ON w.id=h.work_id "
            "ORDER BY h.id DESC LIMIT 1").fetchone()
        out = [r[0] for r in con.execute(
            "SELECT l.work_id FROM left_out l JOIN works w ON w.id=l.work_id WHERE l.playlist_id=? ORDER BY w.title",
            (pid,))] if pid is not None else []
    return {"config": cfg.model_dump(), "now": dict(showing) if showing else None, "favorites": plan["favorites"],
            "due": plan["due"], "next_at": plan["next_at"], "tv": _tv_state["value"],
            "waiting": screen.pending is not None, "total": len(plan["upcoming"]),
            "playlist": lists.get(pid), "playlists": list(lists.values()),
            "why": "override" if o and pid == o.playlist and schedule.active(cfg, now) == pid and o.start <= now
            else "scene" if any(sc.playlist == pid for sc in cfg.scenes) and pid != cfg.otherwise else "default",
            "upcoming": upcoming, "later": later, "left_out": _upcoming_cards(out) if out else []}


def _target(playlist):
    """The playlist an edit applies to: the one named, else the one playing now (else the fallback)."""
    if playlist is not None:
        playlist_or_404(playlist)
        return playlist
    cfg = schedule.load()
    now = schedule.active(cfg, time.time())
    return now if now is not None else (cfg.otherwise or schedule.FAVORITES)


def _save_queue(pid, order):
    with db.connect() as con:
        con.execute("DELETE FROM queue WHERE playlist_id=?", (pid,))
        con.executemany("INSERT INTO queue VALUES (?,?,?)", [(pid, w, i) for i, w in enumerate(order)])


class Order(BaseModel):
    ids: list[str] = Field(max_length=500)


@app.put("/api/schedule/order")
def put_schedule_order(body: Order, playlist: int | None = None):
    """These works go first, in this order; the rest follow in the usual way."""
    pid = _target(playlist)
    full = display.rotation_plan(playlist=pid)["upcoming"]
    front = [w for w in dict.fromkeys(body.ids) if w in set(full)]
    _save_queue(pid, front + [w for w in full if w not in set(front)])
    return {"ok": True}


@app.post("/api/schedule/next/{work_id}")
def schedule_next(work_id: str, playlist: int | None = None):
    pid = _target(playlist)
    full = display.rotation_plan(playlist=pid)["upcoming"]
    if work_id not in full:
        raise HTTPException(404, "that work isn't in the rotation")
    _save_queue(pid, [work_id] + [w for w in full if w != work_id])
    return {"ok": True}


@app.post("/api/schedule/skip/{work_id}")
def schedule_skip(work_id: str, playlist: int | None = None):
    """Send it to the back of the line, so it comes round last."""
    pid = _target(playlist)
    full = display.rotation_plan(playlist=pid)["upcoming"]
    if work_id not in full:
        raise HTTPException(404, "that work isn't in the rotation")
    _save_queue(pid, [w for w in full if w != work_id] + [work_id])
    return {"ok": True}


@app.post("/api/schedule/now", status_code=202)
def schedule_now():
    """Change to the next work now, whatever the clock says. It still waits for art mode."""
    upcoming = display.rotation_plan()["upcoming"]
    if not upcoming:
        raise HTTPException(409, "There is nothing to change to.")
    if not frame.paired():
        raise HTTPException(409, "Pair with the TV first.")
    work = work_or_404(upcoming[0])
    screen.request(work["id"], *display.rotation_look(work))
    return screen.job


class Look(BaseModel):
    layout: Layout | None = None
    mat: str | None = None
    pos: float | None = Field(None, ge=0, le=1)
    hold_hours: float | None = Field(None, ge=1 / 12, le=24 * 30)


@app.put("/api/schedule/look/{work_id}")
def put_look(work_id: str, look: Look):
    """How rotation shows this work. A field sent as null goes back to the usual choice."""
    w = work_or_404(work_id)
    if look.layout:
        check_layout(w, look.layout)
    if look.mat is not None and look.mat not in images.MATS:
        raise HTTPException(422, "unknown mat")
    sent = {k: getattr(look, k) for k in look.model_fields_set}  # only what the caller named
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO rotation_prefs (work_id) VALUES (?)", (work_id,))
        for column, value in sent.items():  # column names come from the model, never from the caller
            con.execute(f"UPDATE rotation_prefs SET {column}=? WHERE work_id=?", (value, work_id))
    return {"ok": True}


@app.put("/api/schedule/leave-out/{work_id}")
def leave_out(work_id: str, playlist: int | None = None):
    pid = _target(playlist)
    work_or_404(work_id)
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO left_out VALUES (?,?)", (pid, work_id))
        con.execute("DELETE FROM queue WHERE playlist_id=? AND work_id=?", (pid, work_id))
    return {"ok": True}


@app.delete("/api/schedule/leave-out/{work_id}")
def put_back(work_id: str, playlist: int | None = None):
    with db.connect() as con:
        con.execute("DELETE FROM left_out WHERE playlist_id=? AND work_id=?", (_target(playlist), work_id))
    return {"ok": True}


# ---- playlists ----

@app.get("/api/playlists")
def get_playlists():
    return {"playlists": playlists_list()}


class NewPlaylist(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.post("/api/playlists", status_code=201)
def create_playlist(body: NewPlaylist):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Give the playlist a name.")
    with db.connect() as con:
        pid = con.execute("INSERT INTO playlists (name) VALUES (?)", (name,)).lastrowid
    return playlist_or_404(pid)


class PlaylistEdit(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    every: float | None = Field(None, ge=1 / 12, le=24 * 30)
    ordering: Literal["sequence", "shuffle", "stale"] | None = None


@app.put("/api/playlists/{pid}")
def edit_playlist(pid: int, body: PlaylistEdit):
    """Only the fields sent change; send null to make every or ordering follow the schedule again."""
    playlist_or_404(pid)
    sent = {k: getattr(body, k) for k in body.model_fields_set}
    if sent.get("name") is None:
        sent.pop("name", None)
    if "name" in sent:
        sent["name"] = sent["name"].strip()
        if pid == schedule.FAVORITES or not sent["name"]:
            raise HTTPException(422, "That name can't be changed.")
    with db.connect() as con:
        for column, value in sent.items():  # column names come from the model, never from the caller
            con.execute(f"UPDATE playlists SET {column}=? WHERE id=?", (value, pid))
    return playlist_or_404(pid)


@app.delete("/api/playlists/{pid}")
def delete_playlist(pid: int):
    if pid == schedule.FAVORITES:
        raise HTTPException(422, "Favorites can't be deleted.")
    playlist_or_404(pid)
    with db.connect() as con:
        for table, column in (("playlist_items", "playlist_id"), ("left_out", "playlist_id"),
                              ("queue", "playlist_id"), ("playlists", "id")):
            con.execute(f"DELETE FROM {table} WHERE {column}=?", (pid,))
    cfg = schedule.load()  # the day plan must not point at it any more
    cfg.scenes = [sc for sc in cfg.scenes if sc.playlist != pid]
    if cfg.otherwise == pid:
        cfg.otherwise = schedule.FAVORITES
    if cfg.override and cfg.override.playlist == pid:
        cfg.override = None
    schedule.save(cfg)
    return {"ok": True}


@app.get("/api/playlists/{pid}/works")
def playlist_works(pid: int):
    playlist_or_404(pid)
    if pid == schedule.FAVORITES:
        return favorites()
    with db.connect() as con:
        rows = con.execute(f"SELECT {search.CARD} FROM playlist_items i JOIN works w ON w.id=i.work_id "
                           "WHERE i.playlist_id=? ORDER BY i.added DESC", (pid,)).fetchall()
    return {"works": [dict(r) for r in rows]}


@app.put("/api/playlists/{pid}/works/{work_id}")
def add_to_playlist(pid: int, work_id: str):
    playlist_or_404(pid)
    if pid == schedule.FAVORITES:
        return add_favorite(work_id)
    work_or_404(work_id)
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO playlist_items VALUES (?,?,?)", (pid, work_id, time.time()))
    return {"member": True}


@app.delete("/api/playlists/{pid}/works/{work_id}")
def remove_from_playlist(pid: int, work_id: str):
    playlist_or_404(pid)
    if pid == schedule.FAVORITES:
        return remove_favorite(work_id)
    with db.connect() as con:
        con.execute("DELETE FROM playlist_items WHERE playlist_id=? AND work_id=?", (pid, work_id))
        con.execute("DELETE FROM queue WHERE playlist_id=? AND work_id=?", (pid, work_id))
    return {"member": False}


# ---- art people add themselves ----

def _refused(fn, *args):
    try:
        return fn(*args)
    except uploads.Refused as e:
        raise HTTPException(422, str(e)) from e


@app.post("/api/uploads/file")
async def stage_file(request: Request, name: str = Query("", max_length=300)):
    """The body is the image itself, so no form parsing is needed."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > images.MAX_BYTES:
            raise HTTPException(413, "That file is too large (over 80 MB).")
    if not data:
        raise HTTPException(422, "Choose an image first.")
    return await run_in_threadpool(_refused, uploads.stage, bytes(data), uploads.title_from(name))


class Link(BaseModel):
    url: str = Field(min_length=1, max_length=4000)


@app.post("/api/uploads/link")
def stage_link(body: Link):
    data, page, title, note = _refused(uploads.fetch_link, body.url)
    return _refused(uploads.stage, data, title, page, note)


@app.get("/img/staged/{token}")
def staged(token: str):
    try:
        return _image(uploads.staged_thumb(token), max_age=3600)
    except FileNotFoundError as e:
        raise HTTPException(404, "That upload has expired.") from e


class NewUpload(BaseModel):
    token: str = Field(max_length=16)
    title: str = Field("", max_length=300)
    artist: str = Field("", max_length=200)
    date_text: str = Field("", max_length=60)


@app.post("/api/uploads", status_code=201)
def add_upload(body: NewUpload):
    return {"id": _refused(uploads.add, body.token, body.title, body.artist, body.date_text)}


@app.delete("/api/uploads/{work_id}")
def delete_upload(work_id: str):
    _refused(uploads.delete, work_id)
    return {"ok": True}
