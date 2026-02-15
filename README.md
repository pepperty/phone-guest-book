# Phone Video Guest Book (Flask)

A production-focused **Flask** web app for a wedding/event “phone video guest book”: guests trigger recording from the web page, while capture happens on the **Raspberry Pi host camera + microphone** and is saved locally on the Pi.

## What this app provides

- Recording page (`/`) with:
  - Optional guest name
  - Big **Record**, **Stop**, **Re-record**, **Submit** buttons
  - Raspberry Pi host camera/microphone detection status
  - Remaining-time countdown (configurable max duration)
  - Preview before submit
  - Save progress indicator
- Host recording endpoints (`/host-record/*`) with server-side safeguards:
  - Uses `ffmpeg` on the Pi host
  - Max duration enforcement
  - Max size validation
  - MP4 signature validation
- Legacy upload endpoint (`/upload`) with server-side safeguards:
  - Max duration validation
  - Max size validation
  - Binary signature check for MP4/WebM
  - Unique sanitized storage path (`uploads/YYYY-MM-DD/...`)
- SQLite metadata persistence (`guestbook.db`)
- Password-protected admin page (`/admin`) to:
  - List recordings
  - Play/download recordings (`/video/{id}`)
  - Delete recordings (`/delete/{id}`)
  - Export CSV metadata (`/export.csv`)
- Security basics:
  - Per-IP in-memory rate limiting
  - CSRF token checks for admin logout/delete
  - CORS disabled by default (not configured)

---

## Project layout

```text
.
├── app
│   ├── main.py
│   ├── static
│   │   ├── app.js
│   │   └── styles.css
│   └── templates
│       ├── admin.html
│       ├── index.html
│       └── login.html
├── uploads/
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── README.md
```

---

## Requirements

- Python 3.11+
- Linux/macOS/Windows (Raspberry Pi OS supported)
- `ffmpeg` installed on Raspberry Pi host (required for host camera/microphone recording)

---

## Environment variables

| Variable | Default | Description |
|---|---:|---|
| `ADMIN_PASSWORD` | `change-me-now` | Admin password |
| `SESSION_SECRET` | random at startup | Flask session signing secret (set this in prod) |
| `MAX_RECORDING_SECONDS` | `45` | Max recording duration in seconds |
| `MAX_UPLOAD_SIZE_MB` | `80` | Max upload file size |
| `RATE_LIMIT_REQUESTS` | `15` | Allowed requests/IP/window |
| `RATE_LIMIT_WINDOW_SECONDS` | `300` | Rate-limit window |
| `MESSAGE_PROMPT` | default wedding prompt | Text prompt shown on recording page |

---

## Run locally

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app/main.py
```

Open:
- Guest page: `http://localhost:8000`
- Admin page: `http://localhost:8000/admin`

---

## Run on Raspberry Pi (Flask)

These are exact commands for Raspberry Pi OS (Bookworm/Bullseye).

### 1) Install system packages

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip nginx ffmpeg
```

### 2) Copy project and install Python deps

```bash
cd /home/pi
git clone <your-repo-url> phone-guest-book
cd phone-guest-book
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### 3) Set environment variables

```bash
export ADMIN_PASSWORD='set-a-strong-password'
export SESSION_SECRET='set-a-long-random-secret'
export MAX_RECORDING_SECONDS='45'
export MAX_UPLOAD_SIZE_MB='80'
```

### 4) Test run directly

```bash
source .venv/bin/activate
python app/main.py
```

If it starts, open `http://<raspberrypi-ip>:8000`.

### 5) Production run with Gunicorn (recommended)

```bash
source .venv/bin/activate
gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 app.main:app
```

### 6) Optional systemd service on Raspberry Pi

Create `/etc/systemd/system/phone-guest-book.service`:

```ini
[Unit]
Description=Phone Guest Book Flask App
After=network.target

[Service]
User=pi
WorkingDirectory=/home/pi/phone-guest-book
Environment="ADMIN_PASSWORD=set-a-strong-password"
Environment="SESSION_SECRET=set-a-long-random-secret"
Environment="MAX_RECORDING_SECONDS=45"
Environment="MAX_UPLOAD_SIZE_MB=80"
ExecStart=/home/pi/phone-guest-book/.venv/bin/gunicorn --bind 0.0.0.0:8000 --workers 2 --threads 4 app.main:app
Restart=always

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable phone-guest-book
sudo systemctl start phone-guest-book
sudo systemctl status phone-guest-book
```

---

## Docker deployment

```bash
docker compose up --build -d
```

App listens on `0.0.0.0:8000` in the container.

The included `docker-compose.yml` maps Raspberry Pi camera and audio devices into the container:
- `/dev/video0` for camera
- `/dev/snd` for microphone/audio

If your Pi camera appears as a different device node, adjust the `devices` section accordingly.

---


## Raspberry Pi camera/microphone host recording

On the guest page, the app now shows whether host media devices were detected (`/dev/video*` and `/dev/snd/*`).
When recording starts, the Flask server launches `ffmpeg` on the Raspberry Pi host and records from:

- video device: `PI_VIDEO_DEVICE` (default `/dev/video0`)
- audio device: `PI_AUDIO_DEVICE` (default `default`)

This means recordings are always captured and stored on the Raspberry Pi host, not on the guest phone.

If your Pi uses different device names, set environment variables, for example:

```bash
export PI_VIDEO_DEVICE=/dev/video0
export PI_AUDIO_DEVICE=default
```

## Nginx reverse proxy + TLS (important for phone camera/mic)

Camera/mic generally require **HTTPS** on phones (except some localhost cases).

Example Nginx site config:

```nginx
server {
    listen 443 ssl http2;
    server_name your-domain.example;

    ssl_certificate /etc/letsencrypt/live/your-domain.example/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/your-domain.example/privkey.pem;

    client_max_body_size 100M;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## Browser compatibility notes (iOS/Safari)

- `MediaRecorder` support differs by iOS/Safari version.
- Client tries MIME types in this order:
  1. `video/mp4;codecs=h264,aac`
  2. `video/mp4`
  3. `video/webm;codecs=vp9,opus`
  4. `video/webm;codecs=vp8,opus`
  5. `video/webm`
- Server accepts MP4/WebM by file signature.
- If MediaRecorder is unsupported on a device/version, recording cannot start.

### Troubleshooting: `Could not start camera/microphone`

If you see an error like `Camera API is not available in this browser`, check the following:

- Use a supported browser: latest **Chrome**, **Safari**, or **Edge**.
- Avoid in-app browsers (for example Instagram, Facebook, Messenger). Open the link in the phone's real browser.
- Use **HTTPS** (or `http://localhost` for local testing). Camera APIs are blocked on non-secure origins.
- Confirm camera + microphone permissions are allowed for the site.
- On iOS, ensure Screen Time/Content Restrictions are not blocking camera usage.

---

## Routes

- `GET /`
- `POST /host-record/start`
- `POST /host-record/stop`
- `GET /host-record/preview`
- `POST /host-record/submit`
- `POST /host-record/reset`
- `POST /upload`
- `GET /admin`
- `POST /admin/login`
- `POST /admin/logout`
- `GET /video/<id>`
- `POST /delete/<id>`
- `GET /export.csv`

---

## Data and backups

Back up both:

- `guestbook.db`
- `uploads/`
