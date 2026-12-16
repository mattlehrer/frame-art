# Frame Art

A home-network web app for choosing museum art and showing it on a Samsung Frame TV.

<p align="center">
  <img src="docs/discover-desktop.png" alt="Searching the catalog" width="49%">
  <img src="docs/detail-desktop.png" alt="A work shown on a mat, as it will look on the TV" width="49%">
</p>

|                                                                         |                                                                                                |
| ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| **Search** six museums at once and see only works that suit the screen. | **Preview** the exact picture the TV will show: on a mat in any colour, or filling the screen. |
| ![Playlists](docs/playlist-desktop.png)                                 | ![Schedule and day plan](docs/schedule-desktop.png)                                            |
| **Playlists** of your own, each with its own interval and order.        | **Schedule** rotation, a day plan, and what's up next, which you can reorder or skip.          |

Responsive, obviously:

<p align="center">
  <img src="docs/discover-mobile.png" alt="Discover on a phone" width="30%">
  <img src="docs/detail-mobile.png" alt="A work on a phone" width="30%">
  <img src="docs/schedule-mobile.png" alt="The schedule on a phone" width="30%">
</p>

## What it does

- Searches public-domain works from the Cleveland Museum of Art, the Art Institute of Chicago, the Met, the Rijksmuseum, the National Gallery of Art (Washington) and SMK (National Gallery of Denmark).
- Hides works that would not look good at 3840×2160.
- Add your own art from a file (JPEG, PNG, WebP, HEIC) or a link to an image or a page showing one.
  Before adding, it shows how the picture will fit: whether it fills the screen, what a crop would
  remove, and whether it is too small to look sharp. Links to Wikimedia Commons and IIIF images
  (most museums) are swapped for the largest version available. Anyone can delete an upload.
- Renders the exact picture the TV shows: filling the screen, or on a mat. Nothing is stretched.
- Waits if someone is watching TV, and only deletes images it uploaded itself.
- Favorites, recently shown, and optional rotation (off by default). The Schedule tab controls it: change
  every N minutes/hours/days or at set clock times, in order, shuffled or longest-since-shown. You can reorder,
  skip or leave out upcoming works, and set each one's layout, mat, crop and how long it stays up.
- Playlists: make your own lists besides Favorites. Each can have its own interval and order. A day plan
  picks what plays when ("weekdays 7-10 am: Bright", "evenings: Dark portraits", or hold overnight), and a
  scene starting changes the picture at once. Or pick a playlist by hand until the day plan moves on.

There are no logins: anyone who can reach the app can use it. Do not expose it to the internet.

## What you need

- A Samsung Frame TV on the same network as the app, with a fixed (reserved) IP address.
  Built against a 2022 55" model (LS03B); other years are untested.
- [uv](https://docs.astral.sh/uv/) to run it from source, or Docker.

## Run locally

Install, replacing the address below with your TV's:

    uv venv --managed-python --python 3.13 .venv
    uv pip install --python .venv/bin/python -r requirements-dev.txt
    TV_HOST=192.168.1.50 .venv/bin/uvicorn app.main:app --port 8000

`TV_HOST` is required; the app will not start without it. Open <http://localhost:8000>, turn
the TV on, press **Pair with TV** and choose Allow on the TV. To use it from a phone, add
`--host 0.0.0.0` and open the computer's address instead.

Search results appear as the catalog is fetched from the museums, so a new install starts empty.

## Run with Docker

    docker build -t frame-art .
    docker run -d -p 8000:8000 -e TV_HOST=192.168.1.50 -v frame-art:/data frame-art

## Develop

    .venv/bin/python -m pytest

Tests need no TV and no `TV_HOST`. The layout:

| Path                              | Contents                                                                         |
| --------------------------------- | -------------------------------------------------------------------------------- |
| `app/main.py`                     | HTTP API                                                                         |
| `app/tv.py`, `app/display.py`     | TV connection; uploading, showing and rotation                                   |
| `app/schedule.py`                 | Rotation rules, the day plan, and the arithmetic of when the next change happens |
| `app/sources/`, `app/indexer.py`  | One module per museum, and the background catalog sync                           |
| `app/search.py`, `app/artists.py` | Search, shelves and artist matching                                              |
| `app/fit.py`, `app/images.py`     | Fit rules and rendering                                                          |
| `app/uploads.py`                  | Adding your own art from files and links                                         |
| `app/static/`                     | Web page in plain HTML, CSS and JavaScript, with no build step                   |

## Notes for coding agents

- To run the app without a TV or museum crawling, use
  `BACKGROUND=0 TV_HOST=192.0.2.1 .venv/bin/uvicorn app.main:app`. The catalog stays empty
  unless `DATA_DIR` already holds one.
- A configured `TV_HOST` is somebody's real TV. Ask before pairing, uploading, changing the
  picture or deleting anything on it.
- Keep scripts that touch a TV outside the repository, and don't name them like tests, or
  pytest may run them.
- Keep the User-Agent generic and free of personal details.
- Museum APIs have limits; don't raise the request rates to speed up a crawl.

## Deploy with Coolify

1. Create an application from this repository using the **Dockerfile** build pack.
2. Set the exposed port to `8000`.
3. Add persistent storage mounted at `/data`. It holds the TV pairing token, favorites and catalog.
4. Set the `TV_HOST` environment variable to the TV's address (required), and reserve that
   address in your router.
5. Deploy, open the app, press **Pair with TV**, and choose Allow on the TV.
6. Optional: turn on **Include Source Commit in Build**, so `/api/health` shows the deployed commit.

## When a push doesn't reach the TV

- `/api/health` shows the running build: `commit` (if Coolify passed it) and `code`, a fingerprint
  of the code. To get the same fingerprint for a checkout, run
  `cd app && find . -name '*.py' | sort | xargs cat | shasum -a 256` and compare the first 12 characters.
- `/api/status` shows the job, the step it is on (`stage`) and when that step began (`since`).
- `/api/debug` shows what the TV worker is doing, how long it has been at it, works whose image failed
  recently, and the worker's current stack. `/api/debug/threads` shows every thread's stack.
- The log has a line for each step of each push, with how long it took.

Every download and TV call has a time limit. If the worker still spends 5 minutes on one step,
a watchdog logs where it was stuck, gives up on that push and starts a new worker. Rotation
skips a work whose image failed to download for 6 hours, so one broken image can't stall rotation.

## Settings

| Variable           | Default                    | Meaning                                                                                    |
| ------------------ | -------------------------- | ------------------------------------------------------------------------------------------ |
| `TV_HOST`          | none, required             | The Frame's IP address                                                                     |
| `TV_NAME`          | `frame-art`                | Name shown on the TV's Allow prompt                                                        |
| `DATA_DIR`         | `data` (`/data` in Docker) | Database, token and image cache                                                            |
| `KEEP_UPLOADS`     | `15`                       | App uploads kept on the TV                                                                 |
| `SYNC_HOURS`       | `24`                       | How often the catalog refreshes                                                            |
| `CACHE_MB`         | `1024`                     | Image cache limit                                                                          |
| `IMAGE_PROXY`      | `https://wsrv.nl/`         | Image cache that museum images are fetched through; empty fetches them directly            |
| `MET_SCOPE`        | `highlights,Paintings`     | What to take from the Met; can add `Drawings`, `Prints`, `Photographs`. Empty turns it off |
| `MET_PER_SECOND`   | `0.5`                      | Met works checked per second. Faster than about 1 gets refused                             |
| `RIJKS_SCOPE`      | `top,paintings`            | What to take from the Rijksmuseum; can add `drawings`. Empty turns it off                  |
| `RIJKS_PER_SECOND` | `3`                        | Rijksmuseum image sizes checked per second                                                 |
| `RECHECK_DAYS`     | `90`                       | How long before a crawled work is checked again                                            |

## The Met

The Met's API gives one record at a time and no pixel sizes, so the app crawls it in the
background. The first pass over the default scope takes roughly half a day and resumes after a
restart. Works appear in search as they are checked. If the museum refuses requests, the
app waits and tries again later.

## The Rijksmuseum

Records come in bulk from the museum's harvesting service, and each image's size is checked
once, so the first pass takes under an hour. Some titles are only available in Dutch.

## The National Gallery of Art and SMK

Both are plain catalog syncs, with no slow crawl. The NGA publishes its catalog as CSV files on
GitHub (about 190 MB), so it refreshes weekly and the first sync takes a few minutes. Only
works the NGA marks open access are used. SMK is read from its search API, public domain
works only; some titles are only available in Danish.

## Fit rules (`app/fit.py`)

- **Full screen** by default when a 16:9 crop loses 8% or less.
- **Matted** otherwise. Cropping to fill stays available when it loses 45% or less.
- Works needing more than 1.3× enlargement, or with extreme shapes, are hidden.
- Uploads are not hidden for softness: past 1.3× they get a warning and an "Add anyway". Past 3×
  enlargement, or with extreme shapes, they are refused.
- Links are fetched by the server, which refuses private, loopback and link-local addresses (checked on
  every redirect and again on connect), so a link can't reach the TV or other machines on the network.

## License

[MIT](LICENSE). Artworks and their records come from the museums and are subject to their terms.
