"""Rijksmuseum, public domain works.

Metadata comes in bulk from the museum's OAI-PMH service. Pixel sizes do not, so each
work also needs its IIIF info.json, which the indexer fetches gently and only once.
"""
import re
import xml.etree.ElementTree as ET

from .common import Unavailable, get, retry

NAME, LABEL = "rijks", "Rijksmuseum"
INCREMENTAL = True
OAI = "https://data.rijksmuseum.nl/oai"
SETS = {"paintings": "261208", "top": "260214", "drawings": "26133"}
MAX_SIDE = 3840  # we ask for images no larger than this on either side
FREE = ("creativecommons.org/publicdomain/mark/", "creativecommons.org/publicdomain/zero/")
TYPES = (("painting", "Painting"), ("print", "Print"), ("drawing", "Drawing"), ("photograph", "Photograph"))

NS = {
    "o": "http://www.openarchives.org/OAI/2.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "dcterms": "http://purl.org/dc/terms/",
    "edm": "http://www.europeana.eu/schemas/edm/",
    "ore": "http://www.openarchives.org/ore/terms/",
    "skos": "http://www.w3.org/2004/02/skos/core#",
}
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_records: dict[str, dict] = {}  # filled by ids(), read by fetch()


def _preferred(elements):
    """English text if there is any, else whatever there is (usually Dutch)."""
    texts = sorted((e for e in elements if e.text), key=lambda e: e.get(LANG) != "en")
    return texts[0].text.strip() if texts else ""


def parse_record(record) -> dict | None:
    """Everything but the pixel size, or None if we cannot use the record."""
    cho = record.find(".//edm:ProvidedCHO", NS)
    shown = record.find(".//ore:Aggregation/edm:isShownBy", NS)
    rights = record.find(".//ore:Aggregation/edm:rights", NS)
    if cho is None or shown is None or rights is None:
        return None
    image = shown.get(f"{RDF}resource", "")
    if "/full/" not in image or not any(f in rights.get(f"{RDF}resource", "") for f in FREE):
        return None
    # People, places and subjects are referenced by address and described alongside.
    names = {e.get(f"{RDF}about"): _preferred(e.findall("skos:prefLabel", NS))
             for e in record.iter() if e.get(f"{RDF}about")}

    def labels(tag):
        found = [names.get(e.get(f"{RDF}resource")) or _preferred([e]) for e in cho.findall(tag, NS)]
        return [f for f in found if f]

    types = " ".join(labels("dc:type")).lower()
    kind = next((name for word, name in TYPES if re.search(rf"\b{word}s?\b", types)), None)
    if not kind:
        return None
    shown_at = record.find(".//ore:Aggregation/edm:isShownAt", NS)
    date = _preferred(cho.findall("dcterms:created", NS))
    years = re.findall(r"\d{4}", date)
    number = record.findtext(".//o:header/o:identifier", "", NS).rstrip("/").rpartition("/")[2]
    base = image.split("/full/")[0]
    creators = labels("dc:creator")
    return {
        "id": f"{NAME}:{number}",
        "source": NAME,
        "title": _preferred(cho.findall("dc:title", NS)) or "Untitled",
        "artist": creators[0] if creators else "",
        "date_text": date,
        "year": int(years[-1]) if years else None,
        "type": kind,
        "medium": ", ".join(labels("dcterms:medium")),
        "tags": " ; ".join(dict.fromkeys(labels("dc:subject") + labels("dc:type"))),
        "page_url": shown_at.get(f"{RDF}resource") if shown_at is not None else None,
        "iiif": base,
        "image_url": f"{base}/full/!{MAX_SIDE},{MAX_SIDE}/0/default.jpg",
        "thumb_url": f"{base}/full/!843,843/0/default.jpg",
    }


def _page(session, params):
    r = get(session, OAI, params=params)
    if r is None:
        raise Unavailable("the harvesting service is missing")
    try:
        root = ET.fromstring(r.content)
    except ET.ParseError as e:
        raise Unavailable("the response was not XML") from e
    error = root.find("o:error", NS)
    if error is not None:
        raise Unavailable(f"harvest error: {error.get('code')}")
    return root


def ids(session, scope):
    """scope: set names from SETS, or raw set numbers. Highlights should come first."""
    found = {}
    for part in scope:
        params = {"verb": "ListRecords", "metadataPrefix": "edm", "set": SETS.get(part, part)}
        highlight = part == "top"
        while True:
            root = retry(lambda: _page(session, params))
            for record in root.iterfind(".//o:record", NS):
                work = parse_record(record)
                if work:
                    boost = 2 if highlight or found.get(work["id"], {}).get("boost") else 0
                    found[work["id"]] = {**work, "boost": boost}
            token = root.findtext(".//o:resumptionToken", "", NS)
            if not token:
                break
            params = {"verb": "ListRecords", "resumptionToken": token}
    _records.clear()
    _records.update({key.partition(":")[2]: work for key, work in found.items()})
    return list(_records)


def fetch(session, number):
    work = _records.get(number)
    if not work:
        return None
    r = get(session, f"{work['iiif']}/info.json")
    if r is None:
        return None
    try:
        info = r.json()
        width, height = int(info["width"]), int(info["height"])
        scale = min(1, MAX_SIDE / width, MAX_SIDE / height)
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as e:
        raise Unavailable("unreadable image information") from e
    return {**{k: v for k, v in work.items() if k != "iiif"},
            "width": round(width * scale), "height": round(height * scale)}
