# Frame Art

A home-network web app for choosing museum art and showing it on a Samsung Frame TV.

## What it does

- Searches public-domain works from the Cleveland Museum of Art, the Art Institute of Chicago, the Met and the Rijksmuseum.
- Hides works that would not look good at 3840×2160.
- Renders the exact picture the TV shows: filling the screen, or on a mat. Nothing is stretched.
- Waits if someone is watching TV, and only deletes images it uploaded itself.
- Favorites, recently shown, and optional rotation through favorites (off by default).

There are no logins: anyone who can reach the app can use it. Do not expose it to the internet.

## Run locally

    uv venv --managed-python --python 3.13 .venv
    uv pip install --python .venv/bin/python -r requirements-dev.txt
    .venv/bin/uvicorn app.main:app --port 8000
    .venv/bin/python -m pytest

## Deploy with Coolify

1. Create an application from this repository using the **Dockerfile** build pack.
2. Set the exposed port to `8000`.
3. Add persistent storage mounted at `/data`. It holds the TV pairing token, favorites and catalog.
4. Set `TV_HOST` to the TV's address, and reserve that address in your router.
5. Deploy, open the app, press **Pair with TV**, and choose Allow on the TV.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TV_HOST` | `192.168.0.117` | The Frame's IP address |
| `TV_NAME` | `frame-art` | Name shown on the TV's Allow prompt |
| `DATA_DIR` | `data` (`/data` in Docker) | Database, token and image cache |
| `KEEP_UPLOADS` | `15` | App uploads kept on the TV |
| `SYNC_HOURS` | `24` | How often the catalog refreshes |
| `CACHE_MB` | `1024` | Image cache limit |
| `MET_SCOPE` | `highlights,Paintings` | What to take from the Met; can add `Drawings`, `Prints`, `Photographs`. Empty turns it off |
| `MET_PER_SECOND` | `0.5` | Met works checked per second. Faster than about 1 gets refused |
| `RIJKS_SCOPE` | `top,paintings` | What to take from the Rijksmuseum; can add `drawings`. Empty turns it off |
| `RIJKS_PER_SECOND` | `3` | Rijksmuseum image sizes checked per second |
| `RECHECK_DAYS` | `90` | How long before a crawled work is checked again |

## The Met

The Met's API gives one record at a time and no pixel sizes, so the app crawls it in the
background. The first pass over the default scope takes roughly half a day and resumes after a
restart. Works appear in search as they are checked. If the museum refuses requests, the
app waits and tries again later.

## The Rijksmuseum

Records come in bulk from the museum's harvesting service, and each image's size is checked
once, so the first pass takes under an hour. Some titles are only available in Dutch.

## Fit rules (`app/fit.py`)

- **Full screen** by default when a 16:9 crop loses 8% or less.
- **Matted** otherwise. Cropping to fill stays available when it loses 45% or less.
- Works needing more than 1.3× enlargement, or with extreme shapes, are hidden.
