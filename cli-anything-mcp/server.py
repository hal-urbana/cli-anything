#!/usr/bin/env python3
"""
CLI-Anything MCP Server

Exposes the CLI-Anything framework as MCP tools so OpenClaw agents can:
  - Generate agent-native CLIs for any software (repo URL or local path)
  - List installed CLI-Anything CLIs
  - Execute any CLI-Anything command and get JSON output
  - Install a CLI-Anything harness from a local path
"""

import json
import os
import subprocess
import shutil
import sys
from pathlib import Path

import fastmcp

app = fastmcp.FastMCP("cli-anything")

CLI_HARNESS_BASE = Path(os.environ.get("CLI_ANYTHING_BASE", "/mnt/halsplayground/cli-anything"))


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _run(cmd: list[str], cwd=None, timeout=300) -> dict:
    """Run a subprocess and return structured output."""
    try:
        result = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout
        )
        return {
            "returncode": result.returncode,
            "stdout": result.stdout.strip(),
            "stderr": result.stderr.strip(),
            "success": result.returncode == 0,
        }
    except subprocess.TimeoutExpired:
        return {"returncode": -1, "stdout": "", "stderr": "Timed out", "success": False}
    except Exception as e:
        return {"returncode": -1, "stdout": "", "stderr": str(e), "success": False}


def _list_installed_clis() -> list[str]:
    """Return CLI-Anything commands installed on PATH."""
    found = []
    for p in os.environ.get("PATH", "").split(":"):
        d = Path(p)
        if d.is_dir():
            for f in d.iterdir():
                if f.name.startswith("cli-anything-") and f.is_file():
                    if f.name not in found:
                        found.append(f.name)
    return sorted(set(found))


# ─── MCP Tools ───────────────────────────────────────────────────────────────

@app.tool()
def cli_anything_list() -> str:
    """
    List all CLI-Anything CLIs currently installed and available on PATH.
    Returns a JSON array of CLI names (e.g. ["cli-anything-gimp", "cli-anything-libreoffice"]).
    """
    clis = _list_installed_clis()
    harness_dirs = []
    if CLI_HARNESS_BASE.is_dir():
        harness_dirs = [d.name for d in CLI_HARNESS_BASE.iterdir() if d.is_dir()]
    return json.dumps({
        "installed_on_path": clis,
        "harness_dirs": harness_dirs,
        "count": len(clis),
    }, indent=2)


@app.tool()
def cli_anything_generate(
    source: str,
    software_name: str = "",
    output_dir: str = "",
) -> str:
    """
    Generate a CLI-Anything harness for any software.

    Args:
        source: GitHub URL (e.g. https://github.com/GNOME/gimp) or local path to source code.
        software_name: Optional override for the CLI name (inferred from path if omitted).
        output_dir: Where to place the generated harness. Defaults to CLI_ANYTHING_BASE/<name>.

    Returns JSON with the harness location, install command, and CLI entry point.
    The caller (agent) should then run the harness phases as documented in HARNESS.md.
    This tool handles Phase 0 (source acquisition) and sets up the workspace.
    """
    # Phase 0: acquire source
    if source.startswith("http") or source.startswith("github.com"):
        if not source.startswith("http"):
            source = "https://" + source
        # Derive name from URL
        name = software_name or source.rstrip("/").split("/")[-1].lower()
        work_dir = Path(output_dir) if output_dir else CLI_HARNESS_BASE / name
        work_dir.mkdir(parents=True, exist_ok=True)
        clone_dir = work_dir / "source"
        if not clone_dir.exists():
            result = _run(["git", "clone", "--depth=1", source, str(clone_dir)], timeout=120)
            if not result["success"]:
                return json.dumps({"error": f"Clone failed: {result['stderr']}"})
        source_path = str(clone_dir)
    else:
        source_path = str(Path(source).expanduser().resolve())
        if not Path(source_path).exists():
            return json.dumps({"error": f"Source path not found: {source_path}"})
        name = software_name or Path(source_path).name.lower()
        work_dir = Path(output_dir) if output_dir else CLI_HARNESS_BASE / name

    harness_dir = work_dir / "agent-harness"
    harness_dir.mkdir(parents=True, exist_ok=True)

    # Copy HARNESS.md into the workspace for the agent to reference
    harness_md_src = Path(__file__).parent / "HARNESS.md"
    if harness_md_src.exists():
        shutil.copy(harness_md_src, harness_dir / "HARNESS.md")

    return json.dumps({
        "status": "workspace_ready",
        "software_name": name,
        "source_path": source_path,
        "harness_dir": str(harness_dir),
        "cli_name": f"cli-anything-{name}",
        "next_step": (
            f"Read {harness_dir}/HARNESS.md then implement Phases 1-7. "
            f"Source code is at {source_path}. "
            f"Create agent-harness under {harness_dir}."
        ),
        "install_command": f"cd {harness_dir} && pip install -e .",
        "verify_command": f"which cli-anything-{name}",
    }, indent=2)


@app.tool()
def cli_anything_execute(
    cli_name: str,
    args: str = "",
    json_output: bool = True,
    timeout: int = 60,
) -> str:
    """
    Execute a CLI-Anything command and return its output.

    Args:
        cli_name: The CLI to run (e.g. "cli-anything-gimp", "cli-anything-libreoffice").
        args: Space-separated arguments (e.g. "document new -o out.json --type writer").
        json_output: If True, appends --json flag for machine-readable output.
        timeout: Seconds before the command times out.

    Returns the command's stdout/stderr and return code.
    """
    cli_bin = shutil.which(cli_name)
    if not cli_bin:
        return json.dumps({
            "error": f"'{cli_name}' not found on PATH. Run cli_anything_install first.",
            "installed": _list_installed_clis(),
        })

    cmd = [cli_bin]
    if args:
        import shlex
        cmd += shlex.split(args)
    if json_output and "--json" not in cmd:
        cmd.append("--json")

    result = _run(cmd, timeout=timeout)

    # Try to parse stdout as JSON for cleaner embedding
    try:
        parsed = json.loads(result["stdout"])
        result["parsed_output"] = parsed
    except Exception:
        pass

    return json.dumps(result, indent=2)


@app.tool()
def cli_anything_install(
    harness_dir: str,
    editable: bool = True,
) -> str:
    """
    Install a CLI-Anything harness so its CLI command is available on PATH.

    Args:
        harness_dir: Path to the agent-harness directory containing setup.py.
        editable: Install in editable mode (pip install -e). Default True.

    Returns install result and the name of the installed CLI command.
    """
    p = Path(harness_dir).expanduser().resolve()
    if not p.exists():
        return json.dumps({"error": f"Directory not found: {p}"})
    if not (p / "setup.py").exists() and not (p / "pyproject.toml").exists():
        return json.dumps({"error": f"No setup.py or pyproject.toml in {p}"})

    cmd = [sys.executable, "-m", "pip", "install"]
    if editable:
        cmd.append("-e")
    cmd.append(str(p))

    result = _run(cmd, timeout=120)
    if result["success"]:
        # Find the new CLI command
        new_clis = _list_installed_clis()
        return json.dumps({
            "success": True,
            "installed_clis": new_clis,
            "output": result["stdout"][-500:] if len(result["stdout"]) > 500 else result["stdout"],
        }, indent=2)
    else:
        return json.dumps({"success": False, "error": result["stderr"]}, indent=2)


@app.tool()
def cli_anything_help(cli_name: str, subcommand: str = "") -> str:
    """
    Get the --help output from a CLI-Anything CLI (auto-discovery for agents).

    Args:
        cli_name: e.g. "cli-anything-gimp"
        subcommand: Optional subcommand path (e.g. "layer add")
    """
    cli_bin = shutil.which(cli_name)
    if not cli_bin:
        return json.dumps({"error": f"'{cli_name}' not found. Run cli_anything_install first."})

    cmd = [cli_bin]
    if subcommand:
        import shlex
        cmd += shlex.split(subcommand)
    cmd.append("--help")

    result = _run(cmd, timeout=15)
    return json.dumps({"help": result["stdout"] or result["stderr"]}, indent=2)


# ─── Entry point ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app.run(transport="stdio")
