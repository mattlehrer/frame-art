import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import artists, config, db, display, images, indexer, search, tv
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


class Settings(BaseModel):
    rotation_hours: float = Field(ge=0, le=24 * 30)


@app.get("/api/settings")
def get_settings():
    return {"rotation_hours": float(db.get_setting("rotation_hours", 0))}


@app.put("/api/settings")
def put_settings(s: Settings):
    db.set_setting("rotation_hours", s.rotation_hours)
    db.set_setting("rotation_set", time.time())
    return get_settings()


@app.get("/api/schedule")
def schedule():
    plan = display.rotation_plan()
    now = time.time()
    with db.connect() as con:
        works = {r["id"]: dict(r) for r in con.execute(
            f"SELECT {search.CARD} FROM works w WHERE w.id IN ({','.join('?' * len(plan['upcoming']))})",
            plan["upcoming"])}
        showing = con.execute(
            f"SELECT {search.CARD}, h.shown_at FROM history h JOIN works w ON w.id=h.work_id "
            "ORDER BY h.id DESC LIMIT 1").fetchone()
    hours = plan["hours"]
    # Each later change is one interval after the one before; a change that is already due happens
    # as soon as the TV is in art mode.
    first = max(plan["next_at"], now)
    upcoming = [{**works[w], "at": first + i * hours * 3600} for i, w in enumerate(plan["upcoming"]) if w in works]
    return {"hours": hours, "enabled": hours > 0, "favorites": plan["favorites"],
            "now": dict(showing) if showing else None,
            "due": hours > 0 and plan["next_at"] <= now, "next_at": plan["next_at"] if hours else None,
            "tv": _tv_state["value"], "waiting": screen.pending is not None,
            "upcoming": upcoming if hours else [dict(works[w]) for w in plan["upcoming"] if w in works]}
