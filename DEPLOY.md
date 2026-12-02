# BrailleForge — Deployment Guide

BrailleForge is a dependency-free Python (stdlib-only) web app. It shells out
to exactly three system tools: `lou_translate` (liblouis), `pdfinfo` and
`pdftoppm` (poppler-utils). The `Dockerfile` in this repo installs all three
on `python:3.12-slim`. Nothing else is needed — no database, no build step.

## Environment contract

| Variable           | Meaning                                                        | Default |
|--------------------|----------------------------------------------------------------|---------|
| `PORT`             | When set, the app listens on this port and binds `0.0.0.0`.    | `8765`, bound to `127.0.0.1` (local) |
| `BRAILLEFORGE_DATA`| Directory holding all project state (`<slug>/project.json`, uploads, thumbnails, exports). | `./data` next to `app.py`; the Docker image sets it to `/data` |

Health check: `GET /health` → `200 ok`.

Local run is unchanged: `./run.sh` → http://127.0.0.1:8765/

## Option A (preferred): Hugging Face Spaces — Docker SDK

Permanent public URL, free, no card required.

1. Create a Hugging Face account (email + verification code) at
   https://huggingface.co/join — **this is the one step that needs the
   account holder**; everything after it is mechanical.
2. New Space → name: **`brailleforge`** → SDK: **Docker** → visibility:
   Public → Create Space.
3. Push the contents of the deploy folder (`brailleforge-deploy/`) to the
   Space's git repo — either `git push` over HTTPS (HF username + an access
   token from https://huggingface.co/settings/tokens) or the web file
   upload. The `README.md` frontmatter already declares
   `sdk: docker` and `app_port: 7860`.
4. The Space builds the `Dockerfile` and serves the app on port **7860**.
   URLs: `https://huggingface.co/spaces/<username>/brailleforge` and the
   direct app URL `https://<username>-brailleforge.hf.space`.
5. No environment variables need to be set: the image sets `PORT=7860` and
   `BRAILLEFORGE_DATA=/data` itself.

Notes for HF Spaces (free tier):

- The container filesystem is **ephemeral**: projects created in the UI live
  in `/data` and are lost when the Space restarts or rebuilds. The seeded
  Asan Sarf Vol 3 demo project is baked into the image, so it always
  reappears. Treat the hosted app as the working tool + demo; keep finished
  `.brf` exports downloaded. (Paid persistent storage exists but is not
  required.)
- Free Spaces sleep after inactivity; the first visit afterwards takes a
  little while to wake.

## Option B (fallback): Render — Docker web service via GitHub

1. Push the deploy folder to a GitHub repo (e.g. `brailleforge`).
2. Render account → New → **Web Service** → connect the repo → Runtime:
   **Docker** (Render detects the `Dockerfile` automatically).
3. Render injects `PORT` at runtime; `app.py` binds `0.0.0.0:$PORT`
   automatically — no port setting to change.
4. Optional durability: attach a persistent disk mounted at `/data`
   (the image already sets `BRAILLEFORGE_DATA=/data`), so UI-created
   projects survive restarts. Without a disk, behaviour matches HF:
   ephemeral state + baked-in demo seed.
5. Free web services spin down after inactivity and wake on the next visit.

## What is in the deploy folder

- `app.py`, `brailleforge/` (engine package), `run.sh` — the app.
- `Dockerfile` — the image described above.
- `seed/asan-sarf-vol3/` — the verified Asan Sarf Vol 3 demo project
  (`project.json` + its export bundle). The Dockerfile copies `seed/` into
  the data directory at build time.
- `README.md` — repo/Space front page (carries the HF Spaces frontmatter).
- `.gitignore` — excludes runtime `data/`, `__pycache__` and test outputs.

## Caveats

- Debian bookworm (the `python:3.12-slim` base) ships liblouis 3.26; the
  conversion was verified against liblouis 3.29. The tables and CLI are the
  same package names (`liblouis-bin`, `liblouis-data`); all 21 BrailleForge
  tests pass against 3.29 locally, and the encoding conventions used
  (en-us-g1, ar-ar-g1, en-us-brf.dis) are long-stable across both versions.
- Transcription is **not** part of the hosted app by design: page text is
  entered by the operator/agent. The app never invents text.
