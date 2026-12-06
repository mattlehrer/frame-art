import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import artists, config, db, display, images, indexer, schedule, search, tv
from .sources import SOURCES

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"
frame = tv.FrameTV()
screen = display.Display(frame)
_tv_state = {"value": "unknown", "at": 0.0}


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
    return {"ok": True}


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
    return {**w, "source_label": SOURCES[w["source"]].LABEL, "favorite": is_favorite(work_id),
            "similar": search.similar(w),
            "artist_searchable": bool(artists.key(w["artist"]))}


@app.get("/api/meta")
def meta():
    return {"shelves": [{"id": k, "label": v[0]} for k, v in search.SHELVES.items()],
            "sources": [{"id": k, "label": m.LABEL} for k, m in SOURCES.items()],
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


@app.get("/api/schedule/settings")
def get_schedule_settings():
    return schedule.load().model_dump()


@app.put("/api/schedule/settings")
def put_schedule_settings(cfg: schedule.Config):
    old = schedule.load()
    schedule.save(cfg)
    if schedule.timing(old) != schedule.timing(cfg):
        db.set_setting("rotation_set", time.time())  # the countdown starts over
    return cfg.model_dump()


@app.get("/api/schedule")
def get_schedule(limit: int = Query(40, ge=1, le=100)):
    now = time.time()
    plan = display.rotation_plan(now=now)
    cfg = plan["cfg"]
    ids = plan["upcoming"][:limit]
    upcoming = _upcoming_cards(ids)
    # Each later change follows the one before it, after the hold set for that work, if any.
    at = plan["next_at"]
    for w in upcoming:
        w["at"] = at
        at = schedule.next_change(cfg, at, w["hold_hours"]) if at else None
    with db.connect() as con:
        showing = con.execute(
            f"SELECT {search.CARD}, h.shown_at FROM history h JOIN works w ON w.id=h.work_id "
            "ORDER BY h.id DESC LIMIT 1").fetchone()
        out = [r[0] for r in con.execute(
            "SELECT p.work_id FROM rotation_prefs p JOIN favorites f ON f.work_id=p.work_id "
            "JOIN works w ON w.id=p.work_id WHERE p.excluded=1 ORDER BY w.title")]
    return {"config": cfg.model_dump(), "now": dict(showing) if showing else None, "favorites": plan["favorites"],
            "due": plan["due"], "next_at": plan["next_at"], "tv": _tv_state["value"],
            "waiting": screen.pending is not None, "total": len(plan["upcoming"]),
            "upcoming": upcoming, "left_out": _upcoming_cards(out) if out else []}


def _save_queue(order):
    with db.connect() as con:
        con.execute("DELETE FROM queue")
        con.executemany("INSERT INTO queue VALUES (?,?)", [(w, i) for i, w in enumerate(order)])


class Order(BaseModel):
    ids: list[str] = Field(max_length=500)


@app.put("/api/schedule/order")
def put_schedule_order(body: Order):
    """These works go first, in this order; the rest follow in the usual way."""
    full = display.rotation_plan()["upcoming"]
    front = [w for w in dict.fromkeys(body.ids) if w in set(full)]
    _save_queue(front + [w for w in full if w not in set(front)])
    return {"ok": True}


@app.post("/api/schedule/next/{work_id}")
def schedule_next(work_id: str):
    full = display.rotation_plan()["upcoming"]
    if work_id not in full:
        raise HTTPException(404, "that work isn't in the rotation")
    _save_queue([work_id] + [w for w in full if w != work_id])
    return {"ok": True}


@app.post("/api/schedule/skip/{work_id}")
def schedule_skip(work_id: str):
    """Send it to the back of the line, so it comes round last."""
    full = display.rotation_plan()["upcoming"]
    if work_id not in full:
        raise HTTPException(404, "that work isn't in the rotation")
    _save_queue([w for w in full if w != work_id] + [work_id])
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
def leave_out(work_id: str):
    work_or_404(work_id)
    with db.connect() as con:
        con.execute("INSERT INTO rotation_prefs (work_id, excluded) VALUES (?,1) "
                    "ON CONFLICT(work_id) DO UPDATE SET excluded=1", (work_id,))
        con.execute("DELETE FROM queue WHERE work_id=?", (work_id,))
    return {"ok": True}


@app.delete("/api/schedule/leave-out/{work_id}")
def put_back(work_id: str):
    with db.connect() as con:
        con.execute("UPDATE rotation_prefs SET excluded=0 WHERE work_id=?", (work_id,))
    return {"ok": True}
