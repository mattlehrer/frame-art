"""Art Institute of Chicago, public domain works."""
import time

NAME, LABEL = "aic", "Art Institute of Chicago"
SEARCH = "https://api.artic.edu/api/v1/artworks/search"
IIIF = "https://www.artic.edu/iiif/2"
MAX_W = 3000  # their image server refuses larger sizes, and never enlarges
TYPES = {"Painting": "Painting", "Print": "Print",
         "Drawing and Watercolor": "Drawing", "Photograph": "Photograph"}
FIELDS = ["id", "title", "artist_title", "date_display", "date_end", "artwork_type_title",
          "image_id", "thumbnail", "classification_titles", "subject_titles", "style_title",
          "place_of_origin", "medium_display", "is_boosted"]


def parse(a: dict) -> dict | None:
    thumb = a.get("thumbnail") or {}
    width, height = thumb.get("width"), thumb.get("height")
    if not a.get("image_id") or not width or not height:
        return None
    if width > MAX_W:
        width, height = MAX_W, round(height * MAX_W / width)
    tags = (a.get("subject_titles") or []) + (a.get("classification_titles") or [])
    tags += [a.get("style_title"), a.get("place_of_origin")]
    base = f"{IIIF}/{a['image_id']}/full"
    return {
        "id": f"{NAME}:{a['id']}",
        "source": NAME,
        "title": a.get("title") or "Untitled",
        "artist": a.get("artist_title") or "",
        "date_text": a.get("date_display") or "",
        "year": a.get("date_end"),
        "type": TYPES.get(a.get("artwork_type_title")),
        "medium": a.get("medium_display") or "",
        "tags": " ; ".join(filter(None, tags)),
        "page_url": f"https://www.artic.edu/artworks/{a['id']}",
        "image_url": f"{base}/{MAX_W},/0/default.jpg",
        "thumb_url": f"{base}/843,/0/default.jpg",
        "width": width,
        "height": height,
        "boost": 2 if a.get("is_boosted") else 0,
    }


def pages(session):
    last = 0
    while True:
        # Search refuses results past 1000, so walk the collection by id instead.
        r = session.post(
            SEARCH,
            json={
                "query": {"bool": {"must": [
                    {"term": {"is_public_domain": True}},
                    {"terms": {"artwork_type_title.keyword": list(TYPES)}},
                    {"range": {"id": {"gt": last}}},
                ]}},
                "sort": [{"id": "asc"}],
                "limit": 100,
                "fields": FIELDS,
            },
            timeout=60,
        )
        r.raise_for_status()
        data = r.json()["data"]
        if not data:
            return
        last = data[-1]["id"]
        yield [w for w in map(parse, data) if w]
        time.sleep(1.1)  # anonymous limit is 60 requests a minute
