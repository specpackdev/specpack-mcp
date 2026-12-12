#!/usr/bin/env python3
"""The "Try it" block on the landing page must run as printed, by a stranger.

Cycle 44. The block on https://specpack.web.app was:

    pip install "<host>/downloads/<alias>.whl"
    pip install pyyaml
    specpack compile openapi.yaml -o ./mcp-api
    specpack config ./mcp-api --name api

Measured in a clean venv, empty directory, exactly as printed:

    specpack: spec file not found: openapi.yaml      exit 1

`openapi.yaml` is the reader's file; a first-time visitor has none, and the page
never said where to get one. The one block a visitor is invited to execute died
on its second useful line. This is the fourth cycle in a row (41: dead URL,
42: a filename pip rejects, 43: a checksum promise the served file made
impossible) where the product was fine and the instruction beside it was not.

What this test does, and why it is not another existence check:
  1. It renders the page with a LOCAL base URL, so the block is taken from the
     template that ships, placeholders substituted.
  2. It serves the rendered www/ tree over HTTP on loopback.
  3. It runs the block's lines verbatim with bash -e in an EMPTY directory, with
     a fresh venv, from a cwd that is not the source tree.
  4. It then drives a real MCP stdio session against the index the block built.
So every file the block names must exist and be reachable at the URL printed.

The negative control (tests/negative_control_firstrun.py) restores the old
block and requires this test to fail.
"""
import http.server
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading

ROOT = pathlib.Path(__file__).resolve().parent.parent
GENESIS = ROOT.parent.parent
WWW = GENESIS / "www"
TEMPLATE = WWW / "index.template.html"
DOWNLOADS = WWW / "downloads"

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        fails.append(name)


def block_lines(html):
    """The <pre><code> block directly under the 'Try it' heading."""
    m = re.search(r"<h2>Try it</h2>.*?<pre><code>(.*?)</code></pre>", html, re.S)
    if not m:
        return []
    text = m.group(1)
    text = text.replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return [ln.rstrip() for ln in text.split("\n") if ln.strip()]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def main():
    tpl = TEMPLATE.read_text(encoding="utf-8")
    # The block must not name a version-literal artifact (cycle 42/43 class:
    # a pinned name rots on the next release and 404s for the reader).
    hard = re.findall(r"specpack_mcp-\d[^\s\"'<>)]*", tpl)
    check("Try-it block pins no versioned filename", not hard, f"found {hard}")

    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), lambda *a, **kw: Quiet(*a, directory=str(WWW), **kw))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    sys.path.insert(0, str(GENESIS))
    rendered = tpl.replace("{{BASE}}", base)
    for ph in ("{{ALIAS}}",):
        alias = "specpack_mcp-0.0.0-py3-none-any.whl"
        rendered = rendered.replace(ph, alias)
    rendered = re.sub(r"\{\{ALIAS_SHA\}\}", "0" * 64, rendered)
    rendered = re.sub(r"\{\{TAR\}\}", "specpack_mcp-x.tar.gz", rendered)
    rendered = re.sub(r"\{\{WHL_SIZE\}\}", "0 B", rendered)
    rendered = re.sub(r"\{\{TAR_SIZE\}\}", "0 B", rendered)

    lines = block_lines(rendered)
    check("page has a non-empty Try-it block", len(lines) >= 3, f"{len(lines)} lines")

    work = pathlib.Path(tempfile.mkdtemp(prefix="firstrun44-"))
    try:
        run_dir = work / "empty"
        run_dir.mkdir()
        venv = work / "venv"
        subprocess.run(["/usr/bin/python3", "-m", "venv", str(venv)],
                       check=True, capture_output=True)
        env = dict(os.environ)
        env["VIRTUAL_ENV"] = str(venv)
        env["PATH"] = f"{venv / 'bin'}:{env['PATH']}"

        script = work / "block.sh"
        script.write_text("set -e\n" + "\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run(["/bin/bash", str(script)], cwd=str(run_dir),
                           env=env, capture_output=True, text=True, timeout=300)
        out = (r.stdout + r.stderr).strip()
        check("the printed block runs verbatim in an empty directory (bash -e)",
              r.returncode == 0,
              f"rc={r.returncode}: " + " | ".join(out.splitlines()[-4:]))

        index = run_dir / "mcp-widgets"
        check("the block's own spec compiled to an index",
              (index / "manifest.json").exists(),
              f"no manifest in {index}")

        cfg = None
        try:
            cfg = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError):
            pass
        check("specpack config printed pasteable JSON", isinstance(cfg, dict),
              "no JSON object in output")
        if isinstance(cfg, dict):
            entry = (cfg.get("mcpServers") or {}).get("widgets")
            check("client entry is absolute and points at the built index",
                  bool(entry) and os.path.isabs(entry["command"])
                  and os.path.isabs(entry["args"][-1]),
                  f"{entry}")

        # The index the block builds must actually serve: real stdio session.
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "t", "version": "1"}}}
        call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "specpack_search",
                           "arguments": {"query": "restock a widget"}}}
        sess = subprocess.run([str(venv / "bin" / "specpack"), "serve", str(index)],
                              input=json.dumps(init) + "\n" +
                                    json.dumps({"jsonrpc": "2.0",
                                                "method": "notifications/initialized"}) + "\n" +
                                    json.dumps(call) + "\n",
                              capture_output=True, text=True, timeout=60, cwd=str(run_dir))
        replies = [json.loads(l) for l in sess.stdout.splitlines() if l.startswith("{")]
        by_id = {r.get("id"): r for r in replies}
        check("a real MCP session against the index the block built answers tools/call",
              2 in by_id and "result" in by_id[2], sess.stdout[-200:])
        if 2 in by_id:
            text = by_id[2]["result"]["content"][0]["text"]
            check("search on the example spec finds the restock operation",
                  "widgets_restock" in text, text[:160])
        info = (by_id.get(1, {}).get("result", {}) or {}).get("instructions", "")
        check("server names the example spec it was compiled from",
              "Widgets API" in info, info[:120])
    finally:
        srv.shutdown()
        shutil.rmtree(work, ignore_errors=True)

    print(f"\n{checks - len(fails)}/{checks} checks passed")
    if fails:
        print("FAILURES:")
        for f in fails:
            print("  -", f)
        return 1
    print("PAGE FIRST-RUN BLOCK RUNS AS PRINTED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
