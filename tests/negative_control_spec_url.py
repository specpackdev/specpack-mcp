#!/usr/bin/env python3
"""Negative control for cycle 51: the URL-input test must go RED on the old code.

`tests/test_spec_url.py` passed 25/25 on its first run, and the project's own
LESSONS file says that is the moment to distrust it. So this control does not
inspect the test's text — it reconstructs the OLD behaviour in a shadow copy of
the package and re-runs the real test against it. If the test still passes, the
test proves nothing and this control fails loudly.

Mutations, each a separate half of the change (cycle 49: one mutation can hide
another's regression):

  1. `is_url` answers False  -> the CLI is back to treating every argument as a
     local path, i.e. the original `spec file not found: https://...`
  2. fetches are refused     -> URL input exists but the network is never used
  3. same-origin rule is off -> cross-origin refs get fetched (the side effect
     the fix deliberately prevents)

Run: python3 tests/negative_control_spec_url.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST = os.path.join(ROOT, "tests", "test_spec_url.py")
PY = sys.executable

FAILS = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (("  [%s]" % detail) if detail else ""))
    if not ok:
        FAILS.append(name)


def shadow_copy(dst):
    """Copy the package source into `dst` so mutations never touch the tree."""
    shutil.copytree(os.path.join(ROOT, "specpack"), os.path.join(dst, "specpack"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(os.path.join(ROOT, "tests"), os.path.join(dst, "tests"),
                    ignore=shutil.ignore_patterns("__pycache__", "corpus"))
    return dst


def run_test(root):
    env = dict(os.environ)
    env["PYTHONPATH"] = root
    p = subprocess.run([PY, os.path.join(root, "tests", "test_spec_url.py")],
                       cwd=root, env=env, capture_output=True, text=True, timeout=300)
    tail = [l for l in p.stdout.strip().splitlines() if "passed" in l]
    return p.returncode, (tail[-1] if tail else p.stdout.strip()[-200:])


def mutate(path, old, new, count=1):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if text.count(old) < 1:
        raise SystemExit(f"anchor not found in {path}: {old[:60]!r}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace(old, new, count))


def main():
    # 0. Sanity: the unmutated shadow copy must PASS. Otherwise every mutation
    #    below "fails" for the wrong reason and proves nothing (cycle 34).
    base = tempfile.mkdtemp(prefix="nc51_base_")
    shadow_copy(base)
    rc, tail = run_test(base)
    check("baseline shadow copy passes", rc == 0, f"rc={rc} {tail}")
    shutil.rmtree(base, ignore_errors=True)

    # 1. `is_url` False: back to "everything is a local path".
    d = tempfile.mkdtemp(prefix="nc51_m1_")
    shadow_copy(d)
    mutate(os.path.join(d, "specpack", "specload.py"),
           'return isinstance(path, str) and path.lower().startswith(("http://", "https://"))',
           'return False')
    rc, tail = run_test(d)
    check("mutation 1 (is_url -> False) is caught", rc != 0, f"rc={rc} {tail}")
    shutil.rmtree(d, ignore_errors=True)

    # 2. URL input accepted, but the fetch never happens.
    d = tempfile.mkdtemp(prefix="nc51_m2_")
    shadow_copy(d)
    mutate(os.path.join(d, "specpack", "specload.py"),
           "    remote = is_url(path)\n    if remote:\n        text = fetch_document_text(path)",
           "    remote = is_url(path)\n    if remote:\n        raise SpecLoadError(f\"spec file not found: {path}\")")
    rc, tail = run_test(d)
    check("mutation 2 (URL never fetched) is caught", rc != 0, f"rc={rc} {tail}")
    shutil.rmtree(d, ignore_errors=True)

    # 3. Same-origin rule removed: a third-party ref would be fetched.
    d = tempfile.mkdtemp(prefix="nc51_m3_")
    shadow_copy(d)
    mutate(os.path.join(d, "specpack", "compile.py"),
           "    return (ua.scheme, ua.netloc) == (ub.scheme, ub.netloc) and bool(ua.netloc)",
           "    return True")
    rc, tail = run_test(d)
    check("mutation 3 (cross-origin fetch allowed) is caught", rc != 0, f"rc={rc} {tail}")
    shutil.rmtree(d, ignore_errors=True)

    # 4. The honest 404 message removed: the original false wording returns.
    d = tempfile.mkdtemp(prefix="nc51_m4_")
    shadow_copy(d)
    mutate(os.path.join(d, "specpack", "specload.py"),
           'f"cannot fetch {url}: HTTP {exc.code} {exc.reason}{hint}"',
           'f"spec file not found: {url}"')
    rc, tail = run_test(d)
    check("mutation 4 (false 'file not found' message) is caught", rc != 0, f"rc={rc} {tail}")
    shutil.rmtree(d, ignore_errors=True)

    print()
    if FAILS:
        print(f"NEGATIVE CONTROL BROKEN: {len(FAILS)} mutation(s) not caught: {FAILS}")
        return 1
    print("4/4 mutations caught — tests/test_spec_url.py can fail, so its pass means something")
    return 0


if __name__ == "__main__":
    sys.exit(main())
