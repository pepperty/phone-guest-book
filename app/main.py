import hashlib
import os
import secrets
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from flask import (
    Flask,
    Response,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import RequestEntityTooLarge

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_ROOT = BASE_DIR / "uploads"
DB_PATH = BASE_DIR / "guestbook.db"
MAX_SECONDS = int(os.getenv("MAX_RECORDING_SECONDS", "45"))
MAX_FILE_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "80"))
MAX_FILE_SIZE_BYTES = MAX_FILE_SIZE_MB * 1024 * 1024
RATE_LIMIT_REQUESTS = int(os.getenv("RATE_LIMIT_REQUESTS", "15"))
RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("RATE_LIMIT_WINDOW_SECONDS", "300"))
MESSAGE_PROMPT = os.getenv("MESSAGE_PROMPT", "Leave your best wishes for the couple!")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "change-me-now")
SESSION_SECRET = os.getenv("SESSION_SECRET", secrets.token_hex(32))
PI_VIDEO_DEVICE = os.getenv("PI_VIDEO_DEVICE", "/dev/video0")
PI_AUDIO_DEVICE = os.getenv("PI_AUDIO_DEVICE", "default")
LIBCAMERA_PREVIEW_WIDTH = os.getenv("LIBCAMERA_PREVIEW_WIDTH", "1280")
LIBCAMERA_PREVIEW_HEIGHT = os.getenv("LIBCAMERA_PREVIEW_HEIGHT", "720")
LIBCAMERA_PREVIEW_FRAMERATE = os.getenv("LIBCAMERA_PREVIEW_FRAMERATE", "30")
HOST_VIDEO_CODEC_PREFERENCES = [
    os.getenv("HOST_VIDEO_CODEC", "libx264"),
    "h264_v4l2m2m",
    "mpeg4",
]

app = Flask(__name__, static_folder="static", template_folder="templates")
app.config["SECRET_KEY"] = SESSION_SECRET
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_SIZE_BYTES

rate_limit_cache: dict[str, list[float]] = {}
active_host_recording: dict[str, object] = {}
recording_lock = threading.Lock()


def iter_video_candidates() -> list[str]:
    detected = sorted(str(path) for path in Path("/dev").glob("video*"))
    ordered = [PI_VIDEO_DEVICE, *detected]
    unique_candidates: list[str] = []
    for device in ordered:
        if device not in unique_candidates:
            unique_candidates.append(device)
    return unique_candidates


def iter_audio_candidates() -> list[str]:
    ordered = [
        PI_AUDIO_DEVICE,
        "default",
        "plughw:1,0",
        "hw:1,0",
        "plughw:0,0",
        "hw:0,0",
    ]
    unique_candidates: list[str] = []
    for device in ordered:
        if device not in unique_candidates:
            unique_candidates.append(device)
    return unique_candidates


def can_stream_video_device(device: str) -> bool:
    probe_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-i",
        device,
        "-frames:v",
        "1",
        "-f",
        "null",
        "-",
    ]
    try:
        probe = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


def resolve_video_device() -> Optional[str]:
    for device in iter_video_candidates():
        if can_stream_video_device(device):
            return device
    return None


def can_stream_audio_device(device: str) -> bool:
    probe_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "alsa",
        "-i",
        device,
        "-t",
        "0.5",
        "-f",
        "null",
        "-",
    ]
    try:
        probe = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


def resolve_audio_device() -> Optional[str]:
    for device in iter_audio_candidates():
        if can_stream_audio_device(device):
            return device
    return None


def can_stream_libcamera() -> bool:
    probe_cmd = [
        "libcamera-vid",
        "-n",
        "-t",
        "800",
        "--width",
        LIBCAMERA_PREVIEW_WIDTH,
        "--height",
        LIBCAMERA_PREVIEW_HEIGHT,
        "--framerate",
        LIBCAMERA_PREVIEW_FRAMERATE,
        "--codec",
        "mjpeg",
        "-o",
        "/dev/null",
    ]
    try:
        probe = subprocess.run(
            probe_cmd,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


def detect_host_media_devices() -> dict[str, object]:
    video_devices = sorted(str(path) for path in Path("/dev").glob("video*"))
    audio_devices = sorted(str(path) for path in Path("/dev/snd").glob("*")) if Path("/dev/snd").exists() else []
    selected_video_device = resolve_video_device() if video_devices else None
    libcamera_usable = can_stream_libcamera()
    camera_backend = "v4l2" if selected_video_device else ("libcamera" if libcamera_usable else None)
    selected_audio_device = resolve_audio_device()
    return {
        "video_devices": video_devices,
        "audio_devices": audio_devices,
        "camera_detected": len(video_devices) > 0 or libcamera_usable,
        "camera_usable": selected_video_device is not None or libcamera_usable,
        "selected_video_device": selected_video_device,
        "camera_backend": camera_backend,
        "microphone_detected": selected_audio_device is not None or len(audio_devices) > 0,
        "selected_audio_device": selected_audio_device,
    }


def iter_host_video_codecs() -> list[str]:
    unique: list[str] = []
    for codec in HOST_VIDEO_CODEC_PREFERENCES:
        normalized = (codec or "").strip()
        if normalized and normalized not in unique:
            unique.append(normalized)
    return unique


def build_recording_command(
    input_args: list[str],
    output_path: Path,
    video_codec: str,
    audio_device: Optional[str],
) -> list[str]:
    ffmpeg_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *input_args]
    if audio_device:
        ffmpeg_cmd.extend(["-f", "alsa", "-i", audio_device])
    else:
        ffmpeg_cmd.extend(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono"])

    ffmpeg_cmd.extend(["-t", str(MAX_SECONDS), "-c:v", video_codec])

    # Encoder-specific tuning avoids startup failures on hardware codecs that
    # do not support x264-only options such as `-preset`.
    if video_codec in {"libx264", "libx265"}:
        ffmpeg_cmd.extend(["-preset", "veryfast"])

    ffmpeg_cmd.extend(["-pix_fmt", "yuv420p", "-c:a", "aac", str(output_path)])
    return ffmpeg_cmd


def read_process_error(process: Optional[subprocess.Popen]) -> str:
    if not isinstance(process, subprocess.Popen) or not process.stderr:
        return ""
    try:
        return (process.stderr.read() or "").strip()
    except Exception:
        return ""


@contextmanager
def db_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    with db_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS recordings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guest_name TEXT,
                original_filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                file_size INTEGER NOT NULL,
                duration_seconds REAL NOT NULL,
                user_agent TEXT,
                ip_address TEXT,
                created_at TEXT NOT NULL
            )
            """
        )


def get_client_ip() -> str:
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        return forwarded_for.split(",")[0].strip()
    return request.remote_addr or "unknown"


def enforce_rate_limit() -> None:
    ip = get_client_ip()
    now = time.time()
    timestamps = rate_limit_cache.get(ip, [])
    cutoff = now - RATE_LIMIT_WINDOW_SECONDS
    filtered = [ts for ts in timestamps if ts > cutoff]
    if len(filtered) >= RATE_LIMIT_REQUESTS:
        abort(429, description="Too many requests. Please try again later.")
    filtered.append(now)
    rate_limit_cache[ip] = filtered


def ensure_admin() -> None:
    if not session.get("is_admin"):
        abort(403, description="Admin login required")


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(24)
        session["csrf_token"] = token
    return token


def verify_csrf(csrf_token: str) -> None:
    if not csrf_token or csrf_token != session.get("csrf_token"):
        abort(403, description="Invalid CSRF token")


def sniff_file_type(content: bytes) -> Optional[str]:
    if len(content) < 12:
        return None
    if content[4:8] == b"ftyp":
        return "video/mp4"
    if content.startswith(b"\x1aE\xdf\xa3"):
        return "video/webm"
    return None


def unique_filename(extension: str, seed: str) -> str:
    digest = hashlib.sha256(f"{seed}-{time.time_ns()}-{secrets.token_hex(8)}".encode()).hexdigest()
    return f"msg_{digest[:24]}{extension}"


def timestamp_filename(prefix: str, extension: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{stamp}{extension}"


def parse_duration(raw_value: Optional[str]) -> float:
    try:
        duration = float(raw_value or "")
    except ValueError:
        abort(400, description="Invalid duration format")
    if duration <= 0 or duration > MAX_SECONDS:
        abort(400, description="Invalid video duration")
    return duration


def read_video_upload(file_obj: FileStorage) -> tuple[bytes, str]:
    raw = file_obj.read()
    size = len(raw)
    if size <= 0 or size > MAX_FILE_SIZE_BYTES:
        abort(400, description=f"File must be between 1 byte and {MAX_FILE_SIZE_MB}MB")
    detected_type = sniff_file_type(raw)
    if detected_type not in {"video/mp4", "video/webm"}:
        abort(400, description="Unsupported file type. Use MP4 or WebM.")
    return raw, detected_type


def cleanup_active_recording() -> None:
    aux_process = active_host_recording.get("aux_process")
    if isinstance(aux_process, subprocess.Popen) and aux_process.poll() is None:
        aux_process.terminate()
        try:
            aux_process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            aux_process.kill()
            aux_process.wait(timeout=1)

    process = active_host_recording.get("process")
    if isinstance(process, subprocess.Popen) and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)

    temp_path = active_host_recording.get("temp_path")
    if isinstance(temp_path, str):
        Path(temp_path).unlink(missing_ok=True)
    active_host_recording.clear()


def wait_for_file_ready(path: Path, timeout_seconds: float = 6.0) -> bool:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            if path.exists() and path.stat().st_size > 0:
                return True
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    try:
        return path.exists() and path.stat().st_size > 0
    except FileNotFoundError:
        return False




def stream_live_camera_preview(video_device: str) -> Iterator[bytes]:
    ffmpeg_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "v4l2",
        "-i",
        video_device,
        "-vf",
        "scale=960:-1",
        "-r",
        "10",
        "-q:v",
        "7",
        "-f",
        "mpjpeg",
        "pipe:1",
    ]

    process = subprocess.Popen(
        ffmpeg_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        if not process.stdout:
            return
        while True:
            chunk = process.stdout.read1(8192)
            if not chunk:
                break
            yield chunk
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)


def stream_live_camera_preview_libcamera() -> Iterator[bytes]:
    libcamera_cmd = [
        "libcamera-vid",
        "-n",
        "-t",
        "0",
        "--width",
        LIBCAMERA_PREVIEW_WIDTH,
        "--height",
        LIBCAMERA_PREVIEW_HEIGHT,
        "--framerate",
        LIBCAMERA_PREVIEW_FRAMERATE,
        "--codec",
        "mjpeg",
        "-o",
        "-",
    ]
    ffmpeg_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "mjpeg",
        "-i",
        "pipe:0",
        "-vf",
        "scale=960:-1",
        "-r",
        "10",
        "-q:v",
        "7",
        "-f",
        "mpjpeg",
        "pipe:1",
    ]

    try:
        libcamera_process = subprocess.Popen(
            libcamera_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        return

    ffmpeg_process = subprocess.Popen(
        ffmpeg_cmd,
        stdin=libcamera_process.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if libcamera_process.stdout:
        libcamera_process.stdout.close()

    try:
        if not ffmpeg_process.stdout:
            return
        while True:
            chunk = ffmpeg_process.stdout.read1(8192)
            if not chunk:
                break
            yield chunk
    finally:
        if ffmpeg_process.poll() is None:
            ffmpeg_process.terminate()
            try:
                ffmpeg_process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                ffmpeg_process.kill()
                ffmpeg_process.wait(timeout=1)

        if libcamera_process.poll() is None:
            libcamera_process.terminate()
            try:
                libcamera_process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                libcamera_process.kill()
                libcamera_process.wait(timeout=1)

def stop_active_process() -> tuple[float, Optional[str], int]:
    process = active_host_recording.get("process")
    aux_process = active_host_recording.get("aux_process")
    stop_strategy = str(active_host_recording.get("stop_strategy") or "ffmpeg_stdin")
    started_at = active_host_recording.get("started_at")
    if not isinstance(process, subprocess.Popen):
        abort(400, description="No active host recording")

    duration_seconds = max(0.1, min(MAX_SECONDS, time.time() - float(started_at or time.time())))

    stderr_output = None
    if process.poll() is None:
        if stop_strategy == "ffmpeg_stdin":
            try:
                _stdout_output, stderr_output = process.communicate(input="q\n", timeout=6)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                stderr_output = process.stderr.read() if process.stderr else None
        else:
            # For libcamera pipelines, stop the producer first so ffmpeg can
            # flush and finalize the MP4 container cleanly.
            if isinstance(aux_process, subprocess.Popen) and aux_process.poll() is None:
                aux_process.terminate()
                try:
                    aux_process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    aux_process.kill()
                    aux_process.wait(timeout=2)

            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

            if process.stderr:
                stderr_output = process.stderr.read()
    elif process.stderr:
        stderr_output = process.stderr.read()

    if isinstance(aux_process, subprocess.Popen) and aux_process.poll() is None:
        aux_process.terminate()
        try:
            aux_process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            aux_process.kill()
            aux_process.wait(timeout=2)

    active_host_recording["duration_seconds"] = duration_seconds
    return duration_seconds, stderr_output, int(process.returncode or 0)


@app.errorhandler(RequestEntityTooLarge)
def file_too_large(_error: RequestEntityTooLarge):
    return jsonify({"detail": f"File is too large. Max size is {MAX_FILE_SIZE_MB}MB."}), 413


@app.get("/")
def index() -> str:
    host_media = detect_host_media_devices()
    return render_template(
        "index.html",
        max_seconds=MAX_SECONDS,
        message_prompt=MESSAGE_PROMPT,
        max_size_mb=MAX_FILE_SIZE_MB,
        host_media=host_media,
    )


@app.post("/upload")
def upload():
    enforce_rate_limit()
    duration_seconds = parse_duration(request.form.get("duration_seconds"))

    video = request.files.get("video")
    if not video:
        abort(400, description="Missing video file")

    raw, detected_type = read_video_upload(video)
    ext = ".mp4" if detected_type == "video/mp4" else ".webm"
    current_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    save_dir = UPLOAD_ROOT / current_day
    save_dir.mkdir(parents=True, exist_ok=True)

    guest_name = (request.form.get("guest_name") or "").strip()
    safe_name = unique_filename(ext, guest_name or "guest")
    target_path = save_dir / safe_name
    target_path.write_bytes(raw)

    user_agent = request.headers.get("User-Agent", "")[:500]
    ip_address = get_client_ip()
    created_at = datetime.now(timezone.utc).isoformat()

    with db_conn() as conn:
        cursor = conn.execute(
            """
            INSERT INTO recordings (
                guest_name, original_filename, stored_filename, relative_path,
                mime_type, file_size, duration_seconds, user_agent, ip_address, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                guest_name[:120] if guest_name else None,
                Path(video.filename or "recording").name,
                safe_name,
                str(Path(current_day) / safe_name),
                detected_type,
                len(raw),
                duration_seconds,
                user_agent,
                ip_address,
                created_at,
            ),
        )
        recording_id = cursor.lastrowid

    return jsonify({"ok": True, "recording_id": recording_id})


@app.post("/host-record/start")
def host_record_start():
    enforce_rate_limit()
    host_media = detect_host_media_devices()
    if not host_media["camera_detected"]:
        abort(400, description="Raspberry Pi camera not detected")

    selected_video_device = resolve_video_device()
    if not selected_video_device and Path(PI_VIDEO_DEVICE).exists():
        selected_video_device = PI_VIDEO_DEVICE

    selected_audio_device = resolve_audio_device()
    libcamera_usable = bool(host_media.get("camera_backend") == "libcamera" or can_stream_libcamera())

    with recording_lock:
        existing = active_host_recording.get("process")
        if isinstance(existing, subprocess.Popen) and existing.poll() is None:
            abort(409, description="A recording is already in progress")
        cleanup_active_recording()

        temp_dir = UPLOAD_ROOT / ".tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        temp_name = unique_filename(".mp4", "host-recording")
        temp_path = temp_dir / temp_name

        process = None
        aux_process = None
        startup_errors: list[str] = []
        stop_strategy = "ffmpeg_stdin"

        if selected_video_device:
            input_args = ["-f", "v4l2", "-i", selected_video_device]
            for preferred_codec in iter_host_video_codecs():
                ffmpeg_cmd = build_recording_command(input_args, temp_path, preferred_codec, selected_audio_device)

                try:
                    process = subprocess.Popen(
                        ffmpeg_cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                except FileNotFoundError:
                    abort(500, description="ffmpeg is required on the Raspberry Pi host")
                except OSError as error:
                    startup_errors.append(f"{preferred_codec}: {error}")
                    process = None
                    continue

                time.sleep(0.35)
                if process.poll() is None:
                    break

                startup_error = read_process_error(process)
                if startup_error:
                    startup_errors.append(f"{preferred_codec}: {startup_error}")
                process = None

        if process is None and libcamera_usable:
            try:
                aux_process = subprocess.Popen(
                    [
                        "libcamera-vid",
                        "-n",
                        "-t",
                        "0",
                        "--width",
                        LIBCAMERA_PREVIEW_WIDTH,
                        "--height",
                        LIBCAMERA_PREVIEW_HEIGHT,
                        "--framerate",
                        LIBCAMERA_PREVIEW_FRAMERATE,
                        "--codec",
                        "mjpeg",
                        "-o",
                        "-",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except FileNotFoundError:
                aux_process = None

            if aux_process and aux_process.stdout:
                input_args = ["-f", "mjpeg", "-i", "pipe:0"]
                for preferred_codec in iter_host_video_codecs():
                    ffmpeg_cmd = build_recording_command(input_args, temp_path, preferred_codec, selected_audio_device)
                    try:
                        process = subprocess.Popen(
                            ffmpeg_cmd,
                            stdin=aux_process.stdout,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            text=True,
                        )
                    except FileNotFoundError:
                        abort(500, description="ffmpeg is required on the Raspberry Pi host")
                    except OSError as error:
                        startup_errors.append(f"libcamera/{preferred_codec}: {error}")
                        process = None
                        continue
                    stop_strategy = "terminate"

                    time.sleep(0.45)
                    if process.poll() is None:
                        break

                    startup_error = read_process_error(process)
                    if startup_error:
                        startup_errors.append(f"libcamera/{preferred_codec}: {startup_error}")
                    process = None

                aux_process.stdout.close()
                if process is None and aux_process.poll() is None:
                    aux_process.terminate()

        if process is None:
            cleanup_active_recording()
            if selected_video_device:
                detail = startup_errors[0] if startup_errors else "v4l2 start failed"
            else:
                detail = startup_errors[0] if startup_errors else "no usable camera backend"
            abort(500, description=f"Unable to start recording: {detail[:220]}")

        active_host_recording["process"] = process
        if aux_process is not None:
            active_host_recording["aux_process"] = aux_process
        active_host_recording["temp_path"] = str(temp_path)
        active_host_recording["started_at"] = time.time()
        active_host_recording["owner_ip"] = get_client_ip()
        active_host_recording["video_device"] = selected_video_device or "libcamera"
        active_host_recording["audio_device"] = selected_audio_device
        active_host_recording["stop_strategy"] = stop_strategy

    return jsonify({"ok": True})


@app.post("/host-record/stop")
def host_record_stop():
    enforce_rate_limit()

    with recording_lock:
        duration_seconds, stderr_output, return_code = stop_active_process()
        temp_path = active_host_recording.get("temp_path")
        if not isinstance(temp_path, str):
            cleanup_active_recording()
            abort(500, description="Recording file was not created")

        preview_file = Path(temp_path)
        if not wait_for_file_ready(preview_file):
            cleanup_active_recording()
            ffmpeg_error = (stderr_output or "").strip() or f"ffmpeg exited with status {return_code}"
            abort(500, description=f"Recording failed: {ffmpeg_error[:220]}")

        raw = preview_file.read_bytes()
        detected_type = sniff_file_type(raw)
        if detected_type != "video/mp4":
            cleanup_active_recording()
            abort(500, description="Recorded file format is invalid")

        current_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        save_dir = UPLOAD_ROOT / current_day
        save_dir.mkdir(parents=True, exist_ok=True)
        safe_name = timestamp_filename("host_recording", ".mp4")
        target_path = save_dir / safe_name
        target_path.write_bytes(raw)

        user_agent = request.headers.get("User-Agent", "")[:500]
        ip_address = get_client_ip()
        created_at = datetime.now(timezone.utc).isoformat()
        with db_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO recordings (
                    guest_name, original_filename, stored_filename, relative_path,
                    mime_type, file_size, duration_seconds, user_agent, ip_address, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    None,
                    preview_file.name,
                    safe_name,
                    str(Path(current_day) / safe_name),
                    detected_type,
                    len(raw),
                    duration_seconds,
                    user_agent,
                    ip_address,
                    created_at,
                ),
            )
            recording_id = cursor.lastrowid

        cleanup_active_recording()

    return jsonify({"ok": True, "duration_seconds": duration_seconds, "recording_id": recording_id})




@app.get("/host-record/live")
def host_record_live():
    with recording_lock:
        process = active_host_recording.get("process")
        if isinstance(process, subprocess.Popen) and process.poll() is None:
            abort(409, description="Live preview is unavailable while recording is in progress")

    host_media = detect_host_media_devices()
    if not host_media["camera_usable"]:
        abort(404, description="Raspberry Pi camera not detected")

    selected_video_device = resolve_video_device()
    stream = stream_live_camera_preview(selected_video_device) if selected_video_device else stream_live_camera_preview_libcamera()

    return Response(
        stream,
        mimetype="multipart/x-mixed-replace; boundary=ffmpeg",
        headers={"Cache-Control": "no-store"},
    )

@app.get("/host-record/preview")
def host_record_preview():
    temp_path = active_host_recording.get("temp_path")
    if not isinstance(temp_path, str):
        abort(404, description="No preview available")

    preview_file = Path(temp_path)
    if not preview_file.exists():
        abort(404, description="Preview file missing")

    return send_file(preview_file, as_attachment=False, download_name=preview_file.name, mimetype="video/mp4")


@app.post("/host-record/submit")
def host_record_submit():
    enforce_rate_limit()
    guest_name = (request.form.get("guest_name") or "").strip()

    with recording_lock:
        process = active_host_recording.get("process")
        if isinstance(process, subprocess.Popen) and process.poll() is None:
            abort(400, description="Stop recording before submitting")

        temp_path = active_host_recording.get("temp_path")
        if not isinstance(temp_path, str):
            abort(400, description="No host recording to submit")

        source_path = Path(temp_path)
        if not source_path.exists():
            cleanup_active_recording()
            abort(400, description="Recording file is missing")

        raw = source_path.read_bytes()
        if len(raw) > MAX_FILE_SIZE_BYTES:
            cleanup_active_recording()
            abort(400, description=f"Recording exceeds max size of {MAX_FILE_SIZE_MB}MB")

        detected_type = sniff_file_type(raw)
        if detected_type != "video/mp4":
            cleanup_active_recording()
            abort(500, description="Recorded file format is invalid")

        current_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        save_dir = UPLOAD_ROOT / current_day
        save_dir.mkdir(parents=True, exist_ok=True)

        safe_name = unique_filename(".mp4", guest_name or "guest")
        target_path = save_dir / safe_name
        target_path.write_bytes(raw)

        user_agent = request.headers.get("User-Agent", "")[:500]
        ip_address = get_client_ip()
        created_at = datetime.now(timezone.utc).isoformat()
        duration_seconds = float(active_host_recording.get("duration_seconds") or MAX_SECONDS)

        with db_conn() as conn:
            cursor = conn.execute(
                """
                INSERT INTO recordings (
                    guest_name, original_filename, stored_filename, relative_path,
                    mime_type, file_size, duration_seconds, user_agent, ip_address, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guest_name[:120] if guest_name else None,
                    source_path.name,
                    safe_name,
                    str(Path(current_day) / safe_name),
                    detected_type,
                    len(raw),
                    duration_seconds,
                    user_agent,
                    ip_address,
                    created_at,
                ),
            )
            recording_id = cursor.lastrowid

        cleanup_active_recording()

    return jsonify({"ok": True, "recording_id": recording_id})


@app.post("/host-record/reset")
def host_record_reset():
    enforce_rate_limit()
    with recording_lock:
        process = active_host_recording.get("process")
        if isinstance(process, subprocess.Popen) and process.poll() is None:
            stop_active_process()
        cleanup_active_recording()
    return jsonify({"ok": True})


@app.get("/admin")
def admin_page():
    if not session.get("is_admin"):
        return render_template("login.html", error=None)

    with db_conn() as conn:
        recordings = conn.execute("SELECT * FROM recordings ORDER BY id DESC").fetchall()

    return render_template("admin.html", recordings=recordings, csrf_token=get_csrf_token())


@app.post("/admin/login")
def admin_login():
    enforce_rate_limit()
    password = request.form.get("password", "")
    if secrets.compare_digest(password, ADMIN_PASSWORD):
        session["is_admin"] = True
        get_csrf_token()
        return redirect(url_for("admin_page"), code=303)
    return render_template("login.html", error="Invalid password"), 401


@app.post("/admin/logout")
def admin_logout():
    verify_csrf(request.form.get("csrf_token", ""))
    session.clear()
    return redirect(url_for("admin_page"), code=303)


@app.get("/video/<int:recording_id>")
def get_video(recording_id: int):
    ensure_admin()
    with db_conn() as conn:
        row = conn.execute("SELECT relative_path, stored_filename FROM recordings WHERE id = ?", (recording_id,)).fetchone()
    if not row:
        abort(404, description="Recording not found")

    file_path = UPLOAD_ROOT / row["relative_path"]
    if not file_path.exists():
        abort(404, description="File missing")

    return send_file(file_path, as_attachment=False, download_name=row["stored_filename"])


@app.post("/delete/<int:recording_id>")
def delete_video(recording_id: int):
    ensure_admin()
    verify_csrf(request.form.get("csrf_token", ""))

    with db_conn() as conn:
        row = conn.execute("SELECT relative_path FROM recordings WHERE id = ?", (recording_id,)).fetchone()
        if not row:
            abort(404, description="Recording not found")
        conn.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))

    file_path = UPLOAD_ROOT / row["relative_path"]
    if file_path.exists():
        file_path.unlink(missing_ok=True)

    return redirect(url_for("admin_page"), code=303)


@app.get("/export.csv")
def export_csv() -> Response:
    ensure_admin()

    with db_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, guest_name, original_filename, stored_filename, relative_path,
                   mime_type, file_size, duration_seconds, user_agent, ip_address, created_at
            FROM recordings
            ORDER BY id DESC
            """
        ).fetchall()

    headers = [
        "id",
        "guest_name",
        "original_filename",
        "stored_filename",
        "relative_path",
        "mime_type",
        "file_size",
        "duration_seconds",
        "user_agent",
        "ip_address",
        "created_at",
    ]

    def iter_rows() -> Iterator[str]:
        yield ",".join(headers) + "\n"
        for row in rows:
            values = [row[h] if row[h] is not None else "" for h in headers]
            output = []
            for value in values:
                text = str(value).replace('"', '""')
                output.append(f'"{text}"')
            yield ",".join(output) + "\n"

    return Response(
        iter_rows(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=recordings_export.csv"},
    )


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
