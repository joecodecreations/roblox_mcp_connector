# Roblox MCP Connector

A local bridge that keeps Roblox Studio's MCP server running and exposes a simple HTTP + CLI API so agents (Grok, Claude, Cursor, etc.) can inspect and edit the **open Studio place**.

Roblox Studio speaks MCP over a websocket on `localhost:13469`. Many chat sessions cannot keep that process alive or cannot see the native `Roblox_Studio` tools. This connector:

1. Starts `StudioMCP` (macOS app binary, or Windows `StudioMCP.exe` / `mcp.bat`)
2. Completes the MCP handshake and lists Studio tools
3. Serves `http://127.0.0.1:18765` so you can run JSON instruction payloads

No extra Python packages. Standard library only. Works on **Windows and macOS**.

## Requirements

- [Roblox Studio](https://create.roblox.com/docs/studio) installed
- Python 3.10+ on `PATH` (`python3` on macOS, `python` on Windows)
- Studio **MCP enabled** and a place open

## Install

```bash
git clone https://github.com/joecodecreations/roblox_mcp_connector.git
cd roblox_mcp_connector
```

Or copy this folder anywhere. There is nothing to `pip install`.

On macOS, make the Unix wrapper executable once:

```bash
chmod +x rbx.sh
```

## Enable Studio as an MCP server

1. Open Roblox Studio and load a place.
2. Assistant → ⋯ → **Manage MCP Servers** → enable **Studio as MCP server**.
3. Leave that place open. Studio reconnects to `ws://127.0.0.1:13469/studio`.

If the bridge is not running, Studio keeps retrying and `studios` stays empty.

## Start the bridge

```bash
python3 bridge.py serve
```

Windows: `python bridge.py serve` or `rbx.cmd serve`. macOS: `./rbx.sh serve`.

Wait until the log shows:

```
HTTP listening on http://127.0.0.1:18765
```

Leave this process running. In another terminal:

```bash
python3 bridge.py status
python3 bridge.py studios
python3 bridge.py tools
```

`studios` must be a non-empty list. If it is `[]`:

- MCP is not enabled in Studio
- no place is open
- another `serve` (or a native MCP client) already owns port 13469 (do not start a second one)

Override the binary if Studio is installed somewhere unusual:

```bash
export ROBLOX_STUDIO_MCP=/path/to/StudioMCP
```

## Run instructions

Write JSON, then:

```bash
python3 bridge.py run examples/payload.json
```

A `.luau` / `.lua` path is wrapped as a single Luau step:

```bash
python3 bridge.py run examples/hello.luau
```

Do not paste JSON onto a PowerShell command line. Put it in a file.

### Payload shape

```json
{
  "stop_on_error": true,
  "steps": [
    { "op": "tree", "path": "Workspace", "max_depth": 3 },
    { "op": "luau", "file": "examples/hello.luau", "timeout": 180 },
    { "op": "luau", "code": "return workspace.Baseplate.Name" },
    { "op": "inspect", "path": "Workspace.Baseplate" },
    { "op": "edit", "file_path": "game.ReplicatedStorage.GameConfig", "className": "ModuleScript", "source_file": "scenes/GameConfig.luau" },
    { "op": "screenshot", "capture_id": "after", "camera_position": [0, 80, 120], "look_at_position": [0, 0, 0] }
  ]
}
```

`datamodel_type` defaults to `Edit`. `studio_id` is filled in automatically when exactly one Studio is connected.

### Step `op` aliases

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
| `call` | raw tool; requires `name` / `tool` |

Any extra fields on the step (`code`, `file`, `path`, `timeout`, …) are copied into the tool arguments.

For `edit`, pass the new script text either as `source_file` (a path) or `source_text` (the text itself).

## HTTP API

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/status` `/health` `/` | Ready flag, tool names, pid |
| GET | `/tools` | Full MCP tool list |
| GET | `/studios` | Connected Studio places |
| POST | `/run` `/do` | `{ "steps": [ ... ], "stop_on_error": true }` |
| POST | `/call` | One step object, same shape as a payload step |

Example:

```bash
curl http://127.0.0.1:18765/status
curl -X POST http://127.0.0.1:18765/run -H "Content-Type: application/json" --data-binary "@examples/payload.json"
```

## Security

The bridge can run code in your open place and read script files from disk, so it only answers plain local clients:

- It listens on `127.0.0.1` only.
- Requests that come from a web page are refused (any request with an `Origin` header, a cross-site `Sec-Fetch-Site`, or a `Host` other than `127.0.0.1:18765` / `localhost:18765`). This blocks a site open in your browser, including DNS-rebinding pages, from driving Studio.
- `POST` bodies must be sent as `Content-Type: application/json`.
- Over HTTP, `file` and `source_file` are read only from the bridge folder. To allow other folders, list them in `ROBLOX_BRIDGE_ROOTS` (separated by `:` on macOS/Linux, `;` on Windows) before `serve`. The CLI (`bridge.py run`) reads files itself and sends their contents, so it works with any path.

There is no password. Any program running as you on this machine can still call the API, the same as it could launch `StudioMCP` itself. Do not expose port 18765 to a network.

## Native MCP (optional)

Studio ships a built-in MCP stdio server. You can point an MCP client at it directly. That path is optional. If the client cannot see `Roblox_Studio` tools, use this bridge instead: `python3 bridge.py serve` plus `python3 bridge.py run payload.json`.

Do **not** run native StudioMCP and `bridge.py serve` at the same time — both bind `ws://127.0.0.1:13469`.

| OS | Command |
|----|---------|
| macOS | `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP` |
| Windows | `cmd.exe /c %LOCALAPPDATA%\Roblox\mcp.bat` |

Example configs:

- [`examples/mcp.macos.json`](examples/mcp.macos.json)
- [`examples/mcp.windows.json`](examples/mcp.windows.json) (also [`examples/mcp.json`](examples/mcp.json))
- [`examples/grok.config.toml`](examples/grok.config.toml) — Grok `~/.grok/config.toml` snippet (both OS)

## Grok skill

[`skill/SKILL.md`](skill/SKILL.md) is the Grok skill that tells a new session how to drive the bridge. Copy it to `~/.grok/skills/roblox-studio/SKILL.md` (and keep a short pointer in `~/.grok/rules/`).

## Ports

| Port | What |
|------|------|
| `13469` | Studio MCP websocket (`StudioMCP`) |
| `18765` | This connector's HTTP API |

## Layout

```
bridge.py              # serve / status / studios / tools / call / run
rbx.sh                 # macOS / Unix wrapper
rbx.cmd                # Windows wrapper
examples/payload.json  # sample multi-step payload
examples/hello.luau    # sample Luau executed in the open place
examples/mcp.json      # native MCP client config (Windows)
examples/mcp.macos.json
examples/mcp.windows.json
examples/grok.config.toml
skill/SKILL.md         # Grok skill
LICENSE
```

Put your own scene scripts in a `scenes/` folder next to `bridge.py` and reference them with `"file": "scenes/whatever.luau"`.

## Troubleshooting

**`bridge is not running`**  
Start it: `python3 bridge.py serve`. Confirm `/status` returns `"ok": true`.

**`studios` is `[]`**  
Enable Studio as MCP server, open a place, wait a few seconds. Do not run two `serve` processes.

**`StudioMCP not found`**  
Install / update Roblox Studio. The connector scans:

- macOS: `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP` (then `~/Applications/...`)
- Windows: `%LOCALAPPDATA%\Roblox\Versions\*\StudioMCP.exe`, then the Studio registry `ContentFolder`, then `mcp.bat`

Override with `ROBLOX_STUDIO_MCP`.

**Port already in use**  
Something else is bound to 13469 or 18765. Stop the other `serve` (or the leftover `StudioMCP` / native MCP client) and retry.

**Logs**  
`bridge.log` and `studiomcp.stderr.log` are written next to `bridge.py` and are gitignored.

## License

MIT. See [`LICENSE`](LICENSE).

This project is not affiliated with, endorsed by, or sponsored by Roblox Corporation. "Roblox" and "Roblox Studio" are trademarks of Roblox Corporation. `StudioMCP` ships with Roblox Studio and is not included here.
