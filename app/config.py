import os
from pathlib import Path

# The Frame's address. Required: the app refuses to start without it.
TV_HOST = os.environ.get("TV_HOST", "").strip()
TV_NAME = os.environ.get("TV_NAME", "frame-art")
DATA_DIR = Path(os.environ.get("DATA_DIR", "data"))
KEEP_UPLOADS = int(os.environ.get("KEEP_UPLOADS", "15"))
SYNC_HOURS = float(os.environ.get("SYNC_HOURS", "24"))
CACHE_MB = int(os.environ.get("CACHE_MB", "1024"))
# Museum images are fetched through this image cache (wsrv.nl), which keeps copies on a CDN
# and shrinks thumbnails before they reach us. Empty fetches straight from the museums.
IMAGE_PROXY = os.environ.get("IMAGE_PROXY", "https://wsrv.nl/").strip()
# What to take from the Met: "highlights" and/or Paintings, Drawings, Prints, Photographs.
MET_SCOPE = [s.strip() for s in os.environ.get("MET_SCOPE", "highlights,Paintings").split(",") if s.strip()]
MET_PER_SECOND = max(0.1, float(os.environ.get("MET_PER_SECOND", "0.5")))  # works checked
# Rijksmuseum: "paintings", "top" (their Top 1000) and/or "drawings".
RIJKS_SCOPE = [s.strip() for s in os.environ.get("RIJKS_SCOPE", "top,paintings").split(",") if s.strip()]
RIJKS_PER_SECOND = max(0.1, float(os.environ.get("RIJKS_PER_SECOND", "3")))
# How long before a crawled work is checked again.
RECHECK_DAYS = float(os.environ.get("RECHECK_DAYS", "90"))
# Set to 0 to run without background threads (tests).
BACKGROUND = os.environ.get("BACKGROUND", "1") == "1"
# Identifies the app to museum APIs. Deliberately generic.
USER_AGENT = "home-art-display"
