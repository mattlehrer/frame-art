import re

from . import artists, db

# Preset searches, written as FTS5 expressions.
SHELVES = {
    "seascapes": ("Seascapes", 'sea OR seascape* OR ocean OR harbor OR coast* OR beach OR waves'),
    "landscapes": ("Landscapes", 'landscape* OR mountain* OR valley OR forest OR river'),
    "japan": ("Japanese prints", '(japan OR japanese) AND (woodblock OR woodcut)'),
    "flowers": ("Flowers", 'flower* OR bouquet OR blossom* OR "still life"'),
    "winter": ("Winter", 'winter OR snow*'),
    "impressionism": ("Impressionism", 'impressionism OR monet OR pissarro OR sisley OR renoir'),
    "city": ("Cities", 'city OR cityscape* OR street OR venice OR paris OR london'),
}
CARD = "w.id, w.source, w.title, w.artist, w.date_text, w.type, w.fit, w.can_fill, w.crop_loss, w.width, w.height"


def fts_query(text: str) -> str:
    """Turn free text into a safe prefix query: every word must match."""
    return " ".join(f'"{t}"*' for t in re.findall(r"\w+", text)[:12])


def search(q="", shelf="", type="", source="", full_only=False, seed=1, offset=0, limit=48, artist=""):
    where, args = [], []
    match = SHELVES[shelf][1] if shelf in SHELVES else ""
    words = fts_query(q)
    if words:
        match = f"({match}) AND ({words})" if match else words
    join = ""
    if match:
        join = "JOIN works_fts ON works_fts.rowid = w.rowid"
        where.append("works_fts MATCH ?")
        args.append(match)
    elif q.strip():
        return {"total": 0, "works": []}  # punctuation only
    for column, value in (("w.type", type), ("w.source", source)):
        if value:
            where.append(f"{column}=?")
            args.append(value)
    if full_only:
        where.append("w.fit='full'")
    if artist:
        wanted = artists.key(artist)
        if not wanted:
            return {"total": 0, "works": []}
        where.append("artist_key(w.artist)=?")
        args.append(wanted)
    clause = "WHERE " + " AND ".join(where) if where else ""
    if words:
        # Title and artist matter most; paintings and highlights get a nudge.
        order = "bm25(works_fts, 5, 8, 2, 1) - w.boost - (w.type='Painting')*2, w.id"
        order_args = []
    elif artist:
        order, order_args = "w.type!='Painting', w.year IS NULL, w.year, w.title, w.id", []
    else:
        # Stable shuffle: the same seed pages consistently, a new seed is a new wall.
        order = "((w.rowid * 2654435761 + ?) % 1000003) / (1 + w.boost*2 + (w.type='Painting')*6), w.id"
        order_args = [int(seed) * 7919 % 1000003]
    with db.connect() as con:
        total = con.execute(f"SELECT count(*) FROM works w {join} {clause}", args).fetchone()[0]
        rows = con.execute(
            f"SELECT {CARD} FROM works w {join} {clause} ORDER BY {order} LIMIT ? OFFSET ?",
            args + order_args + [limit, offset],
        ).fetchall()
    return {"total": total, "works": [dict(r) for r in rows]}


def similar(work: dict, limit=12):
    terms = []
    if work["artist"] and not re.search(r"unknown|artist|anonymous", work["artist"], re.I):
        terms.append('artist:"%s"' % " ".join(re.findall(r"\w+", work["artist"])))
    for tag in (work["tags"] or "").split(" ; ")[:4]:
        words = " ".join(re.findall(r"\w+", tag))
        if words:
            terms.append(f'tags:"{words}"')
    if not terms:
        return []
    with db.connect() as con:
        rows = con.execute(
            f"SELECT {CARD} FROM works w JOIN works_fts ON works_fts.rowid=w.rowid "
            "WHERE works_fts MATCH ? AND w.id != ? "
            "ORDER BY bm25(works_fts, 1, 6, 2, 1) - (w.type=?)*2 LIMIT ?",
            (" OR ".join(terms), work["id"], work["type"], limit),
        ).fetchall()
    return [dict(r) for r in rows]
