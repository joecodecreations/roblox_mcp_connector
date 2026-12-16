---
name: roblox-studio
description: >
  Connect to and control the live Roblox Studio session on this PC via the
  persistent MCP bridge. Use when the user mentions Roblox, Roblox Studio,
  game design, Luau, MCP Studio, playtest, or asks to change the
  open place. Use when the user runs /roblox-studio.
user-invocable: true
argument-hint: start | status | payload | edit the open place
---

# Roblox Studio control

Control the **open Roblox Studio place** through a local bridge. This Grok session often cannot see native `Roblox_Studio` MCP tools — use the bridge. Do not wait for `/mcps`.

**When you change the bridge, payload schema, ops, ports, or paths, update THIS skill in the same turn.**

Install the connector from https://github.com/joecodecreations/roblox_mcp_connector. `<BRIDGE>` below is the folder you cloned it into (for example `~/roblox_mcp_connector`). Replace it with the real path when you install this skill.

## Paths

| What | Where |
|------|--------|
| Bridge | `<BRIDGE>/bridge.py` |
| HTTP API | `http://127.0.0.1:18765` |
| Studio websocket | `ws://127.0.0.1:13469` |
| Official launcher (macOS) | `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP` |
| Official launcher (Windows) | `%LOCALAPPDATA%\Roblox\mcp.bat` |
| Grok MCP config | `~/.grok/config.toml` `[mcp_servers.Roblox_Studio]` |
| Compat MCP config | `~/.mcp.json` / `<BRIDGE>/examples/mcp.macos.json` / `mcp.windows.json` |
| Payloads | `<BRIDGE>/payload.json` or any JSON file |
| Scene Luau | `<BRIDGE>/scenes/` |
| Logs | `<BRIDGE>/bridge.log` |
| StudioMCP stderr | `<BRIDGE>/studiomcp.stderr.log` |
| Wrappers | `<BRIDGE>/rbx.sh` (macOS) · `<BRIDGE>/rbx.cmd` (Windows) |

CLI is `python3 <BRIDGE>/bridge.py …` (Windows may use `python` or `rbx.cmd`). Override the StudioMCP binary with `ROBLOX_STUDIO_MCP`.

## How it works

1. `bridge.py serve` keeps `StudioMCP` on port **13469**.
2. Studio (MCP enabled, place open) connects and publishes tools.
3. This chat sends a **JSON instruction payload** to port **18765**. The server maps steps to Studio tools. Do not write a new Python file per change.

If the bridge is down, Studio retries `localhost:13469/studio` and `studios` is empty.

Do not run native `Roblox_Studio` MCP and `bridge.py serve` at the same time — both bind 13469.

## Startup

1. Studio running with a place open.
2. `python3 <BRIDGE>/bridge.py status`
3. `python3 <BRIDGE>/bridge.py studios`
4. If status fails, start in background: `python3 <BRIDGE>/bridge.py serve` until the log shows `HTTP listening on http://127.0.0.1:18765`.
5. `studios` must be non-empty. If `[]`: Assistant → ⋯ → Manage MCP Servers → Enable Studio as MCP server; open a place; wait; do not start a second serve (port 13469 conflict).
6. Native `Roblox_Studio__*` tools via `search_tool` are optional. Prefer the live bridge.

## Payload format

Write JSON, then:

```
python3 <BRIDGE>/bridge.py run <BRIDGE>/payload.json
```

or `POST http://127.0.0.1:18765/run`

```json
{
  "stop_on_error": true,
  "steps": [
    { "op": "tree", "path": "Workspace", "max_depth": 3 },
    { "op": "luau", "file": "scenes/example.luau", "timeout": 180 },
    { "op": "edit", "file_path": "game.ReplicatedStorage.GameConfig", "className": "ModuleScript", "source_file": "scenes/GameConfig.luau" },
    { "op": "luau", "code": "return workspace.Baseplate.Name" },
    { "op": "inspect", "path": "Workspace.Baseplate" },
    { "op": "screenshot", "capture_id": "after", "camera_position": [0, 80, 120], "look_at_position": [0, 0, 0] }
  ]
}
```

A `.luau` / `.lua` path to `bridge.py run` is wrapped as a single `{ "op": "luau", "file": ... }` step.

### Step object

| Field | Meaning |
|-------|---------|
| `op` / `action` | Alias (below) |
| `name` / `tool` | Raw Studio MCP tool name |
| `arguments` / `args` | Tool args |
| `file` | For `luau`: path to `.luau` (absolute, or relative to the bridge folder) |
| `source_file` | For `edit`: disk path whose contents become the new script (`source_text` passes the text itself) |
| `code`, `path`, `timeout`, … | Copied into arguments when using `op` |
| `timeout` | Seconds, default 120 |

`datamodel_type` defaults to `Edit`. `studio_id` is filled when exactly one Studio is connected.
`start_stop_play` requires `is_start` (boolean); `{ "op": "play", "is_start": true }` is copied into arguments. Keyboard/mouse input needs `"datamodel_type": "Client"` after Play starts.

Single step: `POST /call` with the same object.

The HTTP API refuses requests from web pages (`Origin` header or a foreign `Host`), needs `Content-Type: application/json`, and reads `file` / `source_file` only from the bridge folder plus any folders in `ROBLOX_BRIDGE_ROOTS`. `bridge.py run` reads files itself, so prefer it for payloads that point at files elsewhere.

### `op` aliases

| op | Studio tool |
|----|-------------|
| `luau` | `execute_luau` |
| `tree` | `search_game_tree` |
| `inspect` | `inspect_instance` |
| `screenshot` | `screen_capture` (`capture_id` defaults to `shot`) |
| `state` | `get_studio_state` |
| `studios` | `list_roblox_studios` |
| `script` | `script_read` (`path` → `target_file`) |
| `edit` | `multi_edit` |
| `play` | `start_stop_play` |
| `output` | `get_console_output` |
| `call` | requires `name` / `tool` |

Do not pass JSON on a PowerShell command line. Do not write a one-off `.py` per task. Scene logic lives in `scenes/*.luau` plus a payload that references it.

GET `/status` `/studios` `/tools`. CLI: `bridge.py status` / `studios` / `tools`.

## Tool map

| Goal | Tool |
|------|------|
| List places | `list_roblox_studios` |
| Mode | `get_studio_state` |
| Hierarchy | `search_game_tree` |
| Properties | `inspect_instance` |
| Mutate world | `execute_luau` |
| Scripts | `script_read` / `multi_edit` / `script_search` / `script_grep` |
| Playtest | `start_stop_play` |
| Viewport | `screen_capture` |
| Output | `get_console_output` |

After writes, tree or screenshot to confirm.

## Keep-alive

Leave `bridge.py serve` running. Do not kill it unless restarting a dead host. If 18765 already returns `ok: true`, reuse it.

## Keep this skill current

If you add an op, change a port, move files, change how payloads are run, or learn a Studio MCP gotcha, edit this SKILL.md immediately. Fresh sessions only know what is written here.
