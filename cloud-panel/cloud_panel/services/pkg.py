"""Readable PlayStation package (.pkg) header metadata for public share pages.

Only a handful of small reads are issued on the file: the CNT/FIH header,
the entry table, the name table and the embedded ``param.sfo`` (PS4) or
``param.json`` (PS5). A 100 GB package is never read in full and its content
is not decrypted: retail/encrypted PS5 containers simply yield no metadata.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import struct
import threading
from collections import OrderedDict
from typing import Any, BinaryIO

CNT_MAGIC = b"\x7fCNT"
FIH_MAGIC = b"\x7fFIH"
LIH_MAGIC = b"\x7fLIH"
# PS3 packages use another container and are out of scope.
_SUPPORTED_EXTENSION = ".pkg"

logger = logging.getLogger("cloud_panel.services.pkg")

# How long a share page waits for the header of an already-cached-miss file
# before rendering without it. Slow FUSE reads keep running in the background.
DEFAULT_WAIT_SECONDS = 1.0

_MAX_ENTRIES = 4096
_MAX_NAME_TABLE_BYTES = 64 * 1024
_MAX_SFO_BYTES = 64 * 1024
_MAX_PARAM_JSON_BYTES = 128 * 1024
_MAX_ENTRY_NAME = 256
_MAX_CACHE_ENTRIES = 64

_ENTRY_NAME_TABLE_ID = 512
_ENTRY_PARAM_SFO_ID = 0x1000
_ENTRY_PARAM_JSON_ID = 0x2000

_REGION_NAMES = {"EP": "Europe", "UP": "Amériques", "JP": "Japon", "HP": "Asie"}
_PS4_CATEGORY_LABELS = {
    "gd": "Jeu de base",
    "gp": "Mise à jour",
    "ac": "DLC",
    "la": "Licence",
    "al": "Contenu additionnel",
}

_CacheKey = tuple[str, int, int]
_cache: "OrderedDict[_CacheKey, dict[str, Any] | None]" = OrderedDict()
_cache_lock = threading.Lock()

# At most one background reader: a stalled rclone/FUSE read (for example while
# a freshly uploaded package is still being flushed) must never pile up
# threads or delay the public download page.
_pending: dict[_CacheKey, threading.Event] = {}
_pending_lock = threading.Lock()
_worker_queue: "queue.Queue[tuple[_CacheKey, str]]" = queue.Queue(maxsize=128)
_worker_lock = threading.Lock()
_worker_started = False


def _u32be(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _u64be(data: bytes, offset: int) -> int:
    return struct.unpack_from(">Q", data, offset)[0]


def _u64le(data: bytes, offset: int) -> int:
    return struct.unpack_from("<Q", data, offset)[0]


def format_fw32(value: object) -> str:
    """PS4 firmware/SDK integer (0x05050000) -> '5.05'."""
    if value in (None, ""):
        return ""
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(value)
    if number == 0:
        return ""
    if not (0x01000000 <= number <= 0xFFFFFFFF):
        return str(value)
    high, low = (number >> 24) & 0xFF, (number >> 16) & 0xFF
    if any(nibble > 9 for nibble in (high >> 4, high & 0xF, low >> 4, low & 0xF)):
        return ""
    major = f"{high:02X}".lstrip("0") or "0"
    return f"{major}.{low:02X}"


def format_fw(value: object) -> str:
    """PS5 firmware/SDK value (0x0250000000000000) -> '2.50'."""
    if value in (None, "", 0):
        return ""
    try:
        number = int(value, 0) if isinstance(value, str) else int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return str(value)
    top = (number >> 48) & 0xFFFF
    if not top:
        return format_fw32(number)
    return f"{(top >> 8) & 0xFF:X}.{top & 0xFF:02X}"


def _region_from_content_id(content_id: str) -> str:
    prefix = (content_id or "").split("-")[0][:2].upper()
    return _REGION_NAMES.get(prefix, prefix)


def _title_id_from_content_id(content_id: str) -> str:
    try:
        return (content_id or "").split("-")[1].split("_")[0].strip().upper()
    except IndexError:
        return ""


def _parse_sfo(data: bytes) -> dict[str, Any]:
    """Parse a PSF/param.sfo file (little-endian)."""
    if len(data) < 20 or data[:4] != b"\x00PSF":
        return {}
    try:
        _version, key_offset, data_offset, count = struct.unpack_from("<4I", data, 4)
        if count > 512:
            return {}
        result: dict[str, Any] = {}
        for index in range(count):
            entry_offset = 20 + index * 16
            if entry_offset + 16 > len(data):
                break
            key_rel, fmt, data_len, data_max, value_rel = struct.unpack_from("<HHIII", data, entry_offset)
            key_start = key_offset + key_rel
            if key_start < 0 or key_start >= len(data):
                continue
            key_end = data.find(b"\x00", key_start, min(len(data), key_start + 256))
            if key_end < 0:
                continue
            key = data[key_start:key_end].decode("utf-8", errors="replace")
            value_start = data_offset + value_rel
            if value_start < 0 or value_start >= len(data):
                continue
            if fmt == 0x0204:
                end = data.find(b"\x00", value_start, min(len(data), value_start + data_max))
                if end < 0:
                    end = min(len(data), value_start + data_len)
                result[key] = data[value_start:end].decode("utf-8", errors="replace")
            elif fmt == 0x0404:
                if value_start + 4 <= len(data):
                    result[key] = struct.unpack_from("<I", data, value_start)[0]
            else:
                result[key] = data[value_start:value_start + data_len].hex(" ")
        return result
    except struct.error:
        return {}


def _parse_cnmt_entries(
    fh: BinaryIO,
    base: int,
    entry_count: int,
    table_offset: int,
    file_size: int,
) -> list[dict[str, Any]]:
    if entry_count <= 0 or entry_count > _MAX_ENTRIES:
        return []
    if table_offset <= 0 or table_offset >= file_size:
        return []
    count = min(entry_count, _MAX_ENTRIES)
    start = base + table_offset
    available = max(0, file_size - start)
    raw = _read_at(fh, start, min(count * 32, available))
    entries: list[dict[str, Any]] = []
    for index in range(count):
        chunk = raw[index * 32:(index + 1) * 32]
        if len(chunk) < 32:
            break
        values = struct.unpack(">8I", chunk)
        entries.append({
            "id": values[0],
            "name_off": values[1],
            "off": values[4],
            "size": values[5],
        })
    return entries


def _read_at(fh: BinaryIO, offset: int, size: int) -> bytes:
    if offset < 0 or size <= 0:
        return b""
    fh.seek(offset)
    return fh.read(size)


def _requested_name(nt: bytes, offset: int) -> str:
    if not nt or offset < 0 or offset >= len(nt):
        return ""
    end = nt.find(b"\x00", offset, min(len(nt), offset + _MAX_ENTRY_NAME))
    if end < 0:
        end = min(len(nt), offset + _MAX_ENTRY_NAME)
    return nt[offset:end].decode("ascii", errors="replace")


def _load_name_table(
    fh: BinaryIO,
    base: int,
    entries: list[dict[str, Any]],
    file_size: int,
) -> bytes:
    table_entry = next((entry for entry in entries if entry["id"] == _ENTRY_NAME_TABLE_ID), None)
    if table_entry is None:
        return b""
    size = min(int(table_entry["size"]), _MAX_NAME_TABLE_BYTES)
    start = base + int(table_entry["off"])
    if size <= 0 or start < 0 or start >= file_size:
        return b""
    return _read_at(fh, start, min(size, file_size - start))


def _find_entry(entries: list[dict[str, Any]], entry_id: int, name: str, nt: bytes) -> dict[str, Any] | None:
    for entry in entries:
        if entry["id"] == entry_id or _requested_name(nt, int(entry["name_off"])) == name:
            return entry
    return None


def _read_entry(
    fh: BinaryIO,
    base: int,
    entry: dict[str, Any] | None,
    file_size: int,
    max_bytes: int,
) -> bytes:
    if entry is None:
        return b""
    size = int(entry["size"])
    if size <= 0 or size > max_bytes:
        return b""
    start = base + int(entry["off"])
    if start < 0 or start >= file_size:
        return b""
    return _read_at(fh, start, min(size, file_size - start))


def _clean_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return value.replace("\x00", "").strip()


def _package_label(pkg_type: int) -> str:
    return "OFC (officiel)" if pkg_type & 0x80000000 else "FPKG (fake)"


def _rows_from_sfo(sfo: dict[str, Any], header_content_id: str) -> dict[str, Any]:
    def sfo_text(key: str) -> str:
        return _clean_text(sfo.get(key))

    content_id = sfo_text("CONTENT_ID") or header_content_id
    title_id = sfo_text("TITLE_ID") or _title_id_from_content_id(content_id)
    category = sfo_text("CATEGORY").lower()
    version = sfo_text("VERSION")
    app_version = sfo_text("APP_VER")
    base_version = ""
    if category == "gp" and app_version:
        version, base_version = app_version, sfo_text("VERSION")
    rows: list[tuple[str, str]] = []
    if title_id:
        rows.append(("Title ID", title_id))
    if content_id:
        rows.append(("Content ID", content_id))
    region = _region_from_content_id(content_id)
    if region:
        rows.append(("Région", region))
    if category:
        rows.append(("Type", _PS4_CATEGORY_LABELS.get(category, category.upper())))
    if version:
        rows.append(("Version", version))
    if base_version:
        rows.append(("Version de base", base_version))
    system = format_fw32(sfo.get("SYSTEM_VER"))
    if system:
        rows.append(("Système min.", system))
    sdk = format_fw32(sfo.get("SDK_VER") if isinstance(sfo.get("SDK_VER"), int) else None)
    if not sdk:
        match = re.search(r"sdk_ver\s*=\s*([0-9A-Fa-f]+)", str(sfo.get("PUBTOOLINFO") or ""))
        if match:
            try:
                sdk = format_fw32(int(match.group(1), 16))
            except ValueError:
                sdk = ""
    if sdk:
        rows.append(("SDK", sdk))
    return {
        "platform": "PS4",
        "title": sfo_text("TITLE") or sfo_text("TITLE_02"),
        "content_id": content_id,
        "title_id": title_id,
        "rows": rows,
    }


def _localized_title(meta: dict[str, Any]) -> str:
    localized = meta.get("localizedParameters")
    if not isinstance(localized, dict):
        return ""
    languages = localized.get("defaultLanguage")
    order: list[str] = []
    if isinstance(languages, str) and languages:
        order.append(languages)
    order.extend(key for key in localized if isinstance(localized.get(key), dict) and key not in order)
    for language in order:
        entry = localized.get(language)
        if isinstance(entry, dict):
            title = _clean_text(entry.get("titleName"))
            if title:
                return title
    return ""


def _rows_from_param_json(meta: dict[str, Any], header_content_id: str) -> dict[str, Any]:
    content_id = _clean_text(meta.get("contentId")) or header_content_id
    title_id = _clean_text(meta.get("titleId")) or _title_id_from_content_id(content_id)
    rows: list[tuple[str, str]] = []
    if title_id:
        rows.append(("Title ID", title_id))
    if content_id:
        rows.append(("Content ID", content_id))
    region = _region_from_content_id(content_id)
    if region:
        rows.append(("Région", region))
    version = _clean_text(meta.get("contentVersion"))
    if version:
        rows.append(("Version", version))
    system = format_fw(meta.get("requiredSystemSoftwareVersion"))
    if system:
        rows.append(("Système min.", system))
    sdk = format_fw(meta.get("sdkVersion"))
    if sdk:
        rows.append(("SDK", sdk))
    drm = _clean_text(meta.get("applicationDrmType"))
    if drm:
        rows.append(("DRM", drm[:1].upper() + drm[1:]))
    return {
        "platform": "",
        "title": _localized_title(meta),
        "content_id": content_id,
        "title_id": title_id,
        "rows": rows,
    }


def _parse_cnt_container(
    fh: BinaryIO,
    *,
    base: int,
    file_size: int,
    platform: str,
    package: str,
) -> dict[str, Any] | None:
    header = _read_at(fh, base, 0x70)
    if len(header) < 0x70 or header[:4] != CNT_MAGIC:
        return None
    entry_count = _u32be(header, 0x10)
    table_offset = _u32be(header, 0x18)
    content_id = header[0x40:0x70].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    entries = _parse_cnmt_entries(fh, base, entry_count, table_offset, file_size)
    nt = _load_name_table(fh, base, entries, file_size)
    result: dict[str, Any] | None = None
    sfo_entry = _find_entry(entries, _ENTRY_PARAM_SFO_ID, "param.sfo", nt)
    sfo_raw = _read_entry(fh, base, sfo_entry, file_size, _MAX_SFO_BYTES)
    sfo = _parse_sfo(sfo_raw) if sfo_raw else {}
    if sfo:
        result = _rows_from_sfo(sfo, content_id)
    if result is None:
        json_entry = _find_entry(entries, _ENTRY_PARAM_JSON_ID, "param.json", nt)
        json_raw = _read_entry(fh, base, json_entry, file_size, _MAX_PARAM_JSON_BYTES)
        if json_raw:
            try:
                meta = json.loads(json_raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                meta = None
            if isinstance(meta, dict):
                result = _rows_from_param_json(meta, content_id)
                if not result["platform"]:
                    result["platform"] = platform or "PlayStation"
    if result is None:
        # Header-only fallback: at least the platform and the content id.
        rows: list[tuple[str, str]] = []
        if content_id:
            rows.append(("Content ID", content_id))
        if not rows:
            return None
        result = {
            "platform": platform,
            "title": "",
            "content_id": content_id,
            "title_id": _title_id_from_content_id(content_id),
            "rows": rows,
        }
    if not result["platform"]:
        result["platform"] = platform or "PlayStation"
    result["package"] = package
    return result


def _parse_pkg(fh: BinaryIO, file_size: int) -> dict[str, Any] | None:
    if file_size < 0x70:
        return None
    prefix = _read_at(fh, 0, 0x60)
    if len(prefix) < 4:
        return None
    magic = prefix[:4]
    if magic == CNT_MAGIC:
        pkg_type = _u32be(prefix, 0x04) if len(prefix) >= 8 else 0
        return _parse_cnt_container(
            fh,
            base=0,
            file_size=file_size,
            platform="",
            package=_package_label(pkg_type),
        )
    if magic in (FIH_MAGIC, LIH_MAGIC):
        if len(prefix) < 0x60:
            return None
        signed = prefix[5]
        embedded = _u64le(prefix, 0x58 if magic == FIH_MAGIC else 0x30)
        if embedded <= 0 or embedded + 0x70 > file_size:
            return None
        if magic == LIH_MAGIC:
            package = "Backport (LIH)"
        else:
            package = "OFC (officiel)" if signed == 0x80 else "FPKG (fake)"
        result = _parse_cnt_container(
            fh,
            base=embedded,
            file_size=file_size,
            platform="PS5",
            package=package,
        )
        if result is not None:
            return result
        # Encrypted retail container: only the wrapper header is readable.
        return {
            "platform": "PS5",
            "title": "",
            "content_id": "",
            "title_id": "",
            "rows": [("Paquet", "Retail (chiffré)")],
            "package": "Retail (chiffré)",
        }
    return None


def _metadata_is_useful(metadata: dict[str, Any] | None) -> bool:
    if not metadata:
        return False
    rows = metadata.get("rows") or []
    return bool(rows or metadata.get("title"))


def _cache_key(path: str, stat: os.stat_result) -> _CacheKey:
    # abspath/normpath avoid any extra FUSE lookup (realpath stats every part).
    return (os.path.abspath(os.path.normpath(path)), int(stat.st_size), int(stat.st_mtime_ns))


def _cache_lookup(key: _CacheKey) -> tuple[bool, dict[str, Any] | None]:
    with _cache_lock:
        if key not in _cache:
            return False, None
        _cache.move_to_end(key)
        cached = _cache[key]
        return True, (dict(cached) if cached else None)


def _cache_store(key: _CacheKey, metadata: dict[str, Any] | None) -> None:
    with _cache_lock:
        _cache[key] = dict(metadata) if metadata else None
        _cache.move_to_end(key)
        while len(_cache) > _MAX_CACHE_ENTRIES:
            _cache.popitem(last=False)


def _parse_and_cache(key: _CacheKey, path: str) -> None:
    metadata: dict[str, Any] | None = None
    transient_error = False
    try:
        with open(path, "rb") as fh:
            metadata = _parse_pkg(fh, int(key[1]))
    except (OSError, ValueError, struct.error):
        # Storage hiccup: do not remember the failure, a later page view retries.
        transient_error = True
    except Exception:
        logger.exception("pkg header parse failed")
        transient_error = True
    if not _metadata_is_useful(metadata):
        metadata = None
    if not transient_error:
        _cache_store(key, metadata)


def _worker_loop() -> None:
    while True:
        key, path = _worker_queue.get()
        try:
            _parse_and_cache(key, path)
        finally:
            with _pending_lock:
                event = _pending.pop(key, None)
            if event is not None:
                event.set()
            _worker_queue.task_done()


def _ensure_worker() -> None:
    global _worker_started
    if _worker_started:
        return
    with _worker_lock:
        if _worker_started:
            return
        threading.Thread(target=_worker_loop, name="cloud-pkg-metadata", daemon=True).start()
        _worker_started = True


def read_pkg_metadata(path: str) -> dict[str, Any] | None:
    """Parse ``path`` synchronously and cache the result per size/mtime."""
    if not str(path or "").lower().endswith(_SUPPORTED_EXTENSION):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = _cache_key(path, stat)
    found, cached = _cache_lookup(key)
    if found:
        return cached
    metadata: dict[str, Any] | None
    try:
        with open(path, "rb") as fh:
            metadata = _parse_pkg(fh, int(stat.st_size))
    except (OSError, ValueError, struct.error):
        return None
    if not _metadata_is_useful(metadata):
        metadata = None
    _cache_store(key, metadata)
    return dict(metadata) if metadata else None


def get_pkg_metadata(path: str, *, wait_seconds: float = DEFAULT_WAIT_SECONDS) -> dict[str, Any] | None:
    """Return PKG metadata without ever letting a stalled FUSE read block the page.

    A cache miss schedules the parse on a single background worker and waits
    at most ``wait_seconds``. If the read is still in flight (or stuck), None
    is returned; the next request gets the cached result once it completes.
    """
    if not str(path or "").lower().endswith(_SUPPORTED_EXTENSION):
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = _cache_key(path, stat)
    found, cached = _cache_lookup(key)
    if found:
        return cached
    _ensure_worker()
    with _pending_lock:
        event = _pending.get(key)
        if event is None:
            event = threading.Event()
            _pending[key] = event
            try:
                _worker_queue.put_nowait((key, path))
            except queue.Full:
                _pending.pop(key, None)
                return None
    if wait_seconds > 0:
        event.wait(wait_seconds)
    found, cached = _cache_lookup(key)
    return cached if found else None


def clear_pkg_cache() -> None:
    with _cache_lock:
        _cache.clear()
