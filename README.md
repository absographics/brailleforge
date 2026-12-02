---
title: BrailleForge
sdk: docker
app_port: 7860
---

# BrailleForge

Convert scanned Urdu and Arabic books into verified, device-ready `.brf`
(Braille Ready Format) files for the HumanWare Brailliant BI 40X.

BrailleForge takes line-faithful transcribed page text (Roman Urdu for Urdu
books; Arabic with Urdu glosses marked for Arabic books), normalizes it with
a fully logged diff, wraps it at exact braille-cell boundaries (40 cells by
default), builds the fehrist (index) first, encodes it with liblouis, and
only exports after **all 6 QA audits pass** — line width, index accuracy,
back-translation, encoder self-check, coverage, and an independent final
re-open of the written file. Uncertain readings are flagged, never guessed.

The seeded demo project is **Asan Sarf, Volume 3** — a complete real book
whose `.brf` output is byte-identical to the file delivered to its reader.

Transcription itself is done by the operator/agent outside the app;
BrailleForge never invents text.

## Run locally

```sh
./run.sh            # http://127.0.0.1:8765/
```

## Deploy

See [DEPLOY.md](DEPLOY.md) — Hugging Face Spaces (Docker SDK, port 7860)
is the preferred target; Render (Docker web service) is the fallback.
