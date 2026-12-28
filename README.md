# FleetLog

Self-hosted fuel, maintenance, insurance, and receipt tracker for **autos, planes, and boats**. Designed for **Unraid + Docker** with a mobile-first PWA UI, one-tap phone camera receipt capture, and idempotent **Drivvo CSV import**.

## Quick Start (Docker Compose)

```bash
cp .env.example .env
docker compose up -d --build
```

Open `http://localhost:8080`, go to **Settings → Import Drivvo CSV**, and upload your export.

## Unraid Deployment

1. Push this repo to GitHub — `.github/workflows/docker.yml` publishes `ghcr.io/<owner>/<repo>:latest` (`linux/amd64` + `linux/arm64`).
2. Update `OWNER` in `unraid/fleetlog.xml` (or add manually in the Unraid **Docker** tab):
   - **Repository**: `ghcr.io/<owner>/<repo>:latest`
   - **Port**: `8080` → `8080`
   - **Path**: `/data` → `/mnt/user/appdata/fleetlog`
   - **PUID/PGID**: `99` / `100`
   - **TZ**: `America/Chicago`
   - **Optional**: `APP_PASSWORD` (enables login screen), `API_TOKEN` (for iOS Shortcuts → `POST /api/inbox`), `GEMINI_API_KEY` (high-accuracy AI vision receipt parsing; otherwise uses local Tesseract OCR offline).

## Local Dev & Tests

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
DATA_DIR=./data uvicorn app.main:app --reload --port 8080
pytest -q
```

## Privacy Note

`.gitignore` excludes `data/`, `*.db`, `*.csv`, and `.env` so your personal vehicle history and receipts are never committed to GitHub.
