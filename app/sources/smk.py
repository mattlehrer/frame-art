"""SMK, the National Gallery of Denmark: public domain works (photos waived to CC0)."""
import time

NAME, LABEL = "smk", "SMK (National Gallery of Denmark)"
SEARCH = "https://api.smk.dk/api/v1/art/search/"
MAX_SIDE = 3840  # we ask for images no larger than this on either side
PAGE = 500
FIELDS = ("object_number,titles,artist,production_date,object_names,techniques,materials,"
          "on_display,image_iiif_id,image_thumbnail,image_width,image_height,frontend_url")
# What their object names mean for us. The first match wins, so paintings come first.
KINDS = (
    ("Painting", {"painting", "miniature", "mural painting", "diptych", "icon"}),
    ("Photograph", {"photograph", "photogravure"}),
    ("Drawing", {"drawing", "watercolour", "gouache", "pastel"}),
    ("Print", {"print", "etching", "engraving", "copper engraving", "lithograph", "woodcut",
               "xylograph", "aquatint", "intaglio print", "crayon engraving", "chiaroscuro woodcut",
               "mezzotint", "relief print", "collotype", "steel engraving", "linocut", "monotype"}),
)


def _title(titles):
    """English if there is any, else whatever there is (usually Danish)."""
    ordered = sorted((t for t in titles or [] if t.get("title")), key=lambda t: t.get("language") != "engelsk")
    return ordered[0]["title"].strip() if ordered else ""


def parse(a: dict) -> dict | None:
    names = [n.get("name", "").lower() for n in a.get("object_names") or []]
    kind = next((k for k, words in KINDS if words & set(names)), None)
    base, width, height = a.get("image_iiif_id"), a.get("image_width"), a.get("image_height")
    if not kind or not base or not width or not height or not str(base).startswith("https://"):
        return None
    scale = min(1, MAX_SIDE / width, MAX_SIDE / height)
    made = (a.get("production_date") or [{}])[0]
    year = str(made.get("end") or "")[:4]
    artists = a.get("artist") or []
    tags = [n.title() for n in names] + (a.get("techniques") or []) + (a.get("materials") or [])
    return {
        "id": f"{NAME}:{a['object_number']}",
        "source": NAME,
        "title": _title(a.get("titles")) or "Untitled",
        "artist": artists[0] if artists else "",
        "date_text": made.get("period") or "",
        "year": int(year) if year.isdigit() else None,
        "type": kind,
        "medium": ", ".join(a.get("techniques") or []),
        "tags": " ; ".join(dict.fromkeys(filter(None, tags))),
        "page_url": a.get("frontend_url"),
        "image_url": f"{base}/full/!{MAX_SIDE},{MAX_SIDE}/0/default.jpg",
        "thumb_url": a.get("image_thumbnail") or f"{base}/full/!843,843/0/default.jpg",
        "width": round(width * scale),
        "height": round(height * scale),
        "boost": 1 if a.get("on_display") else 0,
    }


def pages(session):
    offset = 0
    while True:
        r = session.get(
            SEARCH,
            params={"keys": "*", "filters": "[public_domain:true],[has_image:true]", "lang": "en",
                    "fields": FIELDS, "rows": PAGE, "offset": offset},
            timeout=90,
        )
        r.raise_for_status()
        items = r.json().get("items") or []
        if not items:
            return
        yield [w for w in map(parse, items) if w]
        offset += PAGE
        time.sleep(1)
