"""Find and drive the OpenSCAD and SolidCraft command-line programs."""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from .geom import Mesh


class ToolError(RuntimeError):
    """A program is missing, failed or refused a step."""


def _find(what: str, variable: str, names: list[str], places: list[str]) -> str:
    chosen = os.environ.get(variable)
    if chosen:
        if Path(chosen).is_file():
            return chosen
        raise ToolError(f"{variable} points to {chosen}, which is not a file")
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for place in places:
        path = Path(os.path.expandvars(place))
        if path.is_file():
            return str(path)
    raise ToolError(f"{what} was not found. Install it, or set {variable} to its program file.")


def child_env() -> dict[str, str]:
    """The environment for other programs, without the library path a one-file build adds on Linux."""
    env = dict(os.environ)
    original = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        env["LD_LIBRARY_PATH"] = original
    elif getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
    return env


def find_openscad() -> str:
    # On Windows openscad.com is the console program; openscad.exe hides its messages.
    return _find(
        "OpenSCAD",
        "OPENSCAD",
        ["openscad.com", "openscad", "openscad-nightly"],
        [
            r"%ProgramFiles%\OpenSCAD (Nightly)\openscad.com",
            r"%ProgramFiles%\OpenSCAD\openscad.com",
            "/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD",
        ],
    )


def find_solidcraft() -> str:
    return _find(
        "solidcraft-cli",
        "SOLIDCRAFT_CLI",
        ["solidcraft-cli"],
        [
            r"%ProgramFiles%\SolidCraft\solidcraft-cli.exe",
            "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli",
        ],
    )


class OpenScad:
    def __init__(self, libraries: list[Path] | None = None, timeout: float = 300):
        self.program = find_openscad()
        self.timeout = timeout
        self.env = child_env()
        if libraries:
            paths = [str(Path(p).resolve()) for p in libraries]
            if self.env.get("OPENSCADPATH"):
                paths.append(self.env["OPENSCADPATH"])
            self.env["OPENSCADPATH"] = os.pathsep.join(paths)

    def export(self, source: Path, target: Path, defines: list[str] | None = None) -> bool:
        """Export a file; False when OpenSCAD says the result is empty."""
        # Absolute paths: OpenSCAD resolves a relative output against the source's folder.
        command = [self.program, "-o", str(target.resolve())]
        for define in defines or []:
            command += ["-D", define]
        command.append(str(source.resolve()))
        try:
            done = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", env=self.env, timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise ToolError(f"OpenSCAD took longer than {self.timeout:.0f} s on {source.name}") from None
        messages = done.stdout.strip().splitlines()  # OpenSCAD's versions differ in which stream they use
        if done.returncode == 0 and target.is_file():
            missing = [l for l in messages if re.search(r"Can't (find|open) (include file|library)", l)]
            if missing:
                raise ToolError(missing[0].strip() + " (use --library to add its folder)")
            return True
        if "object is empty" in done.stdout:
            return False
        lines = [l for l in messages if "ERROR" in l] or messages[-3:]
        raise ToolError("OpenSCAD failed: " + " ".join(lines))

    def mesh(self, scad: str, target: Path) -> Mesh | None:
        """Render OpenSCAD source to an OBJ file and return the mesh; None when it is empty."""
        source, rendered = target.with_suffix(".scad"), target.with_suffix(".off")
        source.write_text(scad, encoding="utf-8")
        if not self.export(source, rendered):  # OpenSCAD 2021.01 cannot write OBJ itself
            return None
        mesh = Mesh.from_off(rendered.read_text(encoding="utf-8"))
        target.write_text(mesh.to_obj(), encoding="utf-8")
        return mesh


class SolidCraft:
    """A headless SolidCraft session, spoken to over MCP (one JSON message a line)."""

    def __init__(self, folders: list[Path], timeout: float = 300):
        self.program = find_solidcraft()
        self.timeout = timeout
        self.next_id = 0
        self.replies: queue.Queue[dict | None] = queue.Queue()
        command = [self.program, "mcp", "--headless"]
        for folder in folders:
            command += ["--allow-path", str(Path(folder).resolve())]
        self.log = tempfile.TemporaryFile()
        self.process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, encoding="utf-8",
            env=child_env(),
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self._request("initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "scad2solidcraft", "version": "0.1"},
            })
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> "SolidCraft":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.process.stdin.close()
            self.process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=10)
        self.process.stdout.close()
        self.log.close()

    def _read(self) -> None:
        for line in self.process.stdout:
            try:
                self.replies.put(json.loads(line))
            except json.JSONDecodeError:
                continue
        self.replies.put(None)

    def _send(self, message: dict) -> None:
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except OSError as error:
            raise ToolError(f"the SolidCraft session ended: {error}") from None

    def _request(self, method: str, params: dict) -> dict:
        self.next_id += 1
        self._send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        while True:
            try:
                reply = self.replies.get(timeout=self.timeout)
            except queue.Empty:
                raise ToolError(f"SolidCraft did not answer within {self.timeout:.0f} s") from None
            if reply is None:
                raise ToolError("the SolidCraft session ended unexpectedly")
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise ToolError(reply["error"].get("message", "SolidCraft refused the request"))
                return reply["result"]

    def tool(self, name: str, arguments: dict) -> Any:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        texts = [c["text"] for c in result.get("content", []) if c.get("type") == "text"]
        text = texts[0] if texts else "null"
        if result.get("isError"):
            raise ToolError(text)
        return json.loads(text)

    def batch(self, steps: list[tuple[str, dict]]) -> list[dict]:
        """Run steps as one unit: all of them, or none."""
        commands = [{"command": c, "params": p} for c, p in steps]
        reply = self.tool("batch", {"commands": commands, "verbose": False})
        if not reply.get("ok"):
            raise ToolError(json.dumps(reply)[:500])
        return reply["results"]

    def measure(self) -> dict:
        return self.tool("measure", {"summary": True})
