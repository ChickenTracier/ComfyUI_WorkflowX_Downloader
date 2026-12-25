"""WorkflowX downloader custom node (HTTP-only; no ComfyUI nodes)."""

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}
WEB_DIRECTORY = "./web"

try:
    from . import workflowx_plugin  # noqa: F401
except ModuleNotFoundError as exc:
    if exc.name not in {"folder_paths", "server", "aiohttp"}:
        raise
