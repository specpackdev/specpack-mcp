"""`specpack --version` must answer, from the installed console script.

Cycle 59 published the public repo and recorded this as the first thing a reader
hits after `pip install .`:

    $ specpack --version
    unknown command: --version          (exit 2)

`--help` worked, so the CLI was "fine"; the single command that tells a person
which build they installed did not exist. This test drives the real console
script in a subprocess (not `main()` in-process) because the whole point is what
a stranger sees, and imports-vs-entry-point is exactly where this class hides.

Checks:
  1. `specpack --version` exits 0
  2. stdout is `specpack <version>` and nothing else
  3. the printed version equals the module's __version__
  4. it equals what `initialize` advertises as serverInfo.version
  5. `-V` and `version` behave the same
  6. negative control: the pre-cycle-60 dispatch (no --version branch) must FAIL,
     so this test is not a restatement of the code it guards

Run: python3 tests/test_cli_version.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.environ.get("SPECPACK_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from specpack import __version__  # noqa: E402

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""))


def run(cmd, argv, timeout=60):
    p = subprocess.run([cmd] + argv, capture_output=True, text=True, timeout=timeout,
                       env={**os.environ, "PYTHONPATH": ROOT})
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def main():
    cli = shutil.which("specpack")
    if cli:
        print(f"    (using the installed console script: {cli})")
    else:
        # fall back to the module entry point, which is the same dispatch
        cli = sys.executable
    prefix = [] if shutil.which("specpack") else ["-m", "specpack"]

    rc, out, err = run(cli, prefix + ["--version"])
    check("`specpack --version` exits 0", rc == 0, f"exit={rc} stderr={err[:120]}")
    check("stdout is `specpack <version>`", re.fullmatch(r"specpack \S+", out) is not None, repr(out))
    printed = out.split()[-1] if out else ""
    check("printed version == module __version__", printed == __version__, f"{printed!r} != {__version__!r}")

    for alias in ("-V", "version"):
        rc2, out2, _ = run(cli, prefix + [alias])
        check(f"`specpack {alias}` answers identically", rc2 == 0 and out2 == out, f"exit={rc2} {out2!r}")

    # 4. the same number the MCP client is told, from a real initialize
    tmp = tempfile.mkdtemp(prefix="cliver60_")
    with open(os.path.join(tmp, "manifest.json"), "w") as f:
        json.dump({"title": "v", "version": "1", "operation_count": 1,
                   "base_url": "http://127.0.0.1:1", "security_schemes": {}}, f)
    with open(os.path.join(tmp, "operations.jsonl"), "w") as f:
        f.write(json.dumps({"id": "a/get", "m": "GET", "p": "/a", "url": "http://127.0.0.1:1/a",
                            "s": "a", "params": [], "tags": []}) + "\n")
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
    p = subprocess.run([sys.executable, "-m", "specpack.mcp_server", tmp], input=req,
                       capture_output=True, text=True, timeout=90,
                       env={**os.environ, "PYTHONPATH": ROOT})
    line = next((l for l in p.stdout.splitlines() if '"serverInfo"' in l), "")
    wire = ""
    if line:
        try:
            wire = json.loads(line)["result"]["serverInfo"]["version"]
        except Exception:  # noqa: BLE001
            wire = ""
    check("initialize's serverInfo.version == the printed version", wire == printed,
          f"wire {wire!r} vs cli {printed!r}")

    # 6. negative control: remove the --version branch and require the test to fail
    src = os.path.join(ROOT, "specpack", "cli.py")
    shadow = tempfile.mkdtemp(prefix="cliver_ctl_")
    shutil.copytree(os.path.join(ROOT, "specpack"), os.path.join(shadow, "specpack"))
    text = open(src, encoding="utf-8").read()
    mutant = re.sub(
        r'\n    if cmd in \("-V", "--version", "version"\):\n(?:.*\n)*?        return 0\n',
        "\n", text, count=1)
    check("control: the mutant actually lost the branch", mutant != text)
    open(os.path.join(shadow, "specpack", "cli.py"), "w", encoding="utf-8").write(mutant)
    p = subprocess.run([sys.executable, "-m", "specpack", "--version"],
                       capture_output=True, text=True, timeout=60,
                       cwd=shadow, env={**os.environ, "PYTHONPATH": shadow})
    check("control: pre-fix dispatch FAILS the version check",
          p.returncode != 0 or not re.fullmatch(r"specpack \S+", p.stdout.strip()),
          f"exit={p.returncode} out={p.stdout.strip()[:80]!r}")
    shutil.rmtree(shadow, ignore_errors=True)

    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\n{passed}/{len(checks)} checks passed")
    print("CLI VERSION: OK" if passed == len(checks) else "CLI VERSION: FAILED")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
