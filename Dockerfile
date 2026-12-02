# BrailleForge — deployment image (Hugging Face Spaces Docker SDK / Render).
# Python stdlib only; the only system tools the app shells out to are
# lou_translate (liblouis) and pdfinfo/pdftoppm (poppler-utils).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PORT=7860 \
    BRAILLEFORGE_DATA=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        liblouis-bin \
        liblouis-data \
        poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . .

# Bake the seeded demo project (Asan Sarf Vol 3) into the data directory so
# it is present on every fresh container start. On hosts with a persistent
# disk mounted at /data, the mount simply shadows this seed.
RUN mkdir -p /data && cp -a seed/. /data/

EXPOSE 7860

# app.py reads $PORT and binds 0.0.0.0 when PORT is set; Render overrides
# PORT at runtime and the app follows it automatically.
CMD ["python3", "app.py"]
