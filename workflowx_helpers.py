"""Pure validation and serialization helpers for WorkflowX downloads."""

from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
from dataclasses import asdict, dataclass
from pathlib import PurePath
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

VERSION = "0.1.0"
STATUSES = {
    "queued",
    "downloading",
    "waiting_for_url",
    "verifying",
    "installing",
    "completed",
    "cancelling",
    "cancelled",
    "failed",
}
TERMINAL_STATUSES = {"completed", "cancelled", "failed"}
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")
_FAKE_IP_PROXY_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class ValidationError(ValueError):
    pass


def sanitized_basename(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("original_name must be a non-empty string")
    if PurePath(name).name != name or "/" in name or "\\" in name:
        raise ValidationError("original_name must be a basename")
    cleaned = re.sub(r"\s+", " ", _BAD_FILENAME.sub("_", name.strip())).rstrip(" .")
    if not cleaned or cleaned in {".", ".."}:
        raise ValidationError("original_name has no usable characters")
    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    if len(cleaned) > 180:
        suffix = PurePath(cleaned).suffix
        if not suffix or len(suffix) >= 180:
            raise ValidationError("original_name is too long")
        cleaned = cleaned[:180 - len(suffix)].rstrip(" .") + suffix
    return cleaned


def expected_install_name(file_id: int, original_name: str) -> str:
    return f"{file_id}-{sanitized_basename(original_name)}"


def validate_url(url: Any, resolver=socket.getaddrinfo) -> str:
    if not isinstance(url, str) or len(url) > 8192:
        raise ValidationError("url must be a string of at most 8192 characters")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValidationError("url must be HTTPS and must not contain credentials")
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise ValidationError("url has an invalid port") from exc
    try:
        addresses = {item[4][0].split("%", 1)[0] for item in resolver(parsed.hostname, port, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise ValidationError("url hostname could not be resolved") from exc
    if not addresses:
        raise ValidationError("url hostname could not be resolved")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global and ip not in _FAKE_IP_PROXY_NETWORK:
            raise ValidationError("url hostname resolves to a non-public address")
    return url


def redact_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.netloc:
            return "<redacted>"
        host = parsed.hostname or ""
        netloc = f"{host}:{parsed.port}" if parsed.port else host
        return urlunsplit(SplitResult(parsed.scheme, netloc, "/<redacted>", "", ""))
    except (TypeError, ValueError):
        return "<redacted>"


def validate_create(data: Any, folder_extensions: dict[str, set[str]], resolver=socket.getaddrinfo) -> dict[str, Any]:
    required = {
        "url", "model_id", "version_id", "file_id", "original_name", "install_name",
        "folder_key", "size_bytes", "sha256", "client_id",
    }
    if not isinstance(data, dict) or set(data) != required:
        missing = sorted(required - set(data if isinstance(data, dict) else ()))
        extra = sorted(set(data if isinstance(data, dict) else ()) - required)
        raise ValidationError(f"body fields invalid (missing={missing}, extra={extra})")
    for key in ("model_id", "version_id", "file_id", "size_bytes"):
        if isinstance(data[key], bool) or not isinstance(data[key], int) or data[key] <= 0:
            raise ValidationError(f"{key} must be a positive integer")
    for key in ("original_name", "install_name", "folder_key", "client_id"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise ValidationError(f"{key} must be a non-empty string")
    if len(data["client_id"]) > 128:
        raise ValidationError("client_id is too long")
    expected = expected_install_name(data["file_id"], data["original_name"])
    if data["install_name"] != expected:
        raise ValidationError(f"install_name must be {expected!r}")
    extensions = folder_extensions.get(data["folder_key"])
    if extensions is None:
        raise ValidationError("unknown folder_key")
    suffix = PurePath(expected).suffix.lower()
    normalized = {ext.lower() if ext.startswith(".") else "." + ext.lower() for ext in extensions}
    if not suffix or suffix not in normalized:
        raise ValidationError("file extension is not allowed for folder_key")
    if not isinstance(data["sha256"], str) or not _SHA256.fullmatch(data["sha256"]):
        raise ValidationError("sha256 must contain 64 hexadecimal characters")
    result = dict(data)
    result["url"] = validate_url(data["url"], resolver)
    result["sha256"] = data["sha256"].lower()
    return result


def validate_refresh(data: Any, task: "Task", resolver=socket.getaddrinfo) -> str:
    required = {"url", "model_id", "version_id", "file_id", "sha256"}
    if not isinstance(data, dict) or set(data) != required:
        raise ValidationError("refresh body fields invalid")
    if any(data[key] != getattr(task, key) for key in ("model_id", "version_id", "file_id")):
        raise ValidationError("download identity does not match")
    if not isinstance(data["sha256"], str) or data["sha256"].lower() != task.sha256:
        raise ValidationError("download identity does not match")
    return validate_url(data["url"], resolver)


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass
class Task:
    task_id: str
    model_id: int
    version_id: int
    file_id: int
    original_name: str
    install_name: str
    folder_key: str
    size_bytes: int
    sha256: str
    client_id: str
    status: str = "queued"
    completed_bytes: int = 0
    speed_bytes: int = 0
    error: str | None = None
    gid: str | None = None

    def public(self) -> dict[str, Any]:
        value = asdict(self)
        value.pop("gid")
        return value
