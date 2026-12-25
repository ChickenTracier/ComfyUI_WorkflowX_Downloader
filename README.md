# ComfyUI WorkflowX Downloader

HTTP-only ComfyUI custom-node plugin that downloads model files through a managed, loopback-only aria2 JSON-RPC process. Signed URLs are held only in memory and are never returned by the API or written to logs/manifests.

## Install

Place this repository in `ComfyUI/custom_nodes/ComfyUI_WorkflowX_Downloader`.

aria2 1.37.0 is bundled for Windows x64 and Linux x64:

- Windows x64: `bin/windows-x64/aria2c.exe`
- Linux x64: `bin/linux-x64/aria2c`
- Other platforms: set `WORKFLOWX_ARIA2_PATH` to an aria2c executable.

Checksums, sources, build information, and licenses are recorded in `THIRD_PARTY_NOTICES.md`, `COPYING`, and `LICENSE.OpenSSL`. `GET /workflowx/v1/health` reports whether the selected binary is available.

## API

- `GET /workflowx/v1/health`
- `GET /workflowx/v1/downloads?client_id=...`
- `POST /workflowx/v1/downloads`
- `PUT /workflowx/v1/downloads/{task_id}/url`
- `DELETE /workflowx/v1/downloads/{task_id}`

The POST body must contain exactly `url`, `model_id`, `version_id`, `file_id`, `original_name`, `install_name`, `folder_key`, `size_bytes`, `sha256`, and `client_id`. IDs and size must be positive integers. `install_name` must be `<file_id>-<sanitized original basename>`; the original extension is retained exactly once. URLs must use HTTPS and resolve only to public IP addresses. Folder keys and extensions come from ComfyUI's `folder_paths.folder_names_and_paths`.

Progress is sent through ComfyUI as `workflowx.download`, scoped with `sid=client_id`. Downloads use `.workflowx-downloads` below the first configured root for the requested folder key and are atomically moved into that root after checksum and size verification. Redirects are disabled so a validated public URL cannot redirect aria2 toward a private service.

Run tests with:

```text
python -m unittest discover
```
