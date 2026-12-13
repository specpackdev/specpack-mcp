#!/usr/bin/env python3
"""Can tests/test_site_guard.py go red? Prove it, on a shadow copy.

Why this exists (cycle 58): the test above passed 15/15 on the first run, and
this project's rule since cycle 24 is that a verifier which has never failed is
not evidence. Each mutation below reverts one half of the guard, and the test
must fail — for the right check, not by crashing on an unrelated line.

The shadow tree keeps the real layout (`root/tools/site_guard.py`,
`root/tests/test_site_guard.py`) because the test derives ROOT from its own
path. First the unmutated copy must PASS: otherwise "the mutant is caught"
could just mean the harness is broken.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOL = os.path.join(ROOT, "tools", "site_guard.py")
TEST = os.path.join(HERE, "test_site_guard.py")


def shadow(tmp, name):
    root = os.path.join(tmp, name)
    os.makedirs(os.path.join(root, "tools"))
    os.makedirs(os.path.join(root, "tests"))
    shutil.copy2(TEST, os.path.join(root, "tests"))
    return root


def run_shadow(root):
    r = subprocess.run([sys.executable, os.path.join(root, "tests", "test_site_guard.py")],
                       capture_output=True, text=True, cwd=root)
    fails = [l for l in (r.stdout or "").splitlines() if l.startswith("FAIL")]
    return r.returncode, fails, (r.stdout or "") + (r.stderr or "")


def write_tool(root, src):
    p = os.path.join(root, "tools", "site_guard.py")
    with open(p, "w", encoding="utf-8") as f:
        f.write(src)
    return p


src = open(TOOL, encoding="utf-8").read()
tmp = tempfile.mkdtemp(prefix="negctl_guard58_")
ok = bad = 0

# --- baseline: the unmutated guard must pass --------------------------
base = shadow(tmp, "base")
write_tool(base, src)
rc, fails, out = run_shadow(base)
if rc == 0 and not fails:
    ok += 1
    print("PASS baseline copy passes (the harness is sound)")
    print("    ", [l for l in out.splitlines() if "checks passed" in l])
else:
    bad += 1
    print("FAIL baseline copy does not pass — controls below would prove nothing")
    print(out[-1500:])
    sys.exit(1)

MUTANTS = [
    # M1: restore never removes the files the run added -> stale new release
    #     survives a red gate, which is the exact defect this cycle closes.
    (("M1 restore leaves files the run created"),
     '        if rel not in want and rel not in SOURCE_FILES:\n            os.unlink(os.path.join(site, rel))\n            removed.append(rel)',
     '        if rel not in want and rel not in SOURCE_FILES:\n            removed.append(rel)',
     "the new release's file is gone after restore"),
    # M2: restore removes but never writes bytes back -> the old release is
    #     destroyed, i.e. the state the probe measured before the fix.
    ("M2 restore removes but does not put bytes back",
     '        shutil.copy2(os.path.join(src, "files", rel), target)',
     '        pass',
     "the previous release's file is back"),
    # M3: restore does not verify what it wrote -> a corrupted snapshot gets
    #     installed while the tool prints success. Only the tamper check can
    #     see this, and that is the point: it must be the one that fires.
    (("M3 restore does not verify the result"),
     '    now = read_state(site)\n    # The comparison must ignore source files too',
     '    now = want\n    # The comparison must ignore source files too',
     "a corrupted snapshot makes restore FAIL"),
    # M4: snapshot records a manifest but copies no bytes -> restore cannot
    #     possibly bring anything back.
    ("M4 snapshot records names but not bytes",
     '        shutil.copy2(os.path.join(site, rel), target)',
     '        open(target, "wb").close()',
     "snapshot of an existing tree succeeds"),
    # M5 (cycle 86): a SOURCE file must survive a restore. This is the defect
    #     that actually cost work: index.template.html lives inside www/, so a
    #     neighbouring red gate mirrored the pre-gate copy back over a correct
    #     edit — twice in cycle 83 and twice more in cycle 86 — while the log
    #     said "restored, verified by sha256". The mutation restores source files
    #     like any other, and the check that must catch it is the one that edits
    #     the template before restoring.
    ("M5 restore overwrites source files too",
     '    for rel, meta in want.items():\n        if rel in SOURCE_FILES:',
     '    for rel, meta in want.items():\n        if False:',
     "a source file edited during the run survives the restore"),
]

for label, old, new, must_fail in MUTANTS:
    if old not in src:
        bad += 1
        print(f"FAIL {label}: mutation anchor not found (fix moved)")
        continue
    root = shadow(tmp, re.sub(r"\W+", "_", label)[:24])
    write_tool(root, src.replace(old, new, 1))
    rc, fails, out = run_shadow(root)
    named = [l for l in fails if must_fail in l]
    if rc != 0 and named:
        ok += 1
        print(f"PASS {label} -> {len(fails)} checks failed, incl. the one that must: {must_fail!r}")
        for l in fails[:3]:
            print("      ", l[:140])
    else:
        bad += 1
        print(f"FAIL {label}: NOT caught by {must_fail!r} (rc={rc}, "
              f"{len(fails)} failing checks)")
        for l in fails[:6]:
            print("      ", l[:140])
        if not fails:
            print(out[-700:])

print(f"\n{ok}/{ok + bad} mutation checks behaved correctly")
sys.exit(0 if bad == 0 else 1)
