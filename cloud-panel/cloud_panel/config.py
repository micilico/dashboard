from __future__ import annotations

import os
from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"


PUBLIC_PREFIX = os.getenv("CLOUD_PANEL_PUBLIC_PREFIX", "/cloud-panel").rstrip("/")
MOUNT_PATH = os.getenv("CLOUD_PANEL_MOUNT_PATH", "/mnt/ultra-media")
CSRF_COOKIE = "cloud_panel_csrf"
CSRF_HEADER = "X-Cloud-Panel-CSRF"
INTERNAL_TOKEN = os.getenv("CLOUD_PANEL_INTERNAL_TOKEN", "").strip()
MAX_RATE_KEYS = int(os.getenv("CLOUD_PANEL_RATE_LIMIT_KEYS", "2048"))
RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_RATE_LIMIT_CALLS", "40"))
RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_RATE_LIMIT_SECONDS", "60"))
READ_RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_READ_RATE_LIMIT_CALLS", "120"))
READ_RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_READ_RATE_LIMIT_SECONDS", "60"))
SHARE_RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_SHARE_RATE_LIMIT_CALLS", "10"))
SHARE_RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_SHARE_RATE_LIMIT_SECONDS", "300"))
SHARE_LIST_RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_SHARE_LIST_RATE_LIMIT_CALLS", "600"))
SHARE_LIST_RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_SHARE_LIST_RATE_LIMIT_SECONDS", "60"))
CSRF_TOKEN_TTL_SECONDS = int(os.getenv("CLOUD_PANEL_CSRF_TOKEN_TTL_SECONDS", "43200"))
MAX_CSRF_TOKENS = int(os.getenv("CLOUD_PANEL_CSRF_TOKEN_KEYS", "128"))
TRUSTED_PROXY_IPS = {
    item.strip()
    for item in os.getenv("CLOUD_PANEL_TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",")
    if item.strip()
}
UPLOAD_CHUNK_SIZE = int(os.getenv("CLOUD_PANEL_UPLOAD_CHUNK_SIZE", str(1024 * 1024)))
# File transfers read the (remote) mount in large blocks so a download spends
# its time on bytes instead of on thread hand-offs. DEDICATED_DOWNLOAD_STREAMS
# bounds how many transfers may occupy that pool, keeping interactive requests
# responsive while a big file is streaming.
DOWNLOAD_CHUNK_SIZE = int(os.getenv("CLOUD_PANEL_DOWNLOAD_CHUNK_SIZE", str(1024 * 1024)))
DOWNLOAD_STREAM_LIMIT = int(os.getenv("CLOUD_PANEL_DOWNLOAD_STREAM_LIMIT", "6"))
RESOLVE_CACHE_TTL = float(os.getenv("CLOUD_PANEL_RESOLVE_CACHE_TTL", "15"))
RESOLVE_CACHE_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_RESOLVE_CACHE_MAX_ENTRIES", "512"))
THUMBNAIL_WIDTH = int(os.getenv("CLOUD_PANEL_THUMBNAIL_WIDTH", "320"))
THUMBNAIL_MAX_SOURCE_BYTES = int(os.getenv("CLOUD_PANEL_THUMBNAIL_MAX_SOURCE_BYTES", str(64 * 1024 * 1024)))
THUMBNAIL_CACHE_DIR = os.getenv("CLOUD_PANEL_THUMBNAIL_CACHE_DIR", "").strip()
THUMBNAIL_CACHE_MAX_FILES = int(os.getenv("CLOUD_PANEL_THUMBNAIL_CACHE_MAX_FILES", "1024"))
THUMBNAIL_CONCURRENCY = int(os.getenv("CLOUD_PANEL_THUMBNAIL_CONCURRENCY", "3"))
THUMBNAIL_RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_THUMBNAIL_RATE_LIMIT_CALLS", "600"))
THUMBNAIL_RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_THUMBNAIL_RATE_LIMIT_SECONDS", "60"))
SCANDIR_CACHE_TTL = float(os.getenv("CLOUD_PANEL_SCANDIR_CACHE_TTL", "0.5"))
SCANDIR_CACHE_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_SCANDIR_CACHE_MAX_ENTRIES", "256"))
FOLDER_SIZE_CACHE_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_FOLDER_SIZE_CACHE_MAX_ENTRIES", "128"))
PATH_LOCK_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_PATH_LOCK_MAX_ENTRIES", "256"))
DATA_DIR = Path(os.getenv("CLOUD_PANEL_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data")))
DB_PATH = DATA_DIR / "cloud_panel.db"
TRASH_DIR_NAME = os.getenv("CLOUD_PANEL_TRASH_DIR", ".cloud-trash").strip("/")
SEARCH_MAX_RESULTS = int(os.getenv("CLOUD_PANEL_SEARCH_MAX_RESULTS", "500"))
SEARCH_MIN_LENGTH = int(os.getenv("CLOUD_PANEL_SEARCH_MIN_LENGTH", "3"))
SEARCH_CACHE_TTL = float(os.getenv("CLOUD_PANEL_SEARCH_CACHE_TTL", "5"))
SEARCH_CACHE_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_SEARCH_CACHE_MAX_ENTRIES", "64"))
TEXT_EDITOR_MAX_BYTES = int(os.getenv("CLOUD_PANEL_TEXT_EDITOR_MAX_BYTES", str(1024 * 1024)))
SHARE_TOKEN_BYTES = int(os.getenv("CLOUD_PANEL_SHARE_TOKEN_BYTES", "24"))
SHARE_DEFAULT_EXPIRY_DAYS = int(os.getenv("CLOUD_PANEL_SHARE_DEFAULT_EXPIRY_DAYS", "7"))
SHARE_MAX_EXPIRY_DAYS = int(os.getenv("CLOUD_PANEL_SHARE_MAX_EXPIRY_DAYS", "30"))
# Password unlock cookie lifetime. Folder downloads can take hours; a 10 minute
# cookie used to break them mid-transfer. 12 h matches the CSRF token lifetime.
SHARE_PASSWORD_COOKIE_SECONDS = int(os.getenv("CLOUD_PANEL_SHARE_PASSWORD_COOKIE_SECONDS", "43200"))

# Background work uses a bounded heavy queue while blocking route work keeps
# Starlette's independent interactive thread pool available.
JOB_HEAVY_WORKERS = int(os.getenv("CLOUD_PANEL_JOB_HEAVY_WORKERS", "2"))
JOB_MAX_QUEUED = int(os.getenv("CLOUD_PANEL_JOB_MAX_QUEUED", "32"))
JOB_MAX_ENTRIES = int(os.getenv("CLOUD_PANEL_JOB_MAX_ENTRIES", "256"))
JOB_STATE_PATH = Path(os.getenv("CLOUD_PANEL_JOB_STATE_PATH", str(DATA_DIR / "jobs-state.json")))
DOWNLOADS_STATE_PATH = Path(
    os.getenv("CLOUD_PANEL_DOWNLOADS_STATE_PATH", str(DATA_DIR / "downloads-state.json"))
)
DOWNLOADS_MAX_ENTRIES = max(1, int(os.getenv("CLOUD_PANEL_DOWNLOADS_MAX_ENTRIES", "100")))

EVENTS_INTERVAL_SECONDS = float(os.getenv("CLOUD_PANEL_EVENTS_INTERVAL_SECONDS", "0.5"))
EVENTS_KEEPALIVE_SECONDS = float(os.getenv("CLOUD_PANEL_EVENTS_KEEPALIVE_SECONDS", "15"))
LIVE_RATE_LIMIT_CALLS = int(os.getenv("CLOUD_PANEL_LIVE_RATE_LIMIT_CALLS", "180"))
LIVE_RATE_LIMIT_SECONDS = int(os.getenv("CLOUD_PANEL_LIVE_RATE_LIMIT_SECONDS", "60"))
LIVE_SECTION_MAX_IDLE = int(os.getenv("CLOUD_PANEL_LIVE_SECTION_MAX_IDLE", "64"))

# Targeted rclone VFS refresh is opt-in. When enabled, the RC endpoint must be
# loopback-only so credentials and refresh controls stay backend-local.
RCLONE_REFRESH_MODE = os.getenv("CLOUD_PANEL_RCLONE_REFRESH_MODE", "off").strip().lower()
RCLONE_RC_URL = os.getenv("CLOUD_PANEL_RCLONE_RC_URL", "http://127.0.0.1:5572").rstrip("/")
RCLONE_RC_USER = os.getenv("CLOUD_PANEL_RCLONE_RC_USER", "").strip()
RCLONE_RC_PASS = os.getenv("CLOUD_PANEL_RCLONE_RC_PASS", "").strip()

# Gofile import: paste a gofile.io link, the server downloads it into a
# staging folder of the mount and hands it to the media organizer.
GOFILE_ENABLED = os.getenv("CLOUD_PANEL_GOFILE_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"}
# Optional Gofile account token. Empty uses a throwaway guest account.
GOFILE_TOKEN = os.getenv("CLOUD_PANEL_GOFILE_TOKEN", "").strip()
# Relative to MOUNT_PATH. Kept outside the qBittorrent tree on purpose.
GOFILE_STAGING_PATH = os.getenv("CLOUD_PANEL_GOFILE_STAGING_PATH", "gofile").strip().strip("/") or "gofile"
# Library root the organizer moves media into (same tree as Torrent Panel).
# Empty falls back to the media folders found at the mount root.
GOFILE_LIBRARY_ROOT = os.getenv("CLOUD_PANEL_GOFILE_LIBRARY_ROOT", "qbittorrent").strip().strip("/")
GOFILE_AUTO_ORGANIZE = os.getenv("CLOUD_PANEL_GOFILE_AUTO_ORGANIZE", "true").strip().lower() in {"1", "true", "yes", "on"}
# Per-file ceiling in bytes (0 = no limit).
GOFILE_MAX_FILE_BYTES = max(0, int(os.getenv("CLOUD_PANEL_GOFILE_MAX_FILE_BYTES", "0")))
# How downloaded bytes reach the remote library:
#   mount  - write into the rclone FUSE mount (uses its VFS cache on the VPS disk)
#   rclone - stream straight to the remote with `rclone rcat` (no VPS disk copy)
GOFILE_UPLOAD_MODE = os.getenv("CLOUD_PANEL_GOFILE_UPLOAD_MODE", "mount").strip().lower()
# In mount mode the whole file must fit in the rclone VFS cache before upload
# starts. Refuse larger files instead of filling the VPS disk (0 = no guard).
GOFILE_MOUNT_MAX_FILE_BYTES = max(
    0, int(os.getenv("CLOUD_PANEL_GOFILE_MOUNT_MAX_FILE_BYTES", str(4 * 1024 * 1024 * 1024)))
)
# rclone streaming upload settings (mode "rclone").
RCLONE_BIN = os.getenv("CLOUD_PANEL_RCLONE_BIN", "rclone").strip() or "rclone"
RCLONE_CONFIG = os.getenv("CLOUD_PANEL_RCLONE_CONFIG", "").strip()
RCLONE_CACHE_DIR = os.getenv("CLOUD_PANEL_RCLONE_CACHE_DIR", "").strip()
# Remote prefix that mirrors MOUNT_PATH, e.g. "ultracc:downloads".
RCLONE_REMOTE = os.getenv("CLOUD_PANEL_RCLONE_REMOTE", "").strip().rstrip("/")
# Direct download streaming: large files under MOUNT_PATH are streamed with a
# dedicated `rclone cat` process (one SSH connection per download) instead of
# reading through the shared FUSE mount. Requires RCLONE_REMOTE.
RCLONE_STREAM_ENABLED = os.getenv("CLOUD_PANEL_RCLONE_STREAM_ENABLED", "true").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
RCLONE_STREAM_MIN_BYTES = max(
    0, int(os.getenv("CLOUD_PANEL_RCLONE_STREAM_MIN_BYTES", str(16 * 1024 * 1024)))
)
RCLONE_STREAM_BUFFER_SIZE = os.getenv("CLOUD_PANEL_RCLONE_STREAM_BUFFER_SIZE", "32M").strip() or "32M"
# Direct HTTP streaming pool: the panel keeps RCLONE_STREAM_STREAMS local
# `rclone serve http` daemons (one persistent SSH connection each) and proxies
# each download as a single ranged request to one daemon, round-robin across
# concurrent downloads. 1 = single rclone cat fallback.
RCLONE_STREAM_STREAMS = max(1, min(8, int(os.getenv("CLOUD_PANEL_RCLONE_STREAM_STREAMS", "8"))))
# Empty values keep rclone's own defaults (32Ki / 64 for the sftp backend).
RCLONE_SFTP_CHUNK_SIZE = os.getenv("CLOUD_PANEL_RCLONE_SFTP_CHUNK_SIZE", "").strip()
RCLONE_SFTP_CONCURRENCY = max(
    0, int(os.getenv("CLOUD_PANEL_RCLONE_SFTP_CONCURRENCY", "0") or "0")
)
# Timeout for short rclone control commands (moveto, deletefile, purge).
RCLONE_CONTROL_TIMEOUT_SECONDS = max(
    1.0, float(os.getenv("CLOUD_PANEL_RCLONE_CONTROL_TIMEOUT_SECONDS", "30"))
)
# Time allowed for rclone to flush after stdin is closed.
RCLONE_FINISH_TIMEOUT_SECONDS = max(
    1.0, float(os.getenv("CLOUD_PANEL_RCLONE_FINISH_TIMEOUT_SECONDS", "600"))
)
# Gofile signs content requests with a short-lived website token
# (sha256 of user-agent, language, account token, 4-hour time slot and a
# secret baked in gofile.io/js/wt.obf.js). Gofile rotates that secret from
# time to time; override it here without touching the code if needed.
GOFILE_WT_SECRET = os.getenv("CLOUD_PANEL_GOFILE_WT_SECRET", "12af056dacea0b").strip()
GOFILE_API_BASE = os.getenv("CLOUD_PANEL_GOFILE_API_BASE", "https://api.gofile.io").rstrip("/")
GOFILE_TIMEOUT_SECONDS = float(os.getenv("CLOUD_PANEL_GOFILE_TIMEOUT_SECONDS", "30"))
GOFILE_CHUNK_SIZE = int(os.getenv("CLOUD_PANEL_GOFILE_CHUNK_SIZE", str(1024 * 1024)))
# Interval between "gofile_speed" log lines (instant and average throughput).
GOFILE_LOG_INTERVAL_SECONDS = max(
    1.0, float(os.getenv("CLOUD_PANEL_GOFILE_LOG_INTERVAL_SECONDS", "5"))
)
# Parallel ranged download (rclone upload mode only): a single Gofile stream
# tops out around 25 MB/s while the VPS link sustains ~45 MB/s. Several HTTP
# Range connections fetch fixed-size blocks concurrently and an ordered
# consumer writes them to rclone; at most `window` blocks (queue chunks) plus
# one in-progress block per stream are held in memory. 1 stream disables it.
GOFILE_PARALLEL_STREAMS = max(1, min(8, int(os.getenv("CLOUD_PANEL_GOFILE_PARALLEL_STREAMS", "4"))))
# 32 MiB blocks: each Range request pays a fixed start-up latency, and 8 MiB
# blocks capped the measured pipeline at ~15 MB/s versus ~28 MB/s at 32 MiB.
GOFILE_PARALLEL_CHUNK_SIZE = max(
    256 * 1024, int(os.getenv("CLOUD_PANEL_GOFILE_PARALLEL_CHUNK_SIZE", str(32 * 1024 * 1024)))
)
GOFILE_PARALLEL_QUEUE_CHUNKS = max(
    1, min(64, int(os.getenv("CLOUD_PANEL_GOFILE_PARALLEL_QUEUE_CHUNKS", "8")))
)
# Files smaller than this keep the single-stream path (Range probe skipped).
GOFILE_PARALLEL_MIN_BYTES = max(
    0, int(os.getenv("CLOUD_PANEL_GOFILE_PARALLEL_MIN_BYTES", str(64 * 1024 * 1024)))
)
# Transient failures (429/5xx, network cuts) while streaming Gofile retry with
# capped exponential backoff instead of aborting a multi-hour import. A shared
# cooldown pauses every parallel worker after a retryable status.
GOFILE_RETRY_MAX_ATTEMPTS = max(
    1, int(os.getenv("CLOUD_PANEL_GOFILE_RETRY_MAX_ATTEMPTS", "20"))
)
GOFILE_RETRY_BACKOFF_SECONDS = max(
    0.0, float(os.getenv("CLOUD_PANEL_GOFILE_RETRY_BACKOFF_SECONDS", "0.5"))
)
GOFILE_RETRY_MAX_BACKOFF_SECONDS = max(
    0.0, float(os.getenv("CLOUD_PANEL_GOFILE_RETRY_MAX_BACKOFF_SECONDS", "30"))
)
GOFILE_RETRY_AFTER_MAX_SECONDS = max(
    1.0, float(os.getenv("CLOUD_PANEL_GOFILE_RETRY_AFTER_MAX_SECONDS", "300"))
)
# Resumable remote-chunk transport (rclone mode): committed chunk objects stay
# on the remote until the whole file is assembled. A failed/interrupted import
# re-downloads only missing chunks. Peak remote space is ~2x the file size
# during assembly (chunks + final .part).
GOFILE_REMOTE_CHUNK_BYTES = max(
    1, int(os.getenv("CLOUD_PANEL_GOFILE_REMOTE_CHUNK_BYTES", str(1024 * 1024 * 1024)))
)
GOFILE_PARTS_PATH = os.getenv("CLOUD_PANEL_GOFILE_PARTS_PATH", "gofile/.partial").strip().strip("/") or "gofile/.partial"
