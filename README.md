# Frame Art

A home-network web app for choosing museum art and showing it on a Samsung Frame TV.

## What it does

- Searches public-domain works from the Cleveland Museum of Art and the Art Institute of Chicago.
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

## Fit rules (`app/fit.py`)

- **Full screen** by default when a 16:9 crop loses 8% or less.
- **Matted** otherwise. Cropping to fill stays available when it loses 45% or less.
- Works needing more than 1.3× enlargement, or with extreme shapes, are hidden.
