#!/usr/bin/env python3
"""Negative control for tests/test_spec_redirect.py (cycle 52).

A test that passes first time is not evidence. This builds a SHADOW COPY of the
package and puts back the old behaviour, one half of the fix at a time, then
runs the real test inside that copy and requires it to FAIL:

  M1  root base is the typed address, not the address that answered
      (the ref goes to the wrong host — this is the original defect)
  M2  the redirect is not recorded, so nothing tells the user about it
      (the compile is right but silent — the fix's other half removed)
  M3  the ref target's own redirect is ignored when caching it
      (nested redirects resolve one hop too early)

M0 (unmutated copy) must PASS first: otherwise a mutation "fails" for a
reason that has nothing to do with the mutation.

The test is run with cwd = shadow copy and PYTHONPATH = shadow copy, because
`python -m` puts cwd first in sys.path — cycle 46 got a control that protected
nothing by forgetting this.
"""
import pathlib
import tempfile
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SHADOW = pathlib.Path(tempfile.gettempdir()) / "specpack_redirect_ref_mutant"
MUTATIONS = [
    (
        "M1 ref base is the typed address",
        "specpack/specload.py",
        'root = final_url(path) if is_url(path) else os.path.abspath(path)',
        'root = path if is_url(path) else os.path.abspath(path)',
        "root base reverted to the typed address",
    ),
    (
        "M2 the redirect is never reported",
        "specpack/compile.py",
        "    from .specload import fetch_target\n"
        "    moved = fetch_target(args.spec) if is_url(args.spec) else None\n"
        "    if moved and moved != args.spec:\n",
        "    from .specload import fetch_target\n"
        "    moved = fetch_target(args.spec) if is_url(args.spec) else None\n"
        "    if False:\n",
        "redirect note removed (fix still correct, but silent)",
    ),
    (
        "M3 a ref target's own redirect is ignored",
        "specpack/compile.py",
        "            real = final_url(url)\n"
        "            self._docs[url] = doc\n"
        "            if real != url:\n"
        "                self._docs[real] = doc\n"
        "                return real, doc\n",
        "            self._docs[url] = doc\n",
        "nested redirect base removed",
    ),
    (
        "M4 a root $ref hop is joined against the typed address",
        "specpack/specload.py",
        "        elif remote:\n"
        "            target = urllib.parse.urljoin(root, ref.split(\"#\", 1)[0])",
        "        elif remote:\n"
        "            target = urllib.parse.urljoin(path, ref.split(\"#\", 1)[0])",
        "root-hop base reverted to the typed address",
    ),
    (
        "M5 the manifest hash names the intermediate hop",
        "specpack/specload.py",
        "        if is_url(path) and is_url(root):\n"
        "            _FETCHED_SHA.setdefault(path, None)\n"
        "            if _FETCHED_SHA.get(root):\n"
        "                _FETCHED_SHA[path] = _FETCHED_SHA[root]\n",
        "",
        "compiled-bytes hash removed",
    ),
    (
        "M6 a nested file's own refs resolve at the root document",
        "specpack/compile.py",
        "            base = here if is_url(here) else self.root_path\n"
        "            target_url = urllib.parse.urljoin(base, file_part)",
        "            target_url = urllib.parse.urljoin(self.root_path, file_part)",
        "ref base reverted to the root document",
    ),
]


def build_shadow():
    if SHADOW.exists():
        # Cycle 79: rmtree of a 29 MB tree can raise Directory not empty when a
        # concurrent writer adds a file mid-walk (measured: CRASH in
        # negative_control_spec_redirect.py under the parallel runner, exit 0
        # when run alone). Retry instead of dying on it.
        for _ in range(3):
            try:
                shutil.rmtree(SHADOW)
                break
            except OSError:
                time.sleep(0.2)
    SHADOW.mkdir(parents=True)
    for name in ("specpack", "tests", "pyproject.toml"):
        src = ROOT / name
        dst = SHADOW / name
        if src.is_dir():
            # `node_modules` (29 MB under tests/ts_client) is never opened by
            # test_spec_redirect.py -- it runs python only -- and copying it made
            # this control both slow and racy. Exclude it by name.
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                "__pycache__", "node_modules"))
        else:
            shutil.copy2(src, dst)


def run_test():
    return subprocess.run(
        [sys.executable, "tests/test_spec_redirect.py"],
        cwd=str(SHADOW),
        env={"PYTHONPATH": str(SHADOW), "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, timeout=300,
    )


def main():
    build_shadow()

    print("== M0 unmutated shadow copy must PASS ==")
    r = run_test()
    tail = [l for l in r.stdout.splitlines() if "/" in l and "passed" in l]
    if r.returncode != 0:
        print("NEGATIVE CONTROL BROKEN: the unmutated copy does not pass,")
        print("so a mutation's failure would prove nothing.")
        print(r.stdout[-1500:])
        print(r.stderr[-800:])
        return 1
    print(f"   ok: {tail[-1] if tail else r.stdout.strip().splitlines()[-1]}")

    failures = 0
    for name, relpath, old, new, written in MUTATIONS:
        build_shadow()
        target = SHADOW / relpath
        text = target.read_text()
        if old not in text:
            print(f"   CONTROL BROKEN: anchor for {name} not found in {relpath}")
            failures += 1
            continue
        target.write_text(text.replace(old, new, 1))
        print(f"\n== {name} ==")
        print(f"   {written}")
        r = run_test()
        if r.returncode == 0:
            print("   NEGATIVE CONTROL FAILED: the test passed on the mutated code")
            failures += 1
            continue
        failed = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
        print(f"   caught: {len(failed)} failing check(s)")
        for line in failed[:4]:
            print(f"     {line.strip()[:160]}")

    print()
    if failures:
        print(f"NEGATIVE CONTROL FAILED: {failures} mutation(s) not caught")
        return 1
    print(f"NEGATIVE CONTROL PASSED: {len(MUTATIONS)}/{len(MUTATIONS)} mutations caught")
    return 0


if __name__ == "__main__":
    sys.exit(main())
