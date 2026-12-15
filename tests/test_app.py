import io

import pytest
from PIL import Image

from app import config, db, display, fit, images, indexer, search


def raw(id="cma:1", w=3400, h=1900, **extra):
    return {"id": id, "source": "cma", "title": "Harbor at Dusk", "artist": "Claude Monet",
            "date_text": "1890", "year": 1890, "type": "Painting", "medium": "oil", "tags": "sea",
            "page_url": "https://x", "image_url": f"https://x/{id}.jpg", "thumb_url": f"https://x/{id}t.jpg",
            "width": w, "height": h, "boost": 0, **extra}


def add(**kw):
    db.upsert_works([indexer.prepare(raw(**kw))])


@pytest.mark.parametrize("size,expected", [
    ((3400, 1900), ("full", True)),
    ((3400, 2700), ("mat", True)),    # 5:4, croppable by choice
    ((2400, 3400), ("mat", False)),   # portrait
    ((1300, 1500), ("mat", False)),   # enough for a mat (1.2x)
])
def test_fit(size, expected):
    result = fit.assess(*size)
    assert (result.kind, result.can_fill) == expected


@pytest.mark.parametrize("size", [(900, 700), (8000, 1000), (1000, 5000), (0, 5)])
def test_fit_rejects(size):
    assert fit.assess(*size) is None


@pytest.mark.parametrize("layout", ["mat", "fill"])
def test_render_is_exactly_4k_and_unstretched(layout):
    out = images.render(Image.new("RGB", (1500, 2000), (200, 0, 0)), layout)
    assert out.size == (3840, 2160)
    if layout == "mat":
        red = out.point(lambda v: 255 if v > 190 else 0).split()
        left, top, right, bottom = Image.merge("RGB", red).convert("RGB").getbbox() or (0, 0, 0, 0)
        assert out.getpixel((1920, 1080)) == (200, 0, 0)
        assert out.getpixel((5, 5)) == images.MATS["ivory"]
        assert out.getpixel((1920 - 674, 1080)) == (200, 0, 0)   # 1350 wide = 3:4 of 1800 tall
        assert out.getpixel((1920 - 690, 1080)) != (200, 0, 0)


def test_search_and_filters():
    add()
    add(id="cma:2", w=2000, h=3000, title="Portrait of a Lady", artist="Someone", tags="people")
    assert search.search(q="harb")["total"] == 1
    assert search.search(shelf="seascapes")["total"] == 1
    assert search.search(full_only=True)["total"] == 1
    assert search.search()["total"] == 2
    assert search.search(q='") OR *')["total"] == 0   # hostile input is just words
    assert search.search(q="!!!")["total"] == 0
    add(title="Renamed")                              # update keeps the text index in step
    assert search.search(q="harbor")["total"] == 0
    for shelf in search.SHELVES:
        search.search(shelf=shelf, q="monet")
    assert search.similar(db.get_work("cma:1")) is not None


class FakeTV:
    def __init__(self):
        self.photos = {"MY_PERSONAL": "2020:01:01 00:00:00"}
        self.mode, self.shown, self.n = "art", "MY_PERSONAL", 0

    def paired(self): return True
    def state(self): return self.mode
    def upload(self, jpg, image_date):
        self.n += 1
        cid = f"MY_{self.n}"
        self.photos[cid] = image_date
        assert Image.open(io.BytesIO(jpg)).size == (3840, 2160)
        return cid
    def show(self, cid): self.shown = cid
    def current(self): return self.shown
    def my_photos(self): return dict(self.photos)
    def delete(self, ids):
        for i in ids:
            del self.photos[i]


@pytest.fixture
def screen(monkeypatch):
    monkeypatch.setattr(images, "cached", lambda url, bucket, **kw: images.jpeg(Image.new("RGB", (340, 190))))
    monkeypatch.setattr(config, "KEEP_UPLOADS", 2)
    return display.Display(FakeTV())


def show(screen, id):
    screen.request(id, "mat", "ivory", 0.5)
    screen.step()


def test_never_interrupts_viewing(screen):
    add()
    screen.tv.mode = "tv"
    show(screen, "cma:1")
    assert screen.job["state"] == "waiting" and screen.tv.n == 0 and screen.tv.shown == "MY_PERSONAL"
    screen.tv.mode = "art"
    screen.step()
    assert screen.job["state"] == "done" and screen.tv.shown == "MY_1"


def test_reuses_uploads_and_only_deletes_its_own(screen):
    for i in range(1, 6):
        add(id=f"cma:{i}")
    show(screen, "cma:1")
    show(screen, "cma:1")
    assert screen.tv.n == 1
    for i in range(2, 6):
        show(screen, f"cma:{i}")
    assert set(screen.tv.photos) == {"MY_PERSONAL", "MY_4", "MY_5"}


def test_reused_content_id_is_not_deleted(screen):
    for i in range(1, 4):
        add(id=f"cma:{i}")
    show(screen, "cma:1")
    screen.tv.photos["MY_1"] = "2030:01:01 00:00:00"   # someone's photo now has this id
    show(screen, "cma:2")
    show(screen, "cma:3")
    assert "MY_1" in screen.tv.photos


def test_http_api():
    from fastapi.testclient import TestClient

    from app.main import app

    add(id="cma:2", w=2000, h=3000)
    with TestClient(app) as client:
        for path in ("/", "/static/app.js", "/static/style.css"):
            page = client.get(path)
            assert page.status_code == 200 and page.headers["cache-control"] == "no-cache"
        assert client.get("/api/works").json()["total"] == 1
        assert client.get("/api/works/cma:2").json()["source_label"]
        assert client.get("/api/works/nope").status_code == 404
        assert client.post("/api/show", json={"id": "cma:2", "layout": "fill"}).status_code == 422
        assert client.post("/api/show", json={"id": "cma:2"}).status_code == 409   # not paired
        client.put("/api/favorites/cma:2")
        assert len(client.get("/api/favorites").json()["works"]) == 1
        rules = {"enabled": True, "every": 6, "tz": "UTC"}
        assert client.put("/api/schedule/settings", json=rules).json()["every"] == 6
        assert client.put("/api/schedule/settings", json={**rules, "tz": "Nowhere/Land"}).status_code == 422
        plan = client.get("/api/schedule").json()
        assert plan["config"]["enabled"] and [w["id"] for w in plan["upcoming"]] == ["cma:2"] and plan["next_at"]


def met_record(**extra):
    return {"objectID": 1, "isPublicDomain": True, "primaryImage": "https://x/a.jpg",
            "classification": "Paintings", "title": "Cypresses", "tags": [{"term": "Trees"}], **extra}


def test_met_types_and_parsing():
    from app.sources import met

    assert met.kind(met_record()) == "Painting"
    assert met.kind(met_record(classification="", objectName="Drawing")) == "Drawing"
    assert met.kind(met_record(classification="Ceramics")) is None
    assert indexer.prepare(met.parse(met_record(), (4000, 3184)))["fit"] == "mat"


def test_met_search_splits_large_queries():
    from app.sources import met

    objects = range(25_000)   # object i is dated year i % 2000

    class Session:
        def get(self, url, params, **kw):
            hits = [i for i in objects if params["dateBegin"] <= i % 2000 <= params["dateEnd"]]
            assert params["offset"] + params["limit"] <= met.SEARCH_CAP
            page = hits[params["offset"]:params["offset"] + params["limit"]]

            class R:
                status_code = 200
                def json(self): return {"total": len(hits), "objectIDs": page}
            return R()

    assert sorted(met.ids(Session(), ["Paintings"])) == list(objects)


def test_crawl_resumes_backs_off_and_drops_missing(monkeypatch):
    from app.sources import met

    fetched, waits, failed = [], [], []
    wanted = [1, 2, 3]
    monkeypatch.setattr(met, "ids", lambda session, scope: wanted)

    def fetch(session, i):
        if i == 2 and not failed:
            failed.append(i)
            raise met.Unavailable("HTTP 403")
        fetched.append(i)
        return None if i == 3 else met.parse(met_record(objectID=i), (4000, 3000))

    monkeypatch.setattr(met, "fetch", fetch)
    indexer.crawl("met", pause=waits.append)
    assert fetched == [1, 2, 3] and 60 in waits
    assert search.search(source="met")["total"] == 2

    indexer.crawl("met", pause=waits.append)      # nothing to redo
    assert fetched == [1, 2, 3]
    wanted.remove(1)
    indexer.crawl("met", pause=waits.append)      # withdrawn by the museum
    assert search.search(source="met")["total"] == 1


def test_met_listing_survives_a_timeout(monkeypatch):
    import requests

    from app.sources import common, met

    waits, calls = [], []
    monkeypatch.setattr(common.time, "sleep", waits.append)

    class Session:
        def get(self, url, **kw):
            calls.append(url)
            if len(calls) == 1:
                raise requests.ReadTimeout("slow")

            class R:
                status_code = 200
                def json(self): return {"total": 2, "objectIDs": [7, 8]}
            return R()

    assert met.ids(Session(), ["highlights"]) == [7, 8]
    assert waits == [30]


def test_artist_view_spans_museum_spellings():
    names = ["Rembrandt van Rijn", "Rembrandt (Rembrandt van Rijn)", "Rembrandt",
             "Workshop of Rembrandt van Rijn", "Rembrandt Peale", "Unknown artist"]
    for i, name in enumerate(names):
        add(id=f"cma:{i}", artist=name, year=1650 - i)
    found = search.search(artist="Rembrandt van Rijn")
    assert [w["id"] for w in found["works"]] == ["cma:2", "cma:1", "cma:0"]   # oldest first
    assert search.search(artist="Unknown artist")["total"] == 0


def test_artist_keys():
    from app import artists

    assert artists.key("Albrecht Dürer") == artists.key("Albrecht Durer (German, 1471–1528)")
    assert artists.key("Goya (Francisco de Goya y Lucientes)") == artists.key("Francisco de Goya")
    assert artists.key("Anonymous") == artists.key("") == artists.key(None) == ""


def test_artist_view_lists_paintings_first():
    add(id="cma:1", year=1630, type="Print")
    add(id="cma:2", year=1660)
    assert [w["id"] for w in search.search(artist="Claude Monet")["works"]] == ["cma:2", "cma:1"]


def test_rotation_walks_the_favorites_in_order_and_wraps():
    from app.display import rotation_plan

    for i, n in enumerate("abc"):
        add(id=f"cma:{n}")
        with db.connect() as con:
            con.execute("INSERT INTO favorites VALUES (?,?)", (f"cma:{n}", i))
    db.set_setting("rotation_hours", 1)
    assert rotation_plan()["upcoming"] == ["cma:a", "cma:b", "cma:c"]
    with db.connect() as con:
        con.execute("INSERT INTO history (work_id,shown_at) VALUES ('cma:b', 100)")
    assert rotation_plan()["upcoming"] == ["cma:c", "cma:a", "cma:b"][:3]
    with db.connect() as con:  # something that is not a favorite is shown: carry on after b
        con.execute("INSERT INTO history (work_id,shown_at) VALUES ('cma:zz', 200)")
    assert rotation_plan()["upcoming"][0] == "cma:c"
    with db.connect() as con:
        con.execute("INSERT INTO history (work_id,shown_at) VALUES ('cma:c', 300)")
    assert rotation_plan()["upcoming"] == ["cma:a", "cma:b", "cma:c"]


def test_silent_tv_is_unreachable_and_logged_once(caplog):
    from app import tv

    frame = tv.FrameTV("127.0.0.1")  # nothing listens on port 8001 here
    with caplog.at_level("INFO", logger="tv"):
        assert frame.state() == "unreachable"
        assert frame.state() == "unreachable"
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "127.0.0.1" in warnings[0].getMessage()


def favorite(*names):
    for i, n in enumerate(names):
        add(id=f"cma:{n}")
        with db.connect() as con:
            con.execute("INSERT INTO favorites VALUES (?,?)", (f"cma:{n}", i))


def configure(**rules):
    from app import schedule

    schedule.save(schedule.Config(**{"enabled": True, "tz": "UTC", **rules}))


def at(text):  # a UTC moment, as a timestamp
    from datetime import datetime, timezone

    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def scene(playlist=None, **kw):
    from app import schedule

    return schedule.Scene(playlist=playlist, **kw)


def test_hold_scenes_stop_changes_outside_the_hours():
    from app import schedule

    # Monday 2030-01-07; changes only 08:00-22:00 on weekdays (everything else holds)
    cfg = schedule.Config(enabled=True, every=6, tz="UTC", otherwise=None,
                          scenes=[scene(1, start="08:00", end="22:00", days=[0, 1, 2, 3, 4])])
    assert schedule.active(cfg, at("2030-01-07T09:00")) == 1
    assert schedule.active(cfg, at("2030-01-07T23:00")) is None
    assert schedule.next_change(cfg, at("2030-01-07T09:00")) == at("2030-01-07T15:00")
    assert schedule.next_change(cfg, at("2030-01-07T18:00")) == at("2030-01-08T08:00")  # not at midnight
    assert schedule.next_change(cfg, at("2030-01-11T18:00")) == at("2030-01-14T08:00")  # Friday to Monday
    night = schedule.Config(enabled=True, every=2, tz="UTC", otherwise=None,
                            scenes=[scene(1, start="22:00", end="06:00")])
    assert schedule.next_change(night, at("2030-01-07T23:00")) == at("2030-01-08T01:00")
    assert schedule.next_change(night, at("2030-01-08T05:00")) == at("2030-01-08T22:00")


def test_a_scene_starting_changes_the_picture_at_once():
    from app import schedule

    cfg = schedule.Config(enabled=True, every=6, tz="UTC", scenes=[scene(2, start="18:00", end="23:00")])
    # 12:00 on the fallback (playlist 1): the 6-hour change would be 18:00 anyway, so use a longer one
    slow = cfg.model_copy(update={"every": 24})
    assert schedule.next_change(slow, at("2030-01-07T12:00")) == at("2030-01-07T18:00")  # the scene, not +24h
    # inside the scene the playlist's own interval applies; leaving it is not a change
    rules = {2: {"every": 1, "ordering": None}}
    assert schedule.next_change(slow, at("2030-01-07T18:00"), rules=rules) == at("2030-01-07T19:00")
    # the scene ending hands back to the fallback playlist, which is a change too
    assert schedule.next_change(slow, at("2030-01-07T22:30"), rules=rules) == at("2030-01-07T23:00")


def test_set_times_follow_the_zone_and_the_scene():
    from app import schedule

    cfg = schedule.Config(enabled=True, mode="times", times=["19:00", "07:00"], tz="America/New_York")
    assert schedule.next_change(cfg, at("2030-01-07T10:00")) == at("2030-01-07T12:00")  # 07:00 there
    assert schedule.next_change(cfg, at("2030-01-07T12:00")) == at("2030-01-08T00:00")  # 19:00 there
    shut = schedule.Config(enabled=True, mode="times", times=["03:00"], tz="UTC", otherwise=None,
                           scenes=[scene(1, start="08:00", end="22:00")])
    # 03:00 is always on hold, so it never fires; the scene opening is the next change
    assert schedule.next_change(shut, at("2030-01-07T10:00")) == at("2030-01-08T08:00")
    assert schedule.next_change(shut, at("2030-01-08T08:00")) == at("2030-01-09T08:00")


def test_choosing_a_playlist_lasts_until_the_day_plan_moves_on():
    from app import schedule

    cfg = schedule.Config(enabled=True, every=6, tz="UTC", scenes=[scene(2, start="18:00", end="23:00")])
    now = at("2030-01-07T12:00")
    until = schedule.next_scene_change(cfg, now)
    assert until == at("2030-01-07T18:00")
    cfg.override = schedule.Override(playlist=3, start=now, until=until)
    assert schedule.active(cfg, at("2030-01-07T13:00")) == 3
    assert schedule.active(cfg, at("2030-01-07T18:00")) == 2
    assert schedule.next_change(cfg, at("2030-01-07T11:00")) == now  # picking it changes the picture now


def test_a_work_can_hold_the_screen_longer_than_the_usual():
    from app.display import rotation_plan

    favorite("a", "b")
    configure(every=1)
    with db.connect() as con:
        con.execute("INSERT INTO history (work_id,shown_at) VALUES ('cma:a', 1000)")
        con.execute("INSERT INTO rotation_prefs (work_id, hold_hours) VALUES ('cma:a', 24)")
    db.set_setting("rotation_set", 0)
    assert rotation_plan(now=1000 + 23 * 3600)["due"] is False
    assert rotation_plan(now=1000 + 24 * 3600)["due"] is True


def test_shuffle_shows_everything_before_repeating():
    from app.display import rotation_plan

    favorite("a", "b", "c", "d")
    configure(order="shuffle")
    seen = []
    for t in range(1, 9):
        plan = rotation_plan(roll=True, now=float(t))
        assert len(plan["upcoming"]) == 4
        seen.append(plan["upcoming"][0])
        with db.connect() as con:
            con.execute("INSERT INTO history (work_id,shown_at) VALUES (?,?)", (seen[-1], float(t)))
    assert sorted(seen[:4]) == sorted(seen[4:]) == ["cma:a", "cma:b", "cma:c", "cma:d"]


def test_least_recently_shown_goes_first():
    from app.display import rotation_plan

    favorite("a", "b", "c")
    configure(order="stale")
    with db.connect() as con:
        con.execute("INSERT INTO history (work_id,shown_at) VALUES ('cma:a', 50), ('cma:c', 10)")
    assert rotation_plan()["upcoming"] == ["cma:b", "cma:c", "cma:a"]


def test_queue_edits_leave_out_and_looks():
    from fastapi.testclient import TestClient

    from app.display import rotation_look
    from app.main import app

    favorite("a", "b", "c")
    with TestClient(app) as client:
        client.put("/api/schedule/settings", json={"enabled": True, "tz": "UTC"})

        def upcoming():
            return [w["id"] for w in client.get("/api/schedule").json()["upcoming"]]
        assert upcoming() == ["cma:a", "cma:b", "cma:c"]
        client.post("/api/schedule/next/cma:c")
        assert upcoming() == ["cma:c", "cma:a", "cma:b"]
        client.post("/api/schedule/skip/cma:c")
        assert upcoming() == ["cma:a", "cma:b", "cma:c"]
        client.put("/api/schedule/order", json={"ids": ["cma:b", "cma:zz", "cma:a"]})
        assert upcoming() == ["cma:b", "cma:a", "cma:c"]
        client.put("/api/schedule/leave-out/cma:a")
        assert upcoming() == ["cma:b", "cma:c"]
        assert [w["id"] for w in client.get("/api/schedule").json()["left_out"]] == ["cma:a"]
        client.delete("/api/schedule/leave-out/cma:a")
        assert "cma:a" in upcoming()
        assert client.post("/api/schedule/next/cma:nope").status_code == 404

        assert client.put("/api/schedule/look/cma:b", json={"layout": "mat", "mat": "plum"}).status_code == 422
        assert client.put("/api/schedule/look/cma:b", json={"layout": "mat", "mat": "black", "hold_hours": 3}).status_code == 200
        client.put("/api/schedule/look/cma:b", json={"pos": 0.2})  # only what is sent changes
        row = next(w for w in client.get("/api/schedule").json()["upcoming"] if w["id"] == "cma:b")
        assert row["look"] == {"layout": "mat", "mat": "black", "pos": 0.2} and row["hold_hours"] == 3
        assert rotation_look(db.get_work("cma:b")) == ("mat", "black", 0.2)
        assert rotation_look(db.get_work("cma:c")) == ("fill", "ivory", 0.5)  # nothing chosen: the usual


def test_playlists_have_their_own_queue_and_left_out_works():
    from fastapi.testclient import TestClient

    from app.main import app

    favorite("a", "b")
    add(id="cma:x")
    add(id="cma:y")
    with TestClient(app) as client:
        client.put("/api/schedule/settings", json={"enabled": True, "tz": "UTC"})
        pid = client.post("/api/playlists", json={"name": "Evening"}).json()["id"]
        assert pid != 1 and client.post("/api/playlists", json={"name": "  "}).status_code == 422
        for w in ("cma:x", "cma:y", "cma:a"):
            client.put(f"/api/playlists/{pid}/works/{w}")
        assert client.get("/api/works/cma:a").json()["playlists"] == [pid]
        assert {w["id"] for w in client.get(f"/api/playlists/{pid}/works").json()["works"]} == {"cma:x", "cma:y", "cma:a"}
        lists = {p["id"]: p for p in client.get("/api/playlists").json()["playlists"]}
        assert lists[1]["count"] == 2 and lists[pid]["count"] == 3

        def upcoming(p):
            from app import display
            return display.rotation_plan(playlist=p)["upcoming"]
        client.post(f"/api/schedule/next/cma:y?playlist={pid}")
        client.put(f"/api/schedule/leave-out/cma:a?playlist={pid}")
        assert upcoming(pid) == ["cma:y", "cma:x"] and upcoming(1) == ["cma:a", "cma:b"]  # Favorites unaffected
        assert [w["id"] for w in client.get("/api/schedule").json()["upcoming"]] == ["cma:a", "cma:b"]

        # Favorites membership goes through the same endpoints
        client.delete("/api/playlists/1/works/cma:b")
        assert upcoming(1) == ["cma:a"]
        assert client.put("/api/playlists/1", json={"name": "Mine"}).status_code == 422
        assert client.delete("/api/playlists/1").status_code == 422


def test_playlists_follow_the_day_plan_and_can_override_the_rules():
    from fastapi.testclient import TestClient

    from app import display
    from app.main import app

    favorite("a", "b")
    add(id="cma:x")
    with TestClient(app) as client:
        pid = client.post("/api/playlists", json={"name": "Night"}).json()["id"]
        client.put(f"/api/playlists/{pid}/works/cma:x")
        plan = {"enabled": True, "tz": "UTC", "every": 6, "otherwise": 1,
                "scenes": [{"playlist": pid, "start": "00:00", "end": "23:59"}]}
        assert client.put("/api/schedule/settings", json=plan).status_code == 200
        sched = client.get("/api/schedule").json()
        assert sched["playlist"]["id"] == pid and [w["id"] for w in sched["upcoming"]] == ["cma:x"]
        assert client.put("/api/schedule/settings", json={**plan, "scenes": [{"playlist": 99}]}).status_code == 422
        # its own interval and order
        client.put(f"/api/playlists/{pid}", json={"every": 1, "ordering": "stale"})
        assert display.rotation_plan()["playlist"] == pid
        # deleting it takes it out of the day plan
        client.delete(f"/api/playlists/{pid}")
        cfg = client.get("/api/schedule/settings").json()
        assert cfg["scenes"] == [] and cfg["otherwise"] == 1
        # a hand-picked playlist, then back to the plan
        pid = client.post("/api/playlists", json={"name": "Again"}).json()["id"]
        assert client.put("/api/schedule/override", json={"playlist": pid}).status_code == 200
        assert client.get("/api/schedule").json()["playlist"]["id"] == pid
        client.delete("/api/schedule/override")
        assert client.get("/api/schedule").json()["playlist"]["id"] == 1


def test_the_old_window_becomes_a_hold_scene():
    from app import schedule

    db.set_setting("schedule", '{"enabled": true, "window": true, "start": "09:00", "end": "17:00", "days": [0,1]}')
    cfg = schedule.load()
    assert cfg.otherwise is None and len(cfg.scenes) == 1 and cfg.scenes[0].days == [0, 1]
