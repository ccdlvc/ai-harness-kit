"""Optional component installers (pinned) and the local Kev server lifecycle.

Everything lands under the harness home (~/.ai-harness); nothing is installed globally except
graphify, which `uv tool install` places in the user's tool directory.
"""
from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
from pathlib import Path

from .knowledge import scopes
from .util import harness_home, kit_root, isolated_env, load_toml, npx_rag

KEV_REPO = "https://github.com/jaredpalmer/kev.git"
KEV_TAG = "kev-1.0"
KEV_PORT = 8009


class InstallError(Exception):
    pass


def versions() -> dict:
    return load_toml(kit_root() / "core" / "versions.toml")


def ram_gb() -> int:
    try:
        if platform.system() == "Darwin":
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout
            return int(out) // 2**30
        with open("/proc/meminfo") as handle:
            return int(handle.readline().split()[1]) // 2**20
    except (OSError, ValueError):
        return 16


def kev_size(ram: int) -> str:
    return "4b" if ram >= 32 else "0.8b"


def kev_serve_cmd(ram: int | None = None, size: str | None = None) -> list[str]:
    size = size or kev_size(ram if ram is not None else ram_gb())
    weights = versions().get("kev", {}).get("weights_tag", "v1.0")
    return ["uv", "run", "--extra", "serve", "python", "-m", "kev.serve",
            "--run", f"jaredpalmer/kev-{size}@{weights}", "--port", str(KEV_PORT)]


def _steps(component: str) -> list[list[str]]:
    v = versions()
    home = harness_home().absolute()
    if component == "rag":
        return [[*npx_rag(v["rag"]["version"]), "--help"]]
    if component == "kev":
        kev = home / "kev"
        steps = [] if kev.exists() else [["git", "clone", "--depth", "1", "--branch", v["kev"]["tag"], KEV_REPO, str(kev)]]
        return steps + [["uv", "sync", "--extra", "serve", "--directory", str(kev)]]
    if component == "graph":
        return [["uv", "tool", "install", f"graphifyy=={v['graph']['version']}"],
                ["graphify", "install", "--platform", "claude"]]
    raise InstallError(f"unknown component {component!r}; one of rag, kev, graph")


REQUIRES = {"rag": ["npx"], "kev": ["git", "uv"], "graph": ["uv"]}


def install(component: str, dry_run: bool = False) -> list[str]:
    steps = _steps(component)
    printable = [" ".join(s) for s in steps]
    if dry_run:
        return printable
    missing = [t for t in REQUIRES[component] if not shutil.which(t)]
    if missing:
        raise InstallError(f"{component} needs {', '.join(missing)} on PATH")
    if component == "rag":  # before the steps: npx needs its --prefix folder
        for scope in scopes.SCOPES:
            scopes.scope_dir(scope).mkdir(parents=True, exist_ok=True)
    harness_home().mkdir(parents=True, exist_ok=True)
    for step in steps:  # not in the opened repository: uv, npx and git read settings from the current directory
        subprocess.run(step, check=True, cwd=harness_home(), env=isolated_env())
    if component == "rag":
        (harness_home() / "rag" / ".installed").write_text(versions()["rag"]["version"] + "\n")
    return printable


def _pidfile() -> Path:
    return harness_home() / "run" / "kev.pid"


def jev_up(size: str | None = None) -> str:
    kev = harness_home() / "kev"
    if not kev.exists():
        raise InstallError("kev is not installed; run: ahk install kev")
    if jev_status().startswith("running"):
        return jev_status()
    log = harness_home() / "logs" / "kev.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    _pidfile().parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as handle:
        proc = subprocess.Popen(kev_serve_cmd(size=size), cwd=kev, stdout=handle, stderr=subprocess.STDOUT,
                                start_new_session=True)
    _pidfile().write_text(str(proc.pid))
    return f"started kev (pid {proc.pid}) on 127.0.0.1:{KEV_PORT}; first start downloads weights; log: {log}"


def _is_kev(pid: int) -> bool:
    """Guard against pid reuse: only a process running kev.serve counts."""
    out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    return "kev.serve" in out


def jev_status() -> str:
    pidfile = _pidfile()
    if not pidfile.is_file():
        return "stopped"
    try:
        pid = int(pidfile.read_text())
    except ValueError:
        return "stopped (unreadable pid file)"
    return f"running (pid {pid})" if _is_kev(pid) else "stopped (stale pid file)"


def jev_down() -> str:
    pidfile = _pidfile()
    if not pidfile.is_file():
        return "not running"
    pid = int(pidfile.read_text())
    pidfile.unlink()
    if not _is_kev(pid):
        return "not running (removed stale pid file)"
    try:
        os.killpg(pid, signal.SIGTERM)
    except OSError:
        pass
    return f"stopped pid {pid}"
