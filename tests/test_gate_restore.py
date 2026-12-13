#!/usr/bin/env python3
"""The shipped guard block, executed verbatim, must restore a failed publish.

Why this exists (cycle 58). tools/site_guard.py passing its own tests says the
tool works; it says nothing about whether release.sh uses it. Trimming the full
gate for a sandbox was tried first and rejected: it is slow and the trimming
itself becomes the thing under test (my first two attempts failed on my own
`syntax error`, not on the product).

So this test does something narrower and more honest: it reads release.sh,
extracts the guard region *between its own markers*, and runs those exact lines
in bash, followed by a synthetic publish-and-fail. No copy of the logic, no
re-typed trap.

Two structural checks come first, because verbatim execution of a block that is
placed in the wrong order would still be worthless:
  * the snapshot is taken BEFORE the first publish_site.sh call in release.sh
  * the trap is installed BEFORE that snapshot
"""
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GATE = os.path.join(ROOT, "release.sh")
ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def state(root):
    out = {}
    for dirpath, _d, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


src = open(GATE, encoding="utf-8").read()
code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))

BEGIN = "# --- published-tree guard"
guard_start = src.find(BEGIN)
guard_body_start = src.find("\n", guard_start) + 1
# The guard region ends at its own closing `fi` (the SPECPACK_SKIP_SITE_GUARD
# block), not at the first marker inside it: slicing mid-`if` produced an
# unterminated block, and bash's syntax error made every later check vacuous.
guard_end = src.find("SPECPACK_SNAPSHOT_TAKEN=1", guard_body_start)
guard_end = src.find("\n", src.find("fi", guard_end)) + 1
check("release.sh carries the published-tree guard", guard_start != -1)
block = src[guard_body_start:guard_end]
# Counting `if`/`fi` is too crude (comments and `--from` contain them); let the
# shell itself say whether what we are about to run is a complete script.
_syntax = tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False)
_syntax.write(block)
_syntax.close()
_r = subprocess.run(["bash", "-n", _syntax.name], capture_output=True, text=True)
check("the extracted region parses as a complete bash block",
      _r.returncode == 0 and len(block) > 200,
      (_r.stderr or "syntax ok").strip()[:100])

# --- structural: order inside the gate --------------------------------
first_publish = code.find("publish_site.sh")
trap_at = code.find("trap site_restore EXIT")
snapshot_call = code.find("site_guard.py\" snapshot")
check("the restore trap is installed before the first publish call",
      trap_at != -1 and first_publish != -1 and trap_at < first_publish,
      f"trap@{trap_at} publish@{first_publish}")
check("the snapshot is taken before the first publish call",
      snapshot_call != -1 and first_publish != -1 and snapshot_call < first_publish,
      f"snapshot@{snapshot_call} publish@{first_publish}")
check("the guard can be disabled for a sandbox run",
      "SPECPACK_SKIP_SITE_GUARD" in code)
check("the block we are about to execute really installs the trap",
      "trap site_restore EXIT" in block, f"{len(block)} chars")

# --- behavioural: run the shipped block, then fail after publishing ---
tmp = tempfile.mkdtemp(prefix="gate58_block_")
home = os.path.join(tmp, "home")
gen = os.path.join(home, "genesis")
www = os.path.join(gen, "www")
dl = os.path.join(www, "downloads")
os.makedirs(dl)
shutil_tool = os.path.join(tmp, "site_guard.py")
import shutil
shutil.copy2(os.path.join(ROOT, "tools", "site_guard.py"), shutil_tool)

with open(os.path.join(dl, "specpack_mcp-0.1.19-py3-none-any.whl"), "wb") as f:
    f.write(b"PREVIOUS-WHEEL" * 64)
with open(os.path.join(dl, "SHA256SUMS"), "w", encoding="utf-8") as f:
    f.write("0ldhash  specpack_mcp-0.1.19-py3-none-any.whl\n")
with open(os.path.join(www, "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>previous 0.1.19</html>")
before = state(www)

# The shipped block, with the one thing it cannot know in a sandbox: where the
# tool lives ($PROJ). Everything else is byte-for-byte release.sh.
runner = "\n".join([
    "set -uo pipefail",
    'PROJ="%s"' % os.path.dirname(shutil_tool),
    'PROJ="%s"' % tmp,
    block.replace('"$PROJ/tools/site_guard.py"',
                  '"%s"' % shutil_tool),
    "",
    '# --- synthetic publish, exactly what publish_site.sh does to the tree ---',
    'rm -f "$SITE"/downloads/*.whl "$SITE"/downloads/SHA256SUMS',
    'printf NEWWHEEL > "$SITE/downloads/specpack_mcp-0.1.20-py3-none-any.whl"',
    'printf "newhash  specpack_mcp-0.1.20-py3-none-any.whl" > "$SITE/downloads/SHA256SUMS"',
    'printf "<html>0.1.20</html>" > "$SITE/index.html"',
    'echo "== synthetic publish done =="',
    "",
    '# --- a late check goes red ---',
    'echo "late check failed" >&2',
    'exit 1',
])
sh = os.path.join(tmp, "run.sh")
with open(sh, "w", encoding="utf-8") as f:
    f.write(runner)
os.chmod(sh, os.stat(sh).st_mode | stat.S_IEXEC)

env = dict(os.environ, HOME=home,
           SPECPACK_SITE_SNAPSHOT=os.path.join(home, ".snap"))
r = subprocess.run(["bash", sh], env=env, capture_output=True, text=True)
out = (r.stdout or "") + (r.stderr or "")

check("the runner published before failing", "synthetic publish done" in out)
check("the shipped block restored the tree byte-for-byte",
      state(www) == before,
      f"{len(before)} files before, {len(state(www))} after")
check("the failed release's wheel is gone",
      not any("0.1.20" in n for n in state(www)), sorted(os.listdir(dl)))
check("the previous release's wheel is back",
      any("0.1.19" in n for n in os.listdir(dl)), os.listdir(dl))
check("the page holds the previous version again",
      "previous 0.1.19" in open(os.path.join(www, "index.html"),
                                encoding="utf-8").read())
check("the block reports the restore on stderr",
      "byte-identical to its pre-gate state again" in (r.stderr or ""),
      ((r.stderr or "").strip().splitlines() or [""])[-1][:110])
check("the runner still exits non-zero (a failed gate never looks green)",
      r.returncode != 0, f"exit={r.returncode}")

# --- the same run with the guard disabled must leave the tree changed --
home2 = os.path.join(tmp, "home2")
gen2 = os.path.join(home2, "genesis")
www2 = os.path.join(gen2, "www")
dl2 = os.path.join(www2, "downloads")
os.makedirs(dl2)
with open(os.path.join(dl2, "specpack_mcp-0.1.19-py3-none-any.whl"), "wb") as f:
    f.write(b"PREVIOUS-WHEEL" * 64)
with open(os.path.join(www2, "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>previous 0.1.19</html>")
before2 = state(www2)
env2 = dict(env, HOME=home2, SPECPACK_SKIP_SITE_GUARD="1",
            SPECPACK_SITE_SNAPSHOT=os.path.join(home2, ".snap"))
r2 = subprocess.run(["bash", sh], env=env2, capture_output=True, text=True)
check("with the guard disabled the tree DOES change (control for the above)",
      state(www2) != before2, f"{sorted(state(www2))}")

# --- a gate killed with SIGTERM must restore too ----------------------
# The owner's loop and a session end deliver SIGTERM; exit 143 goes through
# the same EXIT trap. (SIGKILL cannot run a trap at all — named in STATE.md.)
home3 = os.path.join(tmp, "home3")
gen3 = os.path.join(home3, "genesis")
www3 = os.path.join(gen3, "www")
dl3 = os.path.join(www3, "downloads")
os.makedirs(dl3)
with open(os.path.join(dl3, "specpack_mcp-0.1.19-py3-none-any.whl"), "wb") as f:
    f.write(b"PREVIOUS-WHEEL" * 64)
with open(os.path.join(www3, "index.html"), "w", encoding="utf-8") as f:
    f.write("<html>previous 0.1.19</html>")
before3 = state(www3)

# Same shipped block, but the synthetic publish is followed by a sleep, so a
# signal can arrive while the tree is already replaced.
#
# Cycle 79: this block used to `sleep 60` and then `p.wait(timeout=60)` — two
# independent 60-second clocks racing each other, and it failed 4 out of 5 runs
# on an idle box (measured: only the very first of five runs went green). The
# verdict depended on which clock won, not on the product. Worse, it inspected
# the tree AFTER the process had exited, i.e. after the deferred EXIT trap had
# already restored it — so on the runs where it did reach the check, the claim
# it was asserting could not be observed at all.
#
# The property is "bash DEFERS the EXIT trap while a foreground command runs".
# It is observable only while bash is still blocked in that command, so the
# check has to sample DURING the deferral, not after the process exits.
#
# Cycle 79 measured this three ways before writing it down (bash 5.2.21):
#   - `sleep 20` in the foreground, SIGTERM to bash: bash is STILL ALIVE 4s
#     later and no trap has run. Deferral is real.
#   - after the foreground command returns, the EXIT trap runs and restores.
#   - the previous version of this check sampled the tree AFTER p.wait(), i.e.
#     after the deferred trap had already restored it, and expected the tree to
#     still be the unpublished one. That assertion could only pass when the run
#     was killed before the trap fired, which is why it flapped 4 runs in 5 —
#     and its own `sleep 60` raced `p.wait(timeout=60)`, two clocks deciding the
#     verdict. Both are gone: one clock, one window, sampled once.
runner3 = "\n".join([
    "set -uo pipefail",
    'PROJ="%s"' % tmp,
    block.replace('"$PROJ/tools/site_guard.py"', '"%s"' % shutil_tool),
    'printf NEWWHEEL > "$SITE/downloads/specpack_mcp-0.1.20-py3-none-any.whl"',
    'printf "<html>0.1.20</html>" > "$SITE/index.html"',
    'echo "== published, waiting for a signal =="',
    # Cycle 79: the marker must come from INSIDE the blocking command. When the
    # test broke out of the read loop on an echo that preceded `sleep`, the
    # SIGTERM could land in the gap before `sleep` started — bash then ran the
    # trap at once and the run flapped 1 in 6 even after the other two races
    # were removed. `sh -c 'echo …; sleep 8'` closes that gap by construction.
    'sh -c \'echo "== in the foreground command =="; sleep 8\'',
])
sh3 = os.path.join(tmp, "run3.sh")
with open(sh3, "w", encoding="utf-8") as f:
    f.write(runner3)
env3 = dict(env, HOME=home3, SPECPACK_SKIP_SITE_GUARD="0",
            SPECPACK_SITE_SNAPSHOT=os.path.join(home3, ".snap"))
p = subprocess.Popen(["bash", sh3], env=env3, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, text=True)
saw = False
for line in p.stdout:
    if "in the foreground command" in line:
        saw = True
        break
check("the signalled run really published before the signal arrived", saw)
if saw:
    p.terminate()          # SIGTERM, exactly what a supervisor sends
    # Sample inside the deferral window: bash must still be blocked in `sleep`.
    time.sleep(0.6)
    alive = p.poll() is None
    changed = state(www3) != before3
    check("bash is still alive after SIGTERM while a foreground command runs",
          alive, f"exit={p.poll()} — bash exited instead of deferring the trap")
    check("bash defers the EXIT trap while a foreground command runs",
          changed, "tree was already restored during the deferral window")
try:
    p.wait(timeout=90)
except subprocess.TimeoutExpired:
    p.kill()
    p.wait()
# Once bash leaves the foreground command, the deferred trap does run — and
# that is the reason the `recover` step below is a belt-and-braces, not the
# only defence: a SIGKILL leaves no trap at all.
check("the deferred trap restores the tree once the command returns",
      state(www3) == before3,
      f"exit={p.returncode}, tree still holds the unpublished release")

# --- recovery: the next gate must undo that uncommitted publish --------
# This is the part that actually closes the window above. A hard-killed gate
# leaves no trap and no chance to run one; the next run has to notice.
rec = subprocess.run([sys.executable, shutil_tool, "recover",
                      "--site", www3, "--from", os.path.join(home3, ".snap")],
                     capture_output=True, text=True)
check("the next run's recover step exits 0", rec.returncode == 0,
      (rec.stdout or rec.stderr).strip().splitlines()[-1][:110])
check("recovery restores the tree the killed gate left replaced",
      state(www3) == before3, f"{sorted(state(www3))}")
check("recovery says out loud that the previous publish was uncommitted",
      "UNCOMMITTED" in (rec.stderr or ""), (rec.stderr or "").strip()[:90])

# --- and a committed snapshot is NOT rolled back ----------------------
# Otherwise a green run would undo its own good publish on the next start.
snap_dir = os.path.join(home3, ".snap")
cm = subprocess.run([sys.executable, shutil_tool, "commit", "--from", snap_dir],
                    capture_output=True, text=True)
check("committing a snapshot succeeds", cm.returncode == 0,
      (cm.stdout or cm.stderr).strip()[:90])
# now publish over it again, then recover: must leave the NEW bytes alone
with open(os.path.join(dl3, "specpack_mcp-0.1.21-py3-none-any.whl"), "wb") as f:
    f.write(b"GREEN-RELEASE" * 32)
green_state = state(www3)
rec2 = subprocess.run([sys.executable, shutil_tool, "recover",
                       "--site", www3, "--from", snap_dir],
                      capture_output=True, text=True)
check("recover leaves a committed publish untouched", state(www3) == green_state,
      (rec2.stdout or "").strip()[:90])
check("recover reports it found nothing to do after a commit",
      "nothing to recover" in (rec2.stdout or ""), (rec2.stdout or "").strip()[:80])

print(f"\n{ok}/{ok + fail} checks passed")
sys.exit(0 if fail == 0 else 1)
