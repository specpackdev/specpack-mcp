#!/usr/bin/env python3
"""Negative control: the Try-it block test must FAIL on the cycle-43 page.

What it restores is the exact block that was published before this cycle:

    pip install "<host>/downloads/<alias>.whl"
    pip install pyyaml
    specpack compile openapi.yaml -o ./mcp-api
    specpack config ./mcp-api --name api

Two separate defects are hidden in it, and this control proves the test catches
both, not just whichever one happens to trip first:

  A. `openapi.yaml` is the reader's own file. A first-time visitor has none, so
     the block dies on the compile line.
  B. even with a spec present, `curl -O` without `-f` writes the 404/HTML body
     to disk, and `specpack compile` then reports "not valid JSON" — the reader
     gets a confusing error from a file that looks downloaded.

Control runs against a copy of www/ so nothing published is touched: the
template is mutated, publish is re-rendered locally, the test is run on the
copy, and the assertion is that it exits non-zero for the right reason.
"""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
GENESIS = ROOT.parent.parent
WWW = GENESIS / "www"

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    print(f"  {'OK  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


OLD_BLOCK = """  <h2>Try it</h2>
  <pre><code>pip install "{{BASE}}/downloads/{{ALIAS}}"
pip install pyyaml
specpack compile openapi.yaml -o ./mcp-api
specpack config ./mcp-api --name api   # prints the client entry</code></pre>
"""

NEW_BLOCK_RE = re.compile(r"  <h2>Try it</h2>.*?</code></pre>\n", re.S)

work = pathlib.Path(tempfile.mkdtemp(prefix="negctl44-"))
try:
    test_src = (ROOT / "tests" / "test_firstrun_block.py").read_text(encoding="utf-8")

    def run_with(template_text, label, drop=()):
        gen = work / label
        (gen / "www" / "downloads").mkdir(parents=True)
        for f in (WWW / "downloads").iterdir():
            shutil.copy2(f, gen / "www" / "downloads" / f.name)
        for name in drop:
            (gen / "www" / "downloads" / name).unlink(missing_ok=True)
        (gen / "www" / "index.template.html").write_text(template_text, encoding="utf-8")
        script = gen / "t.py"
        script.write_text(test_src, encoding="utf-8")
        # The test resolves GENESIS as parents[2] of its own path; keep that shape.
        (gen / "projects" / "specpack" / "tests").mkdir(parents=True)
        shutil.copy2(script, gen / "projects" / "specpack" / "tests" / "t.py")
        r = subprocess.run([sys.executable, str(gen / "projects" / "specpack" / "tests" / "t.py")],
                           capture_output=True, text=True, timeout=400)
        return r

    tpl = (WWW / "index.template.html").read_text(encoding="utf-8")

    # 1. The shipped block must pass -- otherwise this control proves nothing.
    good = run_with(tpl, "good")
    check("current page passes the block test", good.returncode == 0,
          (good.stdout + good.stderr).strip().splitlines()[-1:])

    # 2. Defect A: the old block, with no spec shipped at all.
    old = NEW_BLOCK_RE.sub(OLD_BLOCK, tpl)
    check("control actually rewrote the block", old != tpl)
    a = run_with(old, "defect_a", drop=["widgets.json"])
    check("old block fails the test (no spec for a first-time reader)",
          a.returncode != 0, "test passed on the cycle-43 block")
    out_a = a.stdout + a.stderr
    check("failure names the missing-file cause, not a side effect",
          "spec file not found" in out_a or "block runs verbatim" in out_a,
          out_a.strip().splitlines()[-3:])

    # 3. Defect B, measured as a DIFFERENCE, not as a pass/fail that can be met
    #    by accident: serve a tree where widgets.json is absent, and run the
    #    download line both ways. Without -f curl writes the 404 body to the
    #    target name and `specpack compile` reports "not valid JSON" -- a file
    #    that looks downloaded and an error about the reader's own JSON. With
    #    -f the reader gets an HTTP error naming the status. The test must
    #    reject the first and accept the second.
    without_f = tpl.replace("curl -fsSO {{BASE}}/downloads/widgets.json",
                            "curl -O {{BASE}}/downloads/widgets.json")
    check("control can build the no--f variant", without_f != tpl)
    b = run_with(without_f, "defect_b", drop=["widgets.json"])
    out_b = b.stdout + b.stderr
    check("without -f the block fails and blames the reader's JSON, not the download",
          b.returncode != 0 and "not valid JSON" in out_b,
          out_b.strip().splitlines()[-3:])
    with_f = run_with(tpl, "defect_b_fixed", drop=["widgets.json"])
    out_f = with_f.stdout + with_f.stderr
    check("with -fsS the failure is curl's own HTTP error (the fix changes the message)",
          with_f.returncode != 0 and "curl: (22)" in out_f and "not valid JSON" not in out_f,
          out_f.strip().splitlines()[-3:])
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("NEGATIVE CONTROL OK: the block test fails on the old page")
