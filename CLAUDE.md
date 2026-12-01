# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Web scraping automation for DeathGrind.club music database. Extracts band/album data via API, filters by record labels, validates against YouTube for underground material discovery, extracts download links, and downloads/organizes files automatically.

The entire codebase (variable names, logs, comments, UI) is in Spanish.

## Tech Stack

- Python 3.13+
- Playwright + playwright-stealth (async browser automation with anti-detection for YouTube)
- Requests (HTTP/API calls, threaded with connection pooling)
- Custom `.env` parser in `modules/utils.py` (not the python-dotenv library)
- psutil (optional, for system resource detection)

## Installation

```bash
python -m venv env
source env/bin/activate
pip install -r requirements.txt
playwright install chromium

# System dependencies (download/extraction)
# Arch: sudo pacman -S unrar p7zip && yay -S megatools
```

## Primary Command

```bash
python main.py
```

Interactive prompts ask for: disc types, headless mode, resume vs clean start. No CLI flags.

Honduran blogs (metalhonduras, honduraspaisdelrock; Blogger JSON feeds, Mediafire links, no DeathGrind login) into the same destination (`modules/blogs.py`):

```bash
python descargar_blogs.py --solo-catalogo   # writes data/blogs_honduras.json (every post, decision, reason); downloads nothing
python descargar_blogs.py --limite 3        # at most 3 releases; --blog metalhonduras|honduraspaisdelrock for one blog
```

It skips compilations, posts without Mediafire, all-non-rock genres, published or queued albums and blacklisted bands. The post id `blogger:<blog>:<id>` in `data/descargados.txt` prevents a second download; a post whose links are all parts ("parte 1", "parte 2") is merged into one folder.

Only 34 of the 278 blog releases carry a year in their title, and click-auto-editor's `buscar` sorts the queue by year with yearless albums last (behind ~4,400). A downloaded release without a year takes the year most of its tracks carry in their tags (`ffprobe`) into its folder name. A release with no image file and no art embedded in its audio gets the post's first image (asked at 1600 px) as `cover.*`: without a cover the service cannot show the album.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 env/bin/python -m unittest discover -s tests -t .
```

stdlib `unittest` with fakes: no test logs in or asks for links. `PYTHONDONTWRITEBYTECODE=1` keeps the tracked `modules/__pycache__/*.pyc` unchanged.

## Commits and PRs

Commits in English, Gitmoji + Conventional Commits, following `templates/commit-template.en.git.txt`. PR bodies follow `.github/pull_request_template.md`. Issues use the form `.github/ISSUE_TEMPLATE/pendiente.yml` (a bug, risk or improvement left for later).

## Architecture

### Pipeline (`main.py`)

```
ejecutar_pipeline() — 3 steps:
  Step 1: extraer_bandas.run()        → API scrape, filter by label/downloaded/failed → data/repertorio.json
  Step 2: filtrar_youtube.run()       → Playwright async, parallel YouTube search     → data/repertorio_filtrado.json
  Step 3: extraer_links.run()         → skip published, queued and blacklisted-band albums, newest posts first, parallel link extraction → data/repertorio_con_links.json

ejecutar_descarga() — separate call after pipeline:
  Step 4: descargar_y_organizar.run() → Download, extract, rename, organize files (blacklisted bands skipped here too)
```

Resume mode only skips the initial extraction step when `data/repertorio.json` already exists; YouTube filtering and link extraction are recalculated each run.

### Module Architecture

| Module                             | Concurrency                            | Purpose                                                                                          |
| ---------------------------------- | -------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `modules/extraer_bandas.py`        | ThreadPoolExecutor (3 workers)         | Scrapes posts by genre, filters by label blacklist, already-downloaded, and failed posts         |
| `modules/filtrar_youtube.py`       | asyncio + Playwright (N browser pages) | Searches YouTube for "full album" streams; if found, marks release as mainstream and excludes it |
| `modules/extraer_links.py`         | ThreadPoolExecutor (N workers)         | Fetches download links per post via API with thread-local sessions                               |
| `modules/descargar_y_organizar.py` | Sequential                             | Downloads from multiple services, extracts archives, renames/organizes into destination          |
| `modules/utils.py`                 | —                                      | Shared constants, auth, rate limiting, resource detection                                        |
| `modules/logger.py`                | —                                      | Centralized logging with emoji formatter                                                         |

### Key Patterns

- **Rate limiting**: All API modules retry indefinitely on HTTP 429 with exponential backoff (base 30s, max 300s). `delay_con_jitter()` adds randomness to all delays.
- **Authentication**: `crear_sesion_autenticada()` in `utils.py` handles login, CSRF token extraction, and session setup. All API modules reuse this. The login sends the `csrfToken` printed in the sign-in page (`window.__USER_DATA__`), not the `csrfToken` cookie: the cookie one gets HTTP 419. It falls back to the cookie when the page has no token. Several logins in a row lock the account for a while (403), so tests use fakes and never log in.
- **Download credits**: `GET /posts/{id}/links` depends on the account's download credits (the site says a like adds 1, a repaired link 5 and a donated dollar 10). With none left the site answers 403 `{"errorCode": "DOWNLOAD_CREDITS_EXHAUSTED"}`. `extraer_links.py` then stops asking for links in every worker and prints how many releases were not asked; those keep no `download_links` key (they are not marked as having no links). The links already obtained are saved and downloaded.
- **Likes for credits**: `scripts/likes_a_mano.py` opens, one by one, the posts of the albums already on the channel so the user can like them by hand.
  - It takes the posts from `data/descargados.txt` and from `data/catalogo_posts.txt`, and keeps those that match click-auto-editor's registry.
  - The catalog is every post of the genres in `generos_activos.txt`, with no filters. It finds channel videos that did not come from the scraper.
  - The window builds the catalog the first time it opens. Walking DeathGrind takes a few minutes and spends no credits.
  - `--actualizar-catalogo` builds it again.
- **Published albums**: before asking for links, `extraer_links.run()` drops the releases already in click-auto-editor's registry (`data/agente/ya_publicados.tsv`) and prints up to 10 of them. It loads click-auto-editor's own `registro_publicados.py` (`utils.cargar_publicados()`), so the "band\|album" key is the same one the publishing service uses (no case, accents, signs, year or type tag). If that code is not found it warns and skips nothing. If it is there but fails to load (syntax error, import error, no `leer`, unreadable file), the step stops before any `/links` request with one message that names the file and the cause, with no traceback: skipping nothing would spend download credits on albums already published.
- **Albums already in the queue**: the step also drops the releases that click-auto-editor already holds in a queue folder, not yet published, and prints up to 10 of them with their folder (`utils.cargar_cola()`, `extraer_links.sacar_en_cola()`).
  - The folders come from click-auto-editor's `config.py`: `DIRS_ORIGEN_RENDER` (`01_limpieza_de_impurezas`, `Album/`, `EP/`), `DIR_RENDERIZANDO`, `DIR_UPLOAD` and `DIR_CENSURA`. A folder name is compared with the same `registro_publicados.clave`, so "Band - Album (2008) [EP]" and "Band - Album__2" match "Band - Album".
  - A folder that cannot be read (the render SSD not mounted) is reported with one `⚠️` line, and the other folders still count.
  - Without `config.py` or `registro_publicados.py` it warns and skips nothing. If either is there but fails to load, the step stops before any `/links` request, as above.
  - It is a name match: a reissue with the same name is skipped too. `descargados.txt` only knows what this scraper downloaded, by post id; this catches albums that came from elsewhere or from another post. On 2026-11-16 it skipped 20 of 5401 pending releases.
- **Blacklisted bands**: the step also drops the releases of the bands on click-auto-editor's band blacklist and prints up to 10 of them (`utils.cargar_bandas_bloqueadas()`, `extraer_links.sacar_bandas_bloqueadas()`, called after `sacar_en_cola`). Added on 2026-11-18, after the channel got three copyright strikes from bands: those bands are never downloaded or uploaded again, and a `/links` request for them would spend a download credit.
  - The list is click-auto-editor's `lista_negra_bandas.txt` (its repo root; one band per line, blank lines and `#` lines ignored), not a file of this repo. It is read at each run from `CLICK_AUTO_EDITOR_DIR`, so there is no copy to keep in sync, and `lista_sello.txt` stays the label blacklist.
  - It is a name match only. The key of a band is the part before the `|` of `registro_publicados.clave(f"{band} - x")`, for the list lines and for each release's `band`, so "PROPHECY", "Prophecy" and "Próphecy" are one line, and "Prophecy of Doom" is another band. A namesake band is blocked too, and that is accepted. A name with no letters or digits has no key: it neither blocks nor is blocked.
  - Without click-auto-editor's `registro_publicados.py` it warns and skips nothing; without the list file nothing is blocked. If the code is there but fails to load, or the list cannot be read (a file saved in latin-1 is not UTF-8), the step stops before any `/links` request with one message that names the file and the cause, as above.
  - The download step applies the same filter, because releases that already carry links reach it without `extraer_links.run`: a `data/repertorio_con_links.json` from before the band went on the list, and the Mega queue (`data/mega_pendientes.json`, read by `descargar_y_organizar.run()` and by `procesar_mega_pendientes.py` when it starts). Blocked entries are also removed from the queue file (`descargar_y_organizar.sacar_bloqueadas_de_la_cola_mega()`).
- **Newest posts first**: the step asks for links in descending `post_id` order (`extraer_links.ordenar_mas_nuevos_primero()`), so when the credits run out the releases left unasked are the oldest posts. `data/repertorio_con_links.json`, and so the download, keeps that order.
  - The `post_id` grows with each DeathGrind post. Link age decides whether a download works, and the album year does not.
  - Data: 1038 credits on 2026-11-08 and 2026-11-16. The newest quarter of posts downloaded 59% of the time; the older half, 13% to 22%.
  - For the same album year, a newer post did about twice as well: 70% against 37% for 2024-26 albums, 40% against 15% for older ones.
- **Thread-local sessions**: `extraer_bandas.py` and `extraer_links.py` use `threading.local()` to give each worker its own `requests.Session` with connection pooling.
- **YouTube filter**: Revalidates the full current repertory on every run; no YouTube cache is used. A check that fails (a Chromium error or the per-release timeout) approves the release without a verdict: it prints `⚠️ sin verificar`, the run ends with `⚠️ N releases sin verificar (aprobados sin chequear)`, and it is not written to `data/youtube_checkpoint.jsonl`, so a resumed run checks it again. The approved and rejected lists come out in the order of `data/repertorio.json`, not in the order the checks finish.
- **Failed posts tracking**: `data/fallidos_bandas.txt` tracks posts with broken links, auto-expires after 30 days.
- **Mega cooldown**: When Mega rate-limits, cooldown timestamp is written to `data/mega_cooldown.txt` and pending downloads saved to `data/mega_pendientes.json`.

## DeathGrind.club API

```
Base URL: https://deathgrind.club/api
Endpoints:
  POST /auth/login             - Auth (returns CSRF token)
  GET  /posts/filter?genres={id}&offset={page} - List posts by genre
  GET  /posts/{id}/links       - Get download links for a post
  GET  /bands/{id}/discography - Get band's discography

Auth headers: x-csrf-token, x-uuid, Cookie (authToken, csrfToken)
```

## Configuration Files

| File                                     | Purpose                                                 |
| ---------------------------------------- | ------------------------------------------------------- |
| `.env`                                   | `DEATHGRIND_EMAIL`, `DEATHGRIND_PASSWORD`; optional `CLICK_AUTO_EDITOR_DIR` (default `~/Desktop/click-auto-editor`) |
| `generos_activos.txt`                    | TSV: genre ID, article count, name (header row skipped) |
| `lista_sello.txt`                        | Label blacklist (one per line)                          |
| click-auto-editor's `lista_negra_bandas.txt` | Band blacklist, read from `CLICK_AUTO_EDITOR_DIR` at each run (not in this repo) |
| `keywords_album.txt` / `keywords_ep.txt` | YouTube mainstream detection keywords                   |

## Data Files

| File                             | Persists | Purpose                                                      |
| -------------------------------- | -------- | ------------------------------------------------------------ |
| `data/descargados.txt`           | Yes      | Already downloaded releases (format: `post_id\|band\|album`) |
| `data/fallidos_bandas.txt`       | Yes      | Posts with broken links (auto-expires 30 days)               |
| `data/mega_pendientes.json`      | Yes      | Mega downloads deferred due to rate limiting                 |
| `data/mega_cooldown.txt`         | Yes      | Mega cooldown timestamp                                      |
| `data/blogs_honduras.json`       | Yes      | Catalog of every blog post with its decision and reason (`descargar_blogs.py`) |
| `data/repertorio.json`           | No       | Cleaned each run — intermediate pipeline data                |
| `data/repertorio_filtrado.json`  | No       | Cleaned each run                                             |
| `data/repertorio_con_links.json` | No       | Cleaned each run                                             |

## Disc Type IDs

```python
TIPOS_DISCO = {1: "Album", 2: "EP", 3: "Demo", 4: "Single", 5: "Split", 6: "Compilation", 7: "Live"}
```

## Supported Download Services

Mega.nz (via megadl), Mediafire, Google Drive, Yandex Disk, pCloud, Mail.ru Cloud, Workupload, direct HTTP links (.zip, .rar, .7z)

## Download Destination

```
/mnt/Entretenimiento/01_edicion_automatizada/01_limpieza_de_impurezas/
```

Overridable via `DESTINO_BASE` env var. Temp dir: `/tmp/deathgrind_downloads`.
