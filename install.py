#!/usr/bin/env python3
"""Cross-platform installer for Telemetry HUD (Antigravity MCP App plugin)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


PLUGIN_ITEMS = ("plugin.json", "README.md", "LICENSE", "assets", "server")


def _default_target() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins" / "telemetry-hud"


def _has_mcp_package(python_bin: str) -> bool:
    try:
        res = subprocess.run(
            [python_bin, "-c", "import mcp"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except OSError:
        return False


def _venv_python(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def _resolve_mcp_config(target_dir: Path) -> dict:
    """Detect the cleanest runtime (uv -> current python with mcp -> isolated .venv)."""
    uv_bin = shutil.which("uv")
    if uv_bin:
        return {
            "mcpServers": {
                "hud": {
                    "command": uv_bin,
                    "args": [
                        "run",
                        "--with",
                        "mcp>=1.2.0,<2",
                        "python",
                        "${PLUGIN_ROOT}/server/hud_server.py",
                        "--data_dir=${PLUGIN_DATA}",
                    ],
                }
            }
        }

    if _has_mcp_package(sys.executable):
        return {
            "mcpServers": {
                "hud": {
                    "command": sys.executable,
                    "args": [
                        "${PLUGIN_ROOT}/server/hud_server.py",
                        "--data_dir=${PLUGIN_DATA}",
                    ],
                }
            }
        }

    venv_dir = target_dir / ".venv"
    venv_py = _venv_python(venv_dir)
    if not venv_py.exists():
        print(f"Creating isolated virtualenv at {venv_dir} ...")
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)
    if not _has_mcp_package(str(venv_py)):
        print("Installing mcp>=1.2.0,<2 into plugin virtualenv ...")
        subprocess.run(
            [str(venv_py), "-m", "pip", "install", "--quiet", "mcp>=1.2.0,<2"],
            check=True,
        )
    return {
        "mcpServers": {
            "hud": {
                "command": str(venv_py),
                "args": [
                    "${PLUGIN_ROOT}/server/hud_server.py",
                    "--data_dir=${PLUGIN_DATA}",
                ],
            }
        }
    }


def install_plugin(repo_dir: Path, target_dir: Path) -> None:
    """Copy plugin bundle to target_dir and write resolved mcp_config.json."""
    target_dir.mkdir(parents=True, exist_ok=True)
    for item in PLUGIN_ITEMS:
        src = repo_dir / item
        dst = target_dir / item
        if not src.exists():
            continue
        if src.is_dir():
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(
                src,
                dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
            )
        else:
            shutil.copy2(src, dst)

    cfg = _resolve_mcp_config(target_dir)
    (target_dir / "mcp_config.json").write_text(
        json.dumps(cfg, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"Installed Telemetry HUD to: {target_dir}")
    print(f"Configured MCP command: {cfg['mcpServers']['hud']['command']}")
    print("Reload plugins or restart Antigravity, then ask: 'Open Telemetry HUD'")


def uninstall_plugin(target_dir: Path) -> None:
    """Remove installed plugin directory."""
    if not target_dir.exists():
        print(f"Nothing to uninstall: {target_dir} does not exist.")
        return
    shutil.rmtree(target_dir)
    print(f"Uninstalled Telemetry HUD from: {target_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall Telemetry HUD plugin")
    parser.add_argument(
        "--target",
        type=Path,
        default=_default_target(),
        help="Target plugin directory (default: ~/.gemini/config/plugins/telemetry-hud)",
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Uninstall the plugin from --target",
    )
    args = parser.parse_args()
    repo_dir = Path(__file__).resolve().parent
    if args.uninstall:
        uninstall_plugin(args.target)
    else:
        install_plugin(repo_dir, args.target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
