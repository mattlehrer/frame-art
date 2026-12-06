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
    monkeypatch.setattr(images, "cached", lambda url, bucket: images.jpeg(Image.new("RGB", (340, 190))))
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
        assert client.put("/api/settings", json={"rotation_hours": 6}).json()["rotation_hours"] == 6
        plan = client.get("/api/schedule").json()
        assert plan["enabled"] and [w["id"] for w in plan["upcoming"]] == ["cma:2"] and plan["next_at"]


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
