"""aria2 process and in-memory download task management."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import socket
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout

from .workflowx_helpers import TERMINAL_STATUSES, VERSION, Task, file_sha256, redact_url

LOG = logging.getLogger("workflowx_downloader")


class Aria2Manager:
    def __init__(self, folder_paths_module: Any, prompt_server: Any, plugin_dir: Path):
        self.folder_paths = folder_paths_module
        self.prompt_server = prompt_server
        self.plugin_dir = plugin_dir
        self.tasks: dict[str, Task] = {}
        self.urls: dict[str, str] = {}
        self.process: subprocess.Popen | None = None
        self.port: int | None = None
        self.secret: str | None = None
        self.session: ClientSession | None = None
        self.pollers: dict[str, asyncio.Task] = {}
        self.start_lock = asyncio.Lock()
        self.install_lock = asyncio.Lock()

    def binary_path(self) -> Path | None:
        configured = os.environ.get("WORKFLOWX_ARIA2_PATH")
        if configured:
            path = Path(configured).expanduser()
        elif sys.platform == "win32":
            path = self.plugin_dir / "bin" / "windows-x64" / "aria2c.exe"
        elif sys.platform.startswith("linux"):
            path = self.plugin_dir / "bin" / "linux-x64" / "aria2c"
        else:
            return None
        if path.is_file() and sys.platform.startswith("linux") and not configured:
            try:
                path.chmod(path.stat().st_mode | stat.S_IXUSR)
            except OSError:
                pass
        return path.resolve() if path.is_file() and os.access(path, os.X_OK) else None

    def folder_config(self) -> tuple[dict[str, list[Path]], dict[str, set[str]]]:
        roots: dict[str, list[Path]] = {}
        extensions: dict[str, set[str]] = {}
        for key, value in getattr(self.folder_paths, "folder_names_and_paths", {}).items():
            if not isinstance(value, tuple) or len(value) < 2:
                continue
            paths, allowed = value[:2]
            paths = [Path(path).resolve() for path in paths]
            if paths and allowed:
                roots[key] = paths
                extensions[key] = set(allowed)
        return roots, extensions

    def health(self) -> dict[str, Any]:
        roots, _ = self.folder_config()
        binary = self.binary_path()
        return {
            "plugin": "ComfyUI_WorkflowX_Downloader",
            "version": VERSION,
            "aria2": {
                "available": binary is not None,
                "running": self.process is not None and self.process.poll() is None,
                "source": "WORKFLOWX_ARIA2_PATH" if os.environ.get("WORKFLOWX_ARIA2_PATH") else "bundled",
            },
            "folder_keys": sorted(roots),
        }

    async def ensure_started(self) -> None:
        async with self.start_lock:
            if self.process is not None and self.process.poll() is None:
                return
            binary = self.binary_path()
            if binary is None:
                raise RuntimeError("aria2c is unavailable; see the plugin README")
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                self.port = sock.getsockname()[1]
            self.secret = secrets.token_urlsafe(32)
            self.process = subprocess.Popen(
                [str(binary), "--enable-rpc=true", "--rpc-listen-all=false", f"--rpc-listen-port={self.port}",
                 f"--rpc-secret={self.secret}", "--rpc-allow-origin-all=false", "--file-allocation=none",
                 "--console-log-level=warn", "--summary-interval=0", f"--stop-with-process={os.getpid()}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                cwd=str(self.plugin_dir), shell=False,
            )
            self.session = ClientSession(timeout=ClientTimeout(total=10))
            for _ in range(30):
                if self.process.poll() is not None:
                    break
                try:
                    await self.rpc("aria2.getVersion")
                    LOG.info("aria2c started on loopback port %s", self.port)
                    return
                except Exception:
                    await asyncio.sleep(0.1)
            await self.stop()
            raise RuntimeError("aria2c failed to start")

    async def rpc(self, method: str, *params: Any) -> Any:
        if not self.session or not self.port or not self.secret:
            raise RuntimeError("aria2c is not running")
        body = {"jsonrpc": "2.0", "id": "workflowx", "method": method,
                "params": [f"token:{self.secret}", *params]}
        async with self.session.post(f"http://127.0.0.1:{self.port}/jsonrpc", json=body) as response:
            result = await response.json()
        if "error" in result:
            raise RuntimeError(str(result["error"].get("message", "aria2 RPC error")))
        return result.get("result")

    async def create(self, data: dict[str, Any]) -> Task:
        await self.ensure_started()
        task = Task(task_id=uuid.uuid4().hex, **{key: value for key, value in data.items() if key != "url"})
        self.tasks[task.task_id] = task
        self.urls[task.task_id] = data["url"]
        LOG.info("creating task %s for file %s from %s", task.task_id, task.file_id, redact_url(data["url"]))
        try:
            await self._start_download(task)
        except Exception:
            self.tasks.pop(task.task_id, None)
            self.urls.pop(task.task_id, None)
            raise
        return task

    async def _start_download(self, task: Task) -> None:
        roots, _ = self.folder_config()
        temp_root = roots[task.folder_key][0] / ".workflowx-downloads"
        temp_root.mkdir(parents=True, exist_ok=True)
        part = temp_root / f"{task.task_id}.part"
        task.status = "queued"
        task.error = None
        task.gid = await self.rpc("aria2.addUri", [self.urls[task.task_id]], {
            "dir": str(temp_root), "out": part.name, "checksum": f"sha-256={task.sha256}",
            "allow-overwrite": "true", "auto-file-renaming": "false", "continue": "true",
            "max-tries": "3", "retry-wait": "2", "max-redirect": "0",
        })
        self._emit(task)
        self.pollers[task.task_id] = asyncio.create_task(self._poll(task))

    async def _poll(self, task: Task) -> None:
        try:
            while task.status not in TERMINAL_STATUSES:
                result = await self.rpc("aria2.tellStatus", task.gid,
                                        ["status", "completedLength", "downloadSpeed", "errorCode", "errorMessage"])
                task.completed_bytes = int(result.get("completedLength", 0))
                task.speed_bytes = int(result.get("downloadSpeed", 0))
                status = result["status"]
                if status in {"active", "waiting", "paused"}:
                    task.status = "downloading" if status == "active" else "queued"
                elif status == "complete":
                    await self._install(task)
                    return
                elif status in {"error", "removed"}:
                    if task.status == "cancelling" or status == "removed":
                        await self._finish_cancel(task)
                    elif result.get("errorCode") == "22":
                        task.status = "waiting_for_url"
                        task.error = "download authorization failed; refresh the signed URL"
                        self.urls.pop(task.task_id, None)
                    else:
                        task.status = "failed"
                        task.error = result.get("errorMessage") or "aria2 download failed"
                    self._emit(task)
                    return
                self._emit(task)
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            task.status = "failed"
            task.error = str(exc)
            LOG.exception("task %s polling failed", task.task_id)
            self._emit(task)
        finally:
            if task.status in TERMINAL_STATUSES:
                self.urls.pop(task.task_id, None)

    async def _install(self, task: Task) -> None:
        roots, _ = self.folder_config()
        temp_root = roots[task.folder_key][0] / ".workflowx-downloads"
        source = temp_root / f"{task.task_id}.part"
        target_root = roots[task.folder_key][0]
        target = (target_root / task.install_name).resolve()
        if target.parent != target_root.resolve():
            raise RuntimeError("install target escapes configured folder")
        task.status = "verifying"
        self._emit(task)
        if source.stat().st_size != task.size_bytes:
            raise RuntimeError("downloaded size does not match expected size")
        if await asyncio.to_thread(file_sha256, str(source)) != task.sha256:
            raise RuntimeError("downloaded checksum does not match expected checksum")
        async with self.install_lock:
            task.status = "installing"
            self._emit(task)
            target_root.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.stat().st_size != task.size_bytes or await self._known_sha(target) != task.sha256:
                    raise RuntimeError("install target already exists with different content")
                source.unlink(missing_ok=True)
            else:
                os.replace(source, target)
            self._cache_sha(target, task.sha256)
        task.completed_bytes = task.size_bytes
        task.speed_bytes = 0
        task.status = "completed"
        self._emit(task)
        self.tasks.pop(task.task_id, None)

    def _manifest_path(self, target: Path) -> Path:
        return target.parent / ".workflowx-installed.json"

    def _read_manifest(self, target: Path) -> dict[str, Any]:
        try:
            with self._manifest_path(target).open("r", encoding="utf-8") as handle:
                value = json.load(handle)
                return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    async def _known_sha(self, target: Path) -> str:
        stat = target.stat()
        cached = self._read_manifest(target).get(target.name, {})
        if cached.get("size") == stat.st_size and cached.get("mtime_ns") == stat.st_mtime_ns:
            return cached.get("sha256", "")
        digest = await asyncio.to_thread(file_sha256, str(target))
        self._cache_sha(target, digest)
        return digest

    def _cache_sha(self, target: Path, digest: str) -> None:
        manifest_path = self._manifest_path(target)
        manifest = self._read_manifest(target)
        stat = target.stat()
        manifest[target.name] = {"sha256": digest, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        temporary = manifest_path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(manifest, handle, separators=(",", ":"), sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, manifest_path)

    async def refresh(self, task: Task, url: str) -> None:
        if task.status != "waiting_for_url":
            raise ValueError("task is not waiting for a URL refresh")
        self.urls[task.task_id] = url
        LOG.info("refreshing task %s from %s", task.task_id, redact_url(url))
        await self._start_download(task)

    async def cancel(self, task: Task) -> None:
        if task.status in {"completed", "cancelled"}:
            self.tasks.pop(task.task_id, None)
            return
        if task.status == "failed":
            await self._finish_cancel(task)
            return
        task.status = "cancelling"
        LOG.info("cancelling task %s", task.task_id)
        self._emit(task)
        if task.gid:
            try:
                await self.rpc("aria2.forceRemove", task.gid)
            except Exception:
                pass
        poller = self.pollers.pop(task.task_id, None)
        if poller and poller is not asyncio.current_task():
            poller.cancel()
        await self._finish_cancel(task)

    async def _finish_cancel(self, task: Task) -> None:
        roots, _ = self.folder_config()
        temp_root = roots[task.folder_key][0] / ".workflowx-downloads"
        for suffix in (".part", ".part.aria2"):
            (temp_root / f"{task.task_id}{suffix}").unlink(missing_ok=True)
        task.status = "cancelled"
        task.speed_bytes = 0
        self.urls.pop(task.task_id, None)
        self._emit(task)
        self.tasks.pop(task.task_id, None)

    def _emit(self, task: Task) -> None:
        self.prompt_server.send_sync("workflowx.download", task.public(), sid=task.client_id)

    async def stop(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = None
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 3)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None
