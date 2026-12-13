#!/usr/bin/env python3
"""Launch-path test: does the *documented* client config actually work?

Every earlier test drove the server from this repo's cwd. A real MCP client does
not: Claude Desktop spawns with cwd=$HOME, Cursor with the project root. So the
config a user copies must survive a foreign cwd. This test takes the entry that
`specpack config` prints and launches it exactly like a client would — own cwd,
own env, JSON-RPC over stdin — and fails if anything about that path breaks.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def specpack(*args, cwd=PROJ, python=sys.executable):
    return subprocess.run(
        [python, "-c", "import sys;from specpack.cli import main;sys.exit(main())", *args],
        cwd=cwd, text=True, capture_output=True, timeout=60,
        env=dict(os.environ, PYTHONPATH=PROJ),
    )


def drive(command, args, cwd, requests, timeout=60):
    """Spawn exactly as an MCP client does: command, args, its own cwd."""
    p = subprocess.run(
        [command, *args], cwd=cwd, text=True, capture_output=True, timeout=timeout,
        input="\n".join(json.dumps(r) for r in requests) + "\n",
        env=dict(os.environ, PYTHONPATH=PROJ),
    )
    out = [json.loads(l) for l in (p.stdout or "").splitlines() if l.strip()]
    return p, out


BASE = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "client", "version": "1"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
     "params": {"name": "specpack_search", "arguments": {"query": "list widgets"}}},
]

# specpack is installed as a console script in the release venv; fall back to
# `python -m` style invocation when running from a source tree.
SPECPACK = shutil.which("specpack")
print(f"specpack executable: {SPECPACK or '(not on PATH — using sys.executable shim)'}")

tmp = tempfile.mkdtemp(prefix="specpack_client_")
index = os.path.join(tmp, "mcp-widgets")
b = specpack("compile", os.path.join(HERE, "tiny_spec.json"), "-o", index)
check("compile tiny spec", b.returncode == 0, b.stderr[:300])

# ---------------------------------------------------------------- config output
print("\n[1] `specpack config` prints absolute, client-safe JSON")
c = specpack("config", index, "--name", "widgets")
check("config exits 0", c.returncode == 0, c.stderr[:300])
try:
    cfg = json.loads(c.stdout)
    ok_json = True
except Exception as exc:  # noqa: BLE001
    cfg, ok_json = {}, False
    print(f"      json error: {exc}")
check("config stdout is valid JSON on its own", ok_json)
entry = (cfg.get("mcpServers") or {}).get("widgets") or {}
check("entry names the server", "widgets" in (cfg.get("mcpServers") or {}), str(cfg)[:200])
# Cycle 16: the bare name "specpack" was the defect. A GUI client does not
# inherit the shell PATH, so `command: "specpack"` dies with ENOENT there.
# The printed command must be runnable without relying on PATH.
cmd = entry.get("command") or ""
check("command is not a bare name (GUI clients have no PATH)", not cmd == "specpack",
      f"command={cmd!r}")
check("command is absolute", os.path.isabs(cmd), f"command={cmd!r}")
check("command exists on disk", os.path.isfile(cmd) or cmd == sys.executable,
      f"command={cmd!r}")
check("index path is absolute", os.path.isabs((entry.get("args") or ["", "", ""])[-1]),
      str(entry.get("args")))
check("config mentions the cwd reason", "working directory" in (c.stderr or "").lower(),
      (c.stderr or "")[:200])
check("config mentions the PATH reason", "path" in (c.stderr or "").lower(),
      (c.stderr or "")[:200])

# ---------------------------------------------------- the documented config, live
print("\n[2] launch the printed config from a foreign cwd ($HOME)")
home = os.path.expanduser("~")
cmd = entry.get("command", "specpack")
args = list(entry.get("args") or [])
# Cycle 78: `config` itself falls back to `<python> -m specpack serve <dir>` when
# no console script is on PATH. This branch used to prepend `-m specpack` on top
# of whatever was printed, so a clone without an activated venv ran
# `python -m specpack -m specpack serve ...` -> "unknown command: -m" and five
# checks went red for a correct product.
#
# Cycle 79: the guard for that fix compared `cmd == sys.executable`, and those
# two strings are the SAME file spelled differently: `config` prints the
# normalized path (`.../venv/bin/python`) while `sys.executable` keeps the
# `../` the caller used (`.../repo/../venv/bin/python`). The equality was
# therefore false in every clone, the shim was added on top of an entry that
# already asked for `-m specpack`, and the reader saw the original failure.
# Ask the question the branch actually means: does the printed entry already
# run the package as a module, and is the program it names on disk?
runs_module = args[:2] == ["-m", "specpack"]
have_program = bool(cmd) and os.path.isabs(cmd) and os.path.exists(cmd)
if not SPECPACK and not runs_module and not have_program:
    # Source-tree run: the entry points at a real console script only when the
    # package is installed. Shim it, but keep the args the entry printed, so the
    # `serve <abs path>` contract is still what is exercised.
    cmd = sys.executable
    args = ["-m", "specpack", *args]
p, out = drive(cmd, args, home, BASE)
check("server exits cleanly", p.returncode == 0, (p.stderr or "")[-400:])
check("no traceback in stderr", "Traceback" not in (p.stderr or ""), (p.stderr or "")[-300:])
check("3 responses for 3 requests", len(out) == 3, f"got {len(out)}: {p.stdout[:300]}")
init = out[0].get("result", {}) if out else {}
check("initialize names the index", "Widgets" in (init.get("instructions") or ""),
      str(init)[:200])
tools = (out[1].get("result", {}) or {}).get("tools", []) if len(out) > 1 else []
check("exactly 3 tools", len(tools) == 3, str([t.get("name") for t in tools]))
text = json.dumps(out[2]) if len(out) > 2 else ""
check("search over JSON-RPC returns matches", "total_matches" in text, text[:300])

# --------------------------------------- the printed entry under a GUI-like env
print("\n[2b] launch the printed config with the PATH a GUI client gives it")
# This is the cycle-16 defect: the entry used to say `command: "specpack"`, which
# resolves from a shell and fails with ENOENT when Claude Desktop / Cursor spawn
# it from an icon. Proving it here means the regression cannot come back.
gui_env = dict(os.environ, PATH="/usr/bin:/bin", PYTHONPATH=PROJ)
gui_attempt = subprocess.run(
    [cmd, *args], cwd=home, text=True, capture_output=True, timeout=60,
    input=json.dumps(BASE[0]) + "\n", env=gui_env,
) if not SPECPACK else subprocess.run(
    [entry.get("command"), *entry.get("args")], cwd=home, text=True,
    capture_output=True, timeout=60, input=json.dumps(BASE[0]) + "\n", env=gui_env)
check("starts with no venv on PATH", '"serverInfo"' in (gui_attempt.stdout or ""),
      f"exit={gui_attempt.returncode} stderr={(gui_attempt.stderr or '')[:200]}")
check("no ENOENT under a GUI PATH", "No such file or directory" not in (gui_attempt.stderr or ""),
      (gui_attempt.stderr or "")[:200])

# --------------------------------------------------- failures must be explained
print("\n[3] a wrong path fails with a sentence, not a traceback")


def failing(args_, label, must_say):
    if SPECPACK:
        cmd_, args2 = SPECPACK, args_
    else:
        cmd_ = sys.executable
        args2 = ["-c", "import sys;from specpack.cli import main;sys.exit(main())", *args_]
    p, out = drive(cmd_, args2, home, BASE[:1])
    err = (p.stderr or "")
    check(f"{label}: exit 1", p.returncode == 1, f"exit {p.returncode}")
    check(f"{label}: no traceback", "Traceback" not in err, err[-300:])
    check(f"{label}: says what to do", must_say in err.lower(), err[:300])
    return p


failing(["serve", os.path.join(tmp, "does-not-exist")],
        "missing dir", "absolute path")
failing(["serve", tmp], "not an index", "manifest.json")

empty = os.path.join(tmp, "empty")
os.makedirs(empty, exist_ok=True)
failing(["serve", empty], "empty dir", "not a specpack index")

# damaged manifest: valid JSON structure, garbage content
damaged = os.path.join(tmp, "damaged")
shutil.copytree(index, damaged)
with open(os.path.join(damaged, "manifest.json"), "w", encoding="utf-8") as f:
    f.write("{not json")
failing(["serve", damaged], "corrupt manifest", "rebuild")

# missing operations file
broken = os.path.join(tmp, "broken")
shutil.copytree(index, broken)
os.remove(os.path.join(broken, "operations.jsonl"))
failing(["serve", broken], "missing operations", "incomplete")

# ------------------------------------------------ bare `specpack-mcp` has usage
print("\n[4] bare invocation prints usage, never a traceback")
p, _ = drive(sys.executable, ["-c", "import sys;from specpack.mcp_server import main;sys.exit(main())"],
             home, [])
check("no-arg exit 2", p.returncode == 2, f"exit {p.returncode}")
check("usage mentions compile", "specpack compile" in (p.stderr or ""), (p.stderr or "")[:200])

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
