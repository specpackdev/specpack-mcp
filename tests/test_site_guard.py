#!/usr/bin/env python3
"""A failed gate must leave the published tree byte-identical to before it.

Why this exists (cycle 58). The gate publishes into the real
`~/genesis/www/downloads/` at release.sh:~444 and then runs about ten more
checks (page claims, first-run block, discoverability, multipliers, TS client,
Python 3.9, external refs, gate lock). If any of them goes red the gate exits
non-zero after it has already deleted the previous release from the local tree
and rendered a page for bytes the host does not serve.

Measured before the fix (probe58_publish_before_checks.py, real
publish_site.sh, throwaway HOME):

    host keeps serving       specpack_mcp-0.1.19-py3-none-any.whl  dacc9e5d...
    local tree after red     specpack_mcp-0.1.20-py3-none-any.whl  248fd953...
                             SHA256SUMS bbd4243c, widgets.json changed,
                             and the 0.1.19 files are GONE
    local tree == pre-gate   False

Every check below reads bytes on disk or the exit code of a real subprocess.
The first check is a positive control: an unmutated tree must compare
IDENTICAL, otherwise "restored" would only mean the comparison is broken.
"""
import hashlib
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GUARD = os.path.join(ROOT, "tools", "site_guard.py")
ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def run(*args):
    r = subprocess.run([sys.executable, GUARD, *args],
                       capture_output=True, text=True)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def state(root):
    """sha256 of every file under root, keyed by relative path."""
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def make_site(root, version):
    dl = os.path.join(root, "downloads")
    os.makedirs(dl, exist_ok=True)
    with open(os.path.join(dl, f"specpack_mcp-{version}-py3-none-any.whl"), "wb") as f:
        f.write(b"WHEEL" * 50)
    with open(os.path.join(dl, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write(f"deadbeef  specpack_mcp-{version}-py3-none-any.whl\n")
    with open(os.path.join(root, "index.html"), "w", encoding="utf-8") as f:
        f.write(f"<html>v{version}</html>")


tmp = tempfile.mkdtemp(prefix="test_guard58_")

# --- positive control: snapshot, no mutation, must compare identical ----
site = os.path.join(tmp, "site")
make_site(site, "0.1.19")
before = state(site)
snap = os.path.join(tmp, "snap")
rc, out = run("snapshot", "--site", site, "--to", snap)
check("snapshot of an existing tree succeeds", rc == 0,
      out.strip().splitlines()[0] if out.strip() else "")
rc, out = run("compare", "--site", site, "--from", snap)
check("an UNMUTATED tree compares identical (the positive control)",
      rc == 0 and "byte-identical" in out, out.strip().replace("\n", " "))
check("snapshotting does not modify the tree", state(site) == before)

# --- the measured defect: publish over it ------------------------------
with open(os.path.join(site, "downloads", "specpack_mcp-0.1.20-py3-none-any.whl"), "wb") as f:
    f.write(b"NEWWHEEL" * 50)
os.unlink(os.path.join(site, "downloads", "specpack_mcp-0.1.19-py3-none-any.whl"))
with open(os.path.join(site, "downloads", "SHA256SUMS"), "w", encoding="utf-8") as f:
    f.write("cafebabe  specpack_mcp-0.1.20-py3-none-any.whl\n")
with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>v0.1.20</html>")
rc, out = run("compare", "--site", site, "--from", snap)
check("a published-over tree is reported as differing, naming both versions",
      rc == 1 and "0.1.19" in out and "0.1.20" in out,
      out.strip().replace("\n", " ")[:160])

# --- restore returns exactly the old bytes ----------------------------
rc, out = run("restore", "--site", site, "--from", snap)
check("restore exits 0", rc == 0,
      out.strip().splitlines()[0] if out.strip() else "")
check("restored tree is byte-identical to the pre-gate state",
      state(site) == before)
check("the new release's file is gone after restore",
      "downloads/specpack_mcp-0.1.20-py3-none-any.whl" not in state(site))
check("the previous release's file is back",
      "downloads/specpack_mcp-0.1.19-py3-none-any.whl" in state(site))
check("SHA256SUMS holds the pre-gate hash again",
      open(os.path.join(site, "downloads", "SHA256SUMS"),
           encoding="utf-8").read().startswith("deadbeef"))
check("the page holds the pre-gate version again",
      "v0.1.19" in open(os.path.join(site, "index.html"), encoding="utf-8").read())

# --- a restore that cannot be verified must fail, not lie -------------
rc, out = run("restore", "--site", os.path.join(tmp, "nowhere"), "--from",
              os.path.join(tmp, "no_snap"))
check("restore without a snapshot refuses instead of inventing one",
      rc != 0 and "no snapshot" in out, out.strip().replace("\n", " ")[:120])

# --- empty tree -------------------------------------------------------
empty = os.path.join(tmp, "empty")
os.makedirs(empty)
snap2 = os.path.join(tmp, "snap2")
rc, out = run("snapshot", "--site", empty, "--to", snap2)
check("snapshot of an empty tree succeeds", rc == 0,
      out.strip().splitlines()[0] if out.strip() else "")
with open(os.path.join(empty, "stray.txt"), "w", encoding="utf-8") as f:
    f.write("left behind")
rc, out = run("restore", "--site", empty, "--from", snap2)
check("restore into an empty snapshot removes what the run created",
      rc == 0 and state(empty) == {}, f"rc={rc} files={sorted(state(empty))}")

# --- a tampered snapshot is caught, never installed silently ----------
site3 = os.path.join(tmp, "site3")
make_site(site3, "0.1.18")
snap3 = os.path.join(tmp, "snap3")
rc, out = run("snapshot", "--site", site3, "--to", snap3)
check("snapshot for the tamper case succeeds", rc == 0)
with open(os.path.join(snap3, "files", "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>corrupted</html>")
rc, out = run("restore", "--site", site3, "--from", snap3)
check("a corrupted snapshot makes restore FAIL rather than install it",
      rc != 0 and "MISMATCH" in out, out.strip().replace("\n", " ")[:140])

# --- a source file edited mid-run must SURVIVE the restore -------------
# Cycle 86: index.template.html lives inside www/ but is SOURCE, not output —
# render_site.py reads it to produce index.html. Measured cost of not knowing
# that: a neighbouring red gate restored the pre-gate copy over a correct edit
# twice in cycle 83 and twice in cycle 86, each time printing "restored,
# verified by sha256". Restoring output is the guard's job; reverting source
# is data loss.
site4 = os.path.join(tmp, "site4")
make_site(site4, "0.1.19")
with open(os.path.join(site4, "index.template.html"), "w", encoding="utf-8") as f:
    f.write("<html>template v1</html>")
snap4 = os.path.join(tmp, "snap4")
rc, out = run("snapshot", "--site", site4, "--to", snap4)
check("snapshot for the source-file case succeeds", rc == 0)
# the run edits the template (this is what a cycle does), then goes red
with open(os.path.join(site4, "index.template.html"), "w", encoding="utf-8") as f:
    f.write("<html>template v2 — the cycle's edit</html>")
# ...and the run also replaced published output with a newer release
with open(os.path.join(site4, "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>v0.1.20 rendered by the failed run</html>")
with open(os.path.join(site4, "downloads", "specpack_mcp-0.1.20-py3-none-any.whl"), "wb") as f:
    f.write(b"NEWWHEEL" * 50)
output_before = {k: v for k, v in state(site4).items()
                 if k != "index.template.html"}
rc, out = run("restore", "--site", site4, "--from", snap4)
edited = open(os.path.join(site4, "index.template.html"), encoding="utf-8").read()
check("a source file edited during the run survives the restore",
      rc == 0 and "v2" in edited,
      f"rc={rc} content={edited[:50]!r}")
output_after = {k: v for k, v in state(site4).items()
                if k != "index.template.html"}
check("published output is still restored around it",
      output_after.get("index.html") != output_before.get("index.html")
      and "0.1.19" in open(os.path.join(site4, "index.html"),
                           encoding="utf-8").read()
      and not os.path.exists(os.path.join(
          site4, "downloads", "specpack_mcp-0.1.20-py3-none-any.whl")),
      f"index.html={open(os.path.join(site4, 'index.html'), encoding='utf-8').read()[:30]!r}")
check("restore says it left the source file alone",
      "left 1 source file(s) alone" in out,
      out.strip().replace("\n", " ")[:120])

print(f"\n{ok}/{ok + fail} checks passed")
sys.exit(0 if fail == 0 else 1)
