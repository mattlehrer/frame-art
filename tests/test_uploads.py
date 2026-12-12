import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import config, db, fit, images, uploads


def png(w, h, color=(10, 120, 200)):
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("size,level,ok", [
    ((3840, 2160), "good", True),
    ((3400, 2700), "mat", True),
    ((2000, 1125), "soft", True),     # fills, but enlarged 1.9x
    ((1300, 1500), "mat", True),
    ((900, 600), "soft", True),       # a museum would hide this; a person may still want it
    ((1000, 500), "no", False),       # 3.4x on a mat
    ((8000, 1000), "no", False),      # a sliver
])
def test_advise(size, level, ok):
    v = fit.advise(*size)
    assert v["level"] == level and (v["fit"] is not None) == ok


def test_upload_add_show_delete(client):
    r = client.post("/api/uploads/file?name=My_Garden.png", content=png(3840, 2160))
    assert r.status_code == 200, r.text
    staged = r.json()
    assert staged["level"] == "good" and staged["title"] == "My Garden" and staged["existing"] is None
    assert client.get(f"/img/staged/{staged['token']}").headers["content-type"] == "image/jpeg"

    work_id = client.post("/api/uploads", json={"token": staged["token"], "title": "Garden",
                                                "artist": "Me", "date_text": "2025"}).json()["id"]
    w = client.get(f"/api/works/{work_id}").json()
    assert (w["source_label"], w["fit"], w["year"]) == ("Uploaded", "full", 2025)
    assert client.get(f"/img/thumb/{work_id}").status_code == 200
    assert client.get(f"/img/preview/{work_id}?layout=fill").status_code == 200
    assert client.get("/api/works?source=upload").json()["total"] == 1
    assert client.get("/api/works?q=garden").json()["total"] == 1

    # Cache trimming must never lose an upload.
    monkey_limit = config.CACHE_MB
    config.CACHE_MB = 0
    try:
        images._trim()
    finally:
        config.CACHE_MB = monkey_limit
    assert images.load(images.cached(f"upload:{staged['token']}", "originals")).size == (3840, 2160)

    # Uploading the same picture again finds it.
    assert client.post("/api/uploads/file", content=png(3840, 2160)).json()["existing"] == work_id

    client.put(f"/api/favorites/{work_id}")
    assert client.delete(f"/api/uploads/{work_id}").json() == {"ok": True}
    assert client.get(f"/api/works/{work_id}").status_code == 404
    assert client.get("/api/favorites").json()["works"] == []
    assert not (config.DATA_DIR / "uploads" / staged["token"]).exists()


def test_refusals(client):
    assert client.post("/api/uploads/file", content=b"not an image").status_code == 422
    tiny = client.post("/api/uploads/file", content=png(1000, 500)).json()
    assert tiny["ok"] is False
    assert client.post("/api/uploads", json={"token": tiny["token"]}).status_code == 422
    assert client.post("/api/uploads", json={"token": "0" * 16}).status_code == 422
    db.upsert_works([{"id": "cma:1", "source": "cma", "title": "x", "type": "Painting", "width": 1, "height": 1}])
    assert client.delete("/api/uploads/cma:1").status_code == 422   # museum works can't be deleted


@pytest.mark.parametrize("url", ["http://127.0.0.1:8000/x.jpg", "http://192.168.0.1/", "http://localhost/",
                                 "http://[::1]/", "file:///etc/passwd", "http://169.254.169.254/latest"])
def test_links_cannot_reach_the_home_network(client, url):
    r = client.post("/api/uploads/link", json={"url": url})
    assert r.status_code == 422


def test_redirect_to_home_network_is_refused(monkeypatch):
    monkeypatch.setattr(uploads, "_public", lambda host: host != "10.0.0.5")

    class Redirect:
        is_redirect, status_code, headers, raw = True, 302, {"Location": "http://10.0.0.5/secret"}, None
        def __enter__(self): return self
        def __exit__(self, *a): pass

    monkeypatch.setattr(uploads._session, "get", lambda *a, **k: Redirect())
    with pytest.raises(uploads.Refused, match="own devices"):
        uploads._get("https://example.com/a.jpg", 1000)


def test_page_image_and_larger_versions():
    html = '<html><head><title>T</title><meta property="og:image" content="/img/a.jpg"></head></html>'
    assert uploads.page_image("https://example.com/work/1", html) == ("https://example.com/img/a.jpg", "T")
    assert uploads.larger("https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Sea.jpg/800px-Sea.jpg") == [
        "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Sea.jpg/3840px-Sea.jpg",
        "https://upload.wikimedia.org/wikipedia/commons/a/ab/Sea.jpg"]
    assert uploads.larger("https://www.artic.edu/iiif/2/abc/full/843,/0/default.jpg")[0] == \
        "https://www.artic.edu/iiif/2/abc/full/max/0/default.jpg"
    assert uploads.larger("https://www.artic.edu/iiif/2/abc/full/max/0/default.jpg") == []
    assert uploads.title_from("https://x/800px-The_Great_Wave.jpg") == "The Great Wave"


def test_connection_to_home_network_is_refused_even_if_dns_said_public(monkeypatch):
    """A name that passes the check and then points at a local address must still be refused."""
    import http.server
    import threading
    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(uploads, "_public", lambda host: True)
    try:
        with pytest.raises(uploads.Refused, match="own devices"):
            uploads._get(f"http://127.0.0.1:{server.server_port}/", 1000)
    finally:
        server.shutdown()


@pytest.mark.parametrize("address,ok", [
    ("64:ff9b::c0a8:101", False),       # NAT64 for 192.168.1.1
    ("64:ff9b::808:808", True),         # NAT64 for 8.8.8.8, how IPv6-only networks reach IPv4 sites
    ("64:ff9b:1::a00:5", False),        # local-use NAT64
    ("::ffff:10.0.0.5", False),         # IPv4-mapped
    ("::a00:5", False),                 # IPv4-compatible
    ("2002:a00:5::1", False),           # 6to4 for 10.0.0.5
    ("2002:808:808::1", True),          # 6to4 for 8.8.8.8
    ("2606:4700::1111", True),
    ("fe80::1%en0", False),
])
def test_ipv6_addresses_carrying_local_ipv4_are_refused(address, ok):
    assert uploads._global(address) is ok


def test_nat64_link_to_home_network_is_refused(client):
    r = client.post("/api/uploads/link", json={"url": "http://[64:ff9b::c0a8:101]/"})
    assert r.status_code == 422


class _Response:
    """A response whose body fails partway through, or arrives whole."""
    is_redirect, status_code = False, 200

    def __init__(self, body=None, kind="image/png"):
        self.body, self.headers = body, {"Content-Type": kind}

    def __enter__(self): return self
    def __exit__(self, *a): pass

    def iter_content(self, size):
        if self.body is None:
            yield b"\x89PNG"
            raise uploads.requests.exceptions.ChunkedEncodingError("connection reset")
        yield self.body


def test_download_failing_midway_is_refused_with_a_message(monkeypatch):
    monkeypatch.setattr(uploads, "_public", lambda host: True)
    monkeypatch.setattr(uploads._session, "get", lambda *a, **k: _Response())
    with pytest.raises(uploads.Refused, match="didn't answer"):
        uploads._get("https://example.com/a.png", 10_000_000)


def test_larger_version_failing_midway_falls_back_to_the_link(monkeypatch):
    link = "https://www.artic.edu/iiif/2/abc/full/843,/0/default.jpg"
    original = png(843, 474)
    monkeypatch.setattr(uploads, "_public", lambda host: True)
    monkeypatch.setattr(uploads._session, "get",
                        lambda url, **k: _Response(original if url == link else None))
    final, data, upgraded = uploads._image_at(link)
    assert (final, data, upgraded) == (link, original, False)


def test_sixteen_bit_grayscale_keeps_its_tones():
    out = io.BytesIO()
    Image.new("I;16", (8, 8), 30000).save(out, "PNG")   # mid-gray
    assert images.load(out.getvalue()).getpixel((0, 0)) == (116, 116, 116)


def test_staged_work_that_cannot_fill_says_so(client):
    staged = client.post("/api/uploads/file?name=tall.png", content=png(1300, 1500)).json()
    assert staged["ok"] is True and staged["can_fill"] is False
    wide = client.post("/api/uploads/file?name=wide.png", content=png(3840, 2160)).json()
    assert wide["can_fill"] is True


def test_thirty_two_bit_image_holding_eight_bit_values_is_not_black():
    out = io.BytesIO()
    Image.new("I", (8, 8), 200).save(out, "TIFF")
    assert images.load(out.getvalue()).getpixel((0, 0)) == (200, 200, 200)


def test_staged_file_removed_by_another_request_does_not_fail(monkeypatch, tmp_path):
    """Another request may delete a staged file between listing the folder and reading it."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    folder = uploads._dir("staged")
    (folder / "gone.json").write_text("{}")
    import pathlib
    original = pathlib.Path.stat

    def stat(self, *a, **k):
        if self.name == "gone.json":
            self.unlink(missing_ok=True)
        return original(self, *a, **k)
    monkeypatch.setattr(pathlib.Path, "stat", stat)
    uploads._clean()


def test_https_to_home_network_is_refused_before_the_tls_handshake(monkeypatch):
    """Not even a ClientHello may reach a local device."""
    import socket
    import threading
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    received = []

    def accept():
        conn, _ = listener.accept()
        conn.settimeout(2)
        try:
            received.append(conn.recv(1))
        except OSError:
            received.append(b"")
        conn.close()
    t = threading.Thread(target=accept, daemon=True)
    t.start()
    monkeypatch.setattr(uploads, "_public", lambda host: True)
    try:
        with pytest.raises(uploads.Refused, match="own devices"):
            uploads._get(f"https://127.0.0.1:{listener.getsockname()[1]}/", 1000)
        t.join(3)
    finally:
        listener.close()
    assert received == [b""]
