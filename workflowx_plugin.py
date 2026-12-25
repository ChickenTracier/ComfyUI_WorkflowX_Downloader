"""ComfyUI HTTP routes for WorkflowX downloads."""

import asyncio
from pathlib import Path

from aiohttp import web
import folder_paths
from server import PromptServer

from .workflowx_helpers import TERMINAL_STATUSES, ValidationError, validate_create, validate_refresh
from .workflowx_manager import Aria2Manager

manager = Aria2Manager(folder_paths, PromptServer.instance, Path(__file__).parent)
routes = PromptServer.instance.routes


async def json_body(request):
    try:
        return await request.json()
    except Exception as exc:
        raise ValidationError("body must be valid JSON") from exc


@routes.get("/workflowx/v1/health")
async def health(_request):
    return web.json_response(manager.health())


@routes.get("/workflowx/v1/downloads")
async def downloads(request):
    client_id = request.query.get("client_id")
    if not client_id:
        return web.json_response({"error": "client_id is required"}, status=400)
    return web.json_response([task.public() for task in manager.tasks.values()
                              if task.client_id == client_id and task.status not in TERMINAL_STATUSES])


@routes.post("/workflowx/v1/downloads")
async def create(request):
    try:
        _, extensions = manager.folder_config()
        data = await asyncio.to_thread(validate_create, await json_body(request), extensions)
        task = await manager.create(data)
        return web.json_response(task.public(), status=201)
    except ValidationError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"error": str(exc)}, status=503)


@routes.put("/workflowx/v1/downloads/{task_id}/url")
async def refresh(request):
    task = manager.tasks.get(request.match_info["task_id"])
    if not task:
        return web.json_response({"error": "task not found"}, status=404)
    try:
        url = await asyncio.to_thread(validate_refresh, await json_body(request), task)
        await manager.refresh(task, url)
        return web.json_response(task.public())
    except (ValidationError, ValueError) as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except RuntimeError as exc:
        return web.json_response({"error": str(exc)}, status=503)


@routes.delete("/workflowx/v1/downloads/{task_id}")
async def cancel(request):
    task = manager.tasks.get(request.match_info["task_id"])
    if not task:
        return web.json_response({"error": "task not found"}, status=404)
    await manager.cancel(task)
    return web.json_response(task.public())
