from app import indexer
from app.sources import nga, smk

NGA_OBJECT = {"objectid": "7", "title": "Harbor", "attribution": "Claude Monet", "displaydate": "1880",
              "endyear": "1880", "medium": "oil on canvas", "classification": "Painting", "locationid": "12"}
NGA_IMAGE = {"iiifurl": "https://api.nga.gov/iiif/abc", "width": "7680", "height": "4320"}


def test_nga_work_is_sized_for_download_and_tagged():
    work = nga.parse(NGA_OBJECT, NGA_IMAGE, ["Sea", "Boat", "Sea"])
    assert (work["id"], work["artist"], work["type"], work["boost"]) == ("nga:7", "Claude Monet", "Painting", 1)
    assert (work["width"], work["height"]) == (3840, 2160)
    assert work["image_url"] == "https://api.nga.gov/iiif/abc/full/!3840,3840/0/default.jpg"
    assert work["tags"] == "Sea ; Boat"
    assert indexer.prepare(work)["fit"] == "full"


def test_nga_skips_what_is_not_a_picture():
    assert nga.parse({**NGA_OBJECT, "classification": "Sculpture"}, NGA_IMAGE, []) is None
    assert nga.parse(NGA_OBJECT, {**NGA_IMAGE, "width": ""}, []) is None


SMK_WORK = {
    "object_number": "KMS1", "titles": [{"title": "Skov", "language": "dansk"},
                                        {"title": "Wood", "language": "engelsk"}],
    "artist": ["L.A. Ring"], "production_date": [{"end": "1896-12-31T00:00:00.000Z", "period": "1893-1896"}],
    "object_names": [{"name": "Painting"}], "techniques": ["Oil on canvas"], "on_display": False,
    "image_iiif_id": "https://iip.smk.dk/iiif/jp2/x.tif.jp2", "image_thumbnail": "https://iip-thumb.smk.dk/x.jpg",
    "image_width": 4442, "image_height": 2933, "frontend_url": "https://open.smk.dk/artwork/image/KMS1",
}


def test_smk_prefers_english_titles_and_caps_size():
    work = smk.parse(SMK_WORK)
    assert (work["id"], work["title"], work["year"], work["date_text"], work["type"]) == (
        "smk:KMS1", "Wood", 1896, "1893-1896", "Painting")
    assert (work["width"], work["height"]) == (3840, 2536)
    assert work["image_url"].endswith("/full/!3840,3840/0/default.jpg")


def test_smk_maps_print_kinds_and_skips_sculpture():
    assert smk.parse({**SMK_WORK, "object_names": [{"name": "Etching"}, {"name": "Print"}]})["type"] == "Print"
    assert smk.parse({**SMK_WORK, "object_names": [{"name": "Statue"}]}) is None
    assert smk.parse({**SMK_WORK, "image_iiif_id": None}) is None
