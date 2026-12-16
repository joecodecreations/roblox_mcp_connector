#!/usr/bin/env python3
"""Persistent Roblox Studio MCP bridge.

Keeps StudioMCP running so Studio can attach to ws://127.0.0.1:13469,
and exposes a local HTTP API that agents (or you) can call.

Windows: StudioMCP.exe / %LOCALAPPDATA%\\Roblox\\mcp.bat
macOS:   /Applications/RobloxStudio.app/Contents/MacOS/StudioMCP

  python3 bridge.py serve
  python3 bridge.py status
  python3 bridge.py studios
  python3 bridge.py call list_roblox_studios
  python3 bridge.py call execute_luau "{\"code\":\"return game.Name\",\"datamodel_type\":\"Edit\"}"
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

HTTP_HOST = "127.0.0.1"
HTTP_PORT = 18765
CLIENT_NAME = "roblox-mcp-connector"
ROOT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(ROOT, "bridge.log")
ERR_PATH = os.path.join(ROOT, "studiomcp.stderr.log")
PID_PATH = os.path.join(ROOT, "bridge.pid")
MAX_BODY_BYTES = 64 * 1024 * 1024
ALLOWED_HOSTS = {
    f"127.0.0.1:{HTTP_PORT}",
    f"localhost:{HTTP_PORT}",
    f"[::1]:{HTTP_PORT}",
}
MAC_STUDIO_MCP = "/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"
MAC_STUDIO_MCP_USER = os.path.expanduser(
    "~/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP"
)


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def _registry_studio_mcp() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Roblox\RobloxStudio") as key:
            content_folder, _ = winreg.QueryValueEx(key, "ContentFolder")
    except OSError:
        return None
    candidate = os.path.normpath(os.path.join(str(content_folder), "..", "StudioMCP.exe"))
    return candidate if os.path.isfile(candidate) else None


def find_studio_mcp() -> str:
    override = os.environ.get("ROBLOX_STUDIO_MCP") or os.environ.get("STUDIO_MCP")
    if override:
        path = os.path.expanduser(override)
        if os.path.isfile(path):
            return path
        raise FileNotFoundError(f"ROBLOX_STUDIO_MCP is set but not a file: {path}")

    candidates: list[str] = []
    if sys.platform == "darwin":
        candidates.extend([MAC_STUDIO_MCP, MAC_STUDIO_MCP_USER])
    elif sys.platform == "win32":
        localappdata = os.environ.get("LOCALAPPDATA") or os.path.expandvars(
            r"%USERPROFILE%\AppData\Local"
        )
        versions = os.path.join(localappdata, "Roblox", "Versions")
        if os.path.isdir(versions):
            found = [
                os.path.join(versions, name, "StudioMCP.exe")
                for name in os.listdir(versions)
                if os.path.isfile(os.path.join(versions, name, "StudioMCP.exe"))
            ]
            found.sort(key=lambda path: os.path.getmtime(path), reverse=True)
            candidates.extend(found)
        via_reg = _registry_studio_mcp()
        if via_reg:
            candidates.append(via_reg)
        candidates.append(os.path.join(localappdata, "Roblox", "mcp.bat"))
    else:
        candidates.extend([MAC_STUDIO_MCP, "/opt/RobloxStudio/StudioMCP"])

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise FileNotFoundError(
        "StudioMCP not found. Install Roblox Studio, then retry. "
        "macOS: /Applications/RobloxStudio.app/Contents/MacOS/StudioMCP  "
        "Windows: %LOCALAPPDATA%\\Roblox\\mcp.bat or Versions\\*\\StudioMCP.exe  "
        "Override with ROBLOX_STUDIO_MCP=/path/to/StudioMCP"
    )


def mcp_argv(exe: str) -> list[str]:
    lower = exe.replace("\\", "/").lower()
    if lower.endswith(".bat") or lower.endswith(".cmd"):
        return ["cmd.exe", "/c", exe, "-v"]
    return [exe, "-v"]


class McpSession:
    def __init__(self) -> None:
        self.proc: subprocess.Popen[str] | None = None
        self.send_lock = threading.Lock()
        self.cv = threading.Condition()
        self.next_id = 1
        self.pending: dict[int, dict[str, Any]] = {}
        self.tools: list[dict[str, Any]] = []
        self.ready = threading.Event()
        self.dead = threading.Event()
        self.last_error = ""
        self.stderr_f = None
        self.mcp_exe = ""

    def start(self) -> None:
        exe = find_studio_mcp()
        self.mcp_exe = exe
        cmd = mcp_argv(exe)
        log(f"starting MCP ({sys.platform}): {cmd}")
        self.stderr_f = open(ERR_PATH, "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.stderr_f,
            text=True,
            bufsize=1,
            cwd=os.path.dirname(exe),
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._watch_proc, daemon=True).start()
        result = self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": "1.0"},
            },
            timeout=20,
        )
        log(f"initialize: {json.dumps(result)[:400]}")
        self.notify("notifications/initialized")
        tools_result = self.request("tools/list", timeout=45)
        self.tools = (tools_result or {}).get("tools") or []
        log(f"tools discovered: {len(self.tools)} {[t.get('name') for t in self.tools]}")
        self.ready.set()

    def _watch_proc(self) -> None:
        if not self.proc:
            return
        code = self.proc.wait()
        self.last_error = f"StudioMCP exited with {code}"
        log(self.last_error)
        self.dead.set()
        with self.cv:
            for waiter in self.pending.values():
                waiter["error"] = self.last_error
            self.cv.notify_all()

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        for raw in self.proc.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                log(f"non-json stdout: {line[:300]}")
                continue
            if "id" in msg and ("result" in msg or "error" in msg):
                req_id = msg["id"]
                with self.cv:
                    waiter = self.pending.get(req_id)
                    if waiter is not None:
                        waiter["msg"] = msg
                        self.cv.notify_all()
                    else:
                        log(f"unmatched response id={req_id}")
            elif msg.get("method") == "notifications/tools/list_changed":
                log("tools/list_changed")
                threading.Thread(target=self._refresh_tools, daemon=True).start()
            else:
                log(f"notice: {line[:300]}")

    def _refresh_tools(self) -> None:
        try:
            result = self.request("tools/list", timeout=20)
            self.tools = (result or {}).get("tools") or []
            log(f"tools refreshed: {len(self.tools)}")
        except Exception as e:
            log(f"tools refresh failed: {e}")

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)

    def request(self, method: str, params: Any = None, timeout: float = 60) -> Any:
        if self.dead.is_set():
            raise RuntimeError(self.last_error or "StudioMCP is not running")
        with self.cv:
            req_id = self.next_id
            self.next_id += 1
            waiter: dict[str, Any] = {}
            self.pending[req_id] = waiter
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)
        deadline = time.time() + timeout
        with self.cv:
            while "msg" not in waiter and "error" not in waiter:
                remaining = deadline - time.time()
                if remaining <= 0:
                    self.pending.pop(req_id, None)
                    raise TimeoutError(f"timeout waiting for {method}")
                self.cv.wait(remaining)
            self.pending.pop(req_id, None)
        if "error" in waiter and "msg" not in waiter:
            raise RuntimeError(waiter["error"])
        msg = waiter["msg"]
        if "error" in msg:
            raise RuntimeError(json.dumps(msg["error"]))
        return msg.get("result")

    def _send(self, payload: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin:
            raise RuntimeError("StudioMCP stdin closed")
        data = json.dumps(payload)
        with self.send_lock:
            self.proc.stdin.write(data + "\n")
            self.proc.stdin.flush()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None, timeout: float = 120) -> Any:
        return self.request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout=timeout,
        )

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except OSError:
                pass
        if self.stderr_f:
            try:
                self.stderr_f.close()
            except OSError:
                pass


SESSION = McpSession()

OP_TO_TOOL = {
    "call": None,
    "luau": "execute_luau",
    "tree": "search_game_tree",
    "inspect": "inspect_instance",
    "screenshot": "screen_capture",
    "state": "get_studio_state",
    "studios": "list_roblox_studios",
    "script": "script_read",
    "edit": "multi_edit",
    "play": "start_stop_play",
    "output": "get_console_output",
}


def decode_tool_result(result: Any) -> Any:
    if not isinstance(result, dict):
        return result
    content = result.get("content")
    if isinstance(content, list) and content:
        texts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(item.get("text") or "")
        if texts:
            blob = "\n".join(texts)
            try:
                return json.loads(blob)
            except json.JSONDecodeError:
                return blob
    return result


def fill_studio_id(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if "studio_id" in arguments:
        return arguments
    needs_id = any(
        t.get("name") == name
        and "studio_id" in ((t.get("inputSchema") or {}).get("required") or [])
        for t in SESSION.tools
    )
    if not needs_id:
        return arguments
    studios = decode_tool_result(SESSION.call_tool("list_roblox_studios", {}, timeout=30))
    items = []
    if isinstance(studios, dict):
        items = studios.get("studios") or studios.get("result") or []
    if len(items) == 1:
        sid = items[0].get("id") or items[0].get("studio_id")
        if sid:
            arguments = dict(arguments)
            arguments["studio_id"] = sid
    return arguments


_SERVICE_NAMES = {
    "ServerScriptService",
    "ReplicatedStorage",
    "StarterPlayer",
    "Workspace",
    "ServerStorage",
    "StarterGui",
    "Lighting",
    "Players",
    "StarterPack",
    "SoundService",
    "TextChatService",
    "VoiceChatService",
}


def _luau_long_string(text: str) -> str:
    n = 0
    while True:
        eq = "=" * n
        if f"]{eq}]" not in text:
            return f"[{eq}[{text}]{eq}]"
        n += 1


def _luau_set_source(file_path: str, contents: str) -> str:
    parts = [p for p in str(file_path).split(".") if p]
    if parts and parts[0] == "game":
        parts = parts[1:]
    if not parts:
        raise ValueError("edit source_file needs file_path")
    lines: list[str] = []
    if parts[0] in _SERVICE_NAMES:
        lines.append(f'local inst = game:GetService("{parts[0]}")')
        parts = parts[1:]
    else:
        lines.append(f'local inst = game:FindFirstChild("{parts[0]}")')
        parts = parts[1:]
    for p in parts:
        lines.append(f'inst = inst and inst:FindFirstChild("{p}")')
    body = _luau_long_string(contents)
    lines.append('if not (inst and inst:IsA("LuaSourceContainer")) then')
    lines.append('\treturn { ok = false, err = "missing script" }')
    lines.append("end")
    lines.append(f"inst.Source = {body}")
    lines.append("return { ok = true, name = inst:GetFullName(), n = #inst.Source }")
    return "\n".join(lines)


def allowed_roots() -> list[str]:
    """Folders the HTTP API may read `file` / `source_file` from.

    The bridge folder, plus any folders listed in ROBLOX_BRIDGE_ROOTS
    (separated by the OS path separator). The CLI reads files itself and
    sends their contents, so it is not limited by this.
    """
    roots = [ROOT]
    extra = os.environ.get("ROBLOX_BRIDGE_ROOTS") or ""
    roots.extend(os.path.expanduser(r) for r in extra.split(os.pathsep) if r.strip())
    return [os.path.realpath(r) for r in roots]


def read_source(src: str) -> str:
    path = src if os.path.isabs(src) else os.path.join(ROOT, src)
    real = os.path.realpath(path)
    for root in allowed_roots():
        try:
            if os.path.commonpath([real, root]) == root:
                break
        except ValueError:
            continue
    else:
        raise PermissionError(
            f"{src!r} is outside the bridge folder. Run it with the CLI "
            "(bridge.py run), or add its folder to ROBLOX_BRIDGE_ROOTS."
        )
    with open(real, encoding="utf-8") as fh:
        return fh.read()


def normalize_step(step: dict[str, Any]) -> tuple[str, dict[str, Any], float]:
    if not isinstance(step, dict):
        raise ValueError("each step must be an object")
    timeout = float(step.get("timeout") or 120)
    op = step.get("op") or step.get("action")
    name = step.get("name") or step.get("tool")
    arguments = dict(step.get("arguments") or step.get("args") or {})

    if op:
        op = str(op).lower()
        if op not in OP_TO_TOOL:
            raise ValueError(f"unknown op {op!r}; known: {sorted(k for k in OP_TO_TOOL if k != 'call')}")
        mapped = OP_TO_TOOL[op]
        if mapped:
            name = mapped
        elif not name:
            raise ValueError("op=call requires name/tool")
        for key in (
            "code",
            "file",
            "source_file",
            "source_text",
            "path",
            "file_path",
            "target_file",
            "edits",
            "className",
            "datamodel_type",
            "instance_type",
            "keywords",
            "max_depth",
            "head_limit",
            "capture_id",
            "camera_position",
            "look_at_position",
            "is_start",
        ):
            if key in step and key not in arguments:
                arguments[key] = step[key]
        if name == "script_read" and "path" in arguments and "target_file" not in arguments:
            arguments["target_file"] = arguments.pop("path")
        if name == "screen_capture" and "capture_id" not in arguments:
            arguments["capture_id"] = "shot"

    if name == "execute_luau":
        src = arguments.pop("file", None) or step.get("file")
        if src and not arguments.get("code"):
            arguments["code"] = read_source(src)
    if name == "multi_edit":
        src = arguments.pop("source_file", None) or arguments.pop("file", None) or step.get("source_file")
        contents = arguments.pop("source_text", None)
        if contents is None:
            contents = step.get("source_text")
        if (src or contents is not None) and not arguments.get("edits"):
            if contents is None:
                contents = read_source(src)
            # Studio multi_edit with empty old_string APPENDS. Replace Source instead.
            dest = arguments.get("file_path") or arguments.get("target_file") or ""
            if dest:
                name = "execute_luau"
                arguments = {
                    "datamodel_type": arguments.get("datamodel_type") or "Edit",
                    "code": _luau_set_source(dest, contents),
                }
            else:
                arguments["edits"] = [{"old_string": "", "new_string": contents}]

    if not name:
        raise ValueError("step needs name/tool or op")

    schema = next((t.get("inputSchema") or {} for t in SESSION.tools if t.get("name") == name), {})
    required = schema.get("required") or []
    if "datamodel_type" in required and "datamodel_type" not in arguments:
        arguments["datamodel_type"] = "Edit"
    return name, arguments, timeout


def dispatch_call(name: str, arguments: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
    arguments = fill_studio_id(name, arguments)
    raw_result = SESSION.call_tool(name, arguments, timeout=timeout)
    return {
        "ok": True,
        "name": name,
        "arguments": arguments,
        "result": decode_tool_result(raw_result),
        "raw": raw_result,
    }


def run_steps(steps: list[Any], stop_on_error: bool = True) -> dict[str, Any]:
    results = []
    for i, step in enumerate(steps):
        try:
            name, arguments, timeout = normalize_step(step)
            item = dispatch_call(name, arguments, timeout)
            item["index"] = i
            results.append(item)
        except Exception as e:
            log(f"run step {i} failed: {e}\n{traceback.format_exc()}")
            results.append({"ok": False, "index": i, "error": str(e), "step": step})
            if stop_on_error:
                break
    return {
        "ok": all(r.get("ok") for r in results) and bool(results),
        "count": len(results),
        "results": results,
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        log("http " + (fmt % args))

    def _send(self, code: int, body: Any) -> None:
        data = json.dumps(body, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reject(self) -> bool:
        """Refuse anything that is not a plain local client.

        Web pages can reach 127.0.0.1 too. Browsers attach Origin to
        cross-site POSTs, and a DNS-rebinding page arrives with its own
        hostname in Host, so both are turned away here.
        """
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in ALLOWED_HOSTS:
            self._send(403, {"error": "forbidden: unexpected Host header"})
            return True
        if self.headers.get("Origin") is not None:
            self._send(403, {"error": "forbidden: requests from web pages are not accepted"})
            return True
        if (self.headers.get("Sec-Fetch-Site") or "none").lower() not in ("none", "same-origin"):
            self._send(403, {"error": "forbidden: requests from web pages are not accepted"})
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        if self._reject():
            return
        path = self.path.split("?", 1)[0]
        if path in ("/", "/health", "/status"):
            self._send(
                200,
                {
                    "ok": SESSION.ready.is_set() and not SESSION.dead.is_set(),
                    "ready": SESSION.ready.is_set(),
                    "dead": SESSION.dead.is_set(),
                    "error": SESSION.last_error,
                    "pid": SESSION.proc.pid if SESSION.proc else None,
                    "platform": sys.platform,
                    "mcp_exe": SESSION.mcp_exe or None,
                    "tool_count": len(SESSION.tools),
                    "tools": [t.get("name") for t in SESSION.tools],
                    "http": f"http://{HTTP_HOST}:{HTTP_PORT}",
                },
            )
            return
        if path == "/tools":
            self._send(200, {"tools": SESSION.tools})
            return
        if path == "/studios":
            try:
                raw = SESSION.call_tool("list_roblox_studios", {}, timeout=30)
                self._send(200, decode_tool_result(raw))
            except Exception as e:
                self._send(500, {"error": str(e)})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self._reject():
            return
        path = self.path.split("?", 1)[0]
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send(415, {"error": "Content-Type must be application/json"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413, {"error": "bad or too large Content-Length"})
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "invalid json"})
            return
        if path in ("/run", "/do"):
            steps = body.get("steps") or body.get("instructions") or body.get("payload")
            if not isinstance(steps, list) or not steps:
                self._send(400, {"error": "expected {\"steps\": [ ... ]}"})
                return
            stop_on_error = body.get("stop_on_error", True)
            try:
                out = run_steps(steps, stop_on_error=bool(stop_on_error))
                self._send(200 if out["ok"] else 500, out)
            except Exception as e:
                log(f"run failed: {e}\n{traceback.format_exc()}")
                self._send(500, {"ok": False, "error": str(e)})
            return
        if path != "/call":
            self._send(404, {"error": "not found"})
            return
        try:
            name, arguments, timeout = normalize_step(body)
            self._send(200, dispatch_call(name, arguments, timeout))
        except Exception as e:
            log(f"call failed: {e}\n{traceback.format_exc()}")
            self._send(500, {"ok": False, "error": str(e)})


def serve() -> int:
    with open(PID_PATH, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    try:
        SESSION.start()
    except Exception as e:
        log(f"failed to start MCP session: {e}\n{traceback.format_exc()}")
        return 1
    httpd = ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), Handler)
    log(f"HTTP listening on http://{HTTP_HOST}:{HTTP_PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("stopping")
    finally:
        SESSION.stop()
        httpd.server_close()
        try:
            os.remove(PID_PATH)
        except OSError:
            pass
    return 0


def http_json(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 130) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://{HTTP_HOST}:{HTTP_PORT}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"bridge is not running ({e}). Start it with: python3 {os.path.join(ROOT, 'bridge.py')} serve"
        ) from e


def _read_local(src: str) -> str:
    path = os.path.expanduser(src)
    if not os.path.isabs(path):
        in_root = os.path.join(ROOT, path)
        path = in_root if os.path.isfile(in_root) else os.path.abspath(path)
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def inline_files(payload: dict[str, Any]) -> dict[str, Any]:
    """CLI side: read `file` / `source_file` here and send the contents.

    The person at the terminal may use any path. The HTTP API only reads
    from the bridge folder, so the CLI ships the text instead of the path.
    """
    steps = payload.get("steps")
    if not isinstance(steps, list):
        return payload
    for step in steps:
        if not isinstance(step, dict):
            continue
        for holder in (step, step.get("arguments"), step.get("args")):
            if not isinstance(holder, dict):
                continue
            op = str(step.get("op") or step.get("action") or "").lower()
            tool = step.get("name") or step.get("tool") or OP_TO_TOOL.get(op)
            if tool == "execute_luau" and holder.get("file") and not holder.get("code"):
                holder["code"] = _read_local(holder.pop("file"))
            elif tool == "multi_edit" and not holder.get("edits"):
                src = holder.pop("source_file", None) or holder.pop("file", None)
                if src:
                    holder["source_text"] = _read_local(src)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Roblox Studio MCP bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="Run the persistent StudioMCP + HTTP bridge")
    sub.add_parser("status")
    sub.add_parser("studios")
    sub.add_parser("tools")
    call = sub.add_parser("call")
    call.add_argument("name")
    call.add_argument("arguments", nargs="?", default="{}")
    runp = sub.add_parser("run", help="Run a JSON instruction payload file")
    runp.add_argument("payload")
    args = parser.parse_args()

    if args.cmd == "serve":
        return serve()
    if args.cmd == "status":
        print(json.dumps(http_json("GET", "/status"), indent=2))
        return 0
    if args.cmd == "studios":
        print(json.dumps(http_json("GET", "/studios"), indent=2))
        return 0
    if args.cmd == "tools":
        body = http_json("GET", "/status")
        print(json.dumps(body.get("tools"), indent=2))
        return 0
    if args.cmd == "call":
        try:
            arguments = json.loads(args.arguments)
        except json.JSONDecodeError as e:
            print(f"arguments must be JSON: {e}", file=sys.stderr)
            return 2
        print(json.dumps(http_json("POST", "/call", {"name": args.name, "arguments": arguments}), indent=2))
        return 0
    if args.cmd == "run":
        path = args.payload
        if path.lower().endswith((".luau", ".lua")):
            payload = {"steps": [{"op": "luau", "code": _read_local(path), "timeout": 180}]}
        else:
            with open(path, encoding="utf-8") as f:
                payload = json.load(f)
            if isinstance(payload, list):
                payload = {"steps": payload}
            if isinstance(payload, dict) and "steps" not in payload:
                for alt in ("instructions", "payload"):
                    if isinstance(payload.get(alt), list):
                        payload["steps"] = payload.pop(alt)
                        break
            payload = inline_files(payload)
        print(json.dumps(http_json("POST", "/run", payload, timeout=300), indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
