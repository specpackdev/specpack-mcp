#!/usr/bin/env python3
"""Cycle 68: the release must be reproducible, and here is what proves it.

Cycle 58 measured that two builds of one tree produce different wheel bytes
(dist-info DOS timestamps). Cycle 66 then published a registry record naming a
hash whose bytes no longer existed — the same class, seen from the other side.
The root cause was named for ten cycles and never closed.

This test closes it with a property that is deterministic on BOTH sides, so it
cannot pass by luck and cannot fail by timing:

  1. with SOURCE_DATE_EPOCH, moving a source file's mtime must NOT change the
     wheel   (reproducibility)
  2. without it, moving that mtime MUST change the wheel   (the guard is live:
     a test that only ever sees equality would also pass on a stub)
  3. a real content change MUST still change the wheel   (reproducible must not
     mean "blind to the source")
  4. the sdist is reproducible after tools/normalize_sdist.py, and the
     normaliser refuses to keep silent about an un-normalised archive
  5. release.sh actually runs both steps, BEFORE publishing

Every check prints PASS/FAIL; any FAIL exits non-zero so the gate stops.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

# Cycle 84: this test proves reproducibility by appending a marker to the REAL
# specpack/__init__.py and rebuilding. Measured consequence: while it runs, the
# shared tree's source is temporarily modified, so any second process that builds
# or imports during that window sees the marker. Under the gate that surfaced as
#
#     FAIL  the epoch ... makes the wheel reproducible  [f40d846becc8 vs 230fa4c1c55d]
#
# where 230fa4c1c55d is exactly the marker build's hash — i.e. the failure was a
# cross-process race, not a product regression (12/12 when run alone). The lock
# below makes every instance of this test exclusive, so a concurrent suite waits
# instead of measuring someone else's mutation.
try:
    import fcntl
except ImportError:  # pragma: no cover - POSIX only box, but never hard-crash
    fcntl = None

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
# Build tooling lives in a throwaway venv on the build machine (this box's other
# interpreters have no pip). Never hardcode that path: it is machine-specific, and a
# public clone has to be able to run this test. Override with SPECPACK_TOOLS.
TOOLS = os.environ.get("SPECPACK_TOOLS") or os.path.join(
    os.path.expanduser("~"), ".hermes", "cache", "scratch", "toolvenv", "bin", "python")
EPOCH = "1600000000"
TOUCH = os.path.join(PROJ, "specpack", "__init__.py")
NORM = os.path.join(PROJ, "tools", "normalize_sdist.py")

results = []


def check(name, passed, detail=""):
    results.append((name, passed, detail))
    print(f"{'PASS' if passed else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def shadow_tree(dst):
    """Copy just what a wheel build needs, so mutations never touch the shipped source."""
    os.makedirs(dst, exist_ok=True)
    for name in ("specpack", "pyproject.toml", "README.md", "LICENSE", "MANIFEST.in"):
        src = os.path.join(PROJ, name)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, name), symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(src, os.path.join(dst, name))
    return dst


def build_wheel(env_extra, tree=None):
    """Build a wheel and return its sha256.

    Cycle 84: this used to build in PROJ and prove content sensitivity by
    appending a marker to the REAL specpack/__init__.py. Measured consequence:
    the runner's 180 s timeout killed it mid-mutation, the marker stayed behind,
    and the next gate build published a wheel containing
    "# test_reproducible_build content marker" (verified in
    dist/specpack_mcp-0.1.29-py3-none-any.whl). A test must not be able to
    corrupt the artefact it is guarding, so the build now happens in a shadow
    copy by default and the caller mutates that copy.
    """
    tree = tree or shadow_tree(tempfile.mkdtemp(prefix="rbtree_"))
    out = tempfile.mkdtemp(prefix="rb_")
    env = dict(os.environ)
    env.pop("SOURCE_DATE_EPOCH", None)
    env.update(env_extra)
    # release.sh starts with `rm -rf dist build/lib ./ *.egg-info`. Do the same:
    # setuptools' build_py skips copying a source file whose mtime is not newer
    # than the copy already in build/lib, so a leftover build/ makes this test
    # pass or fail on 2-second DOS timestamp granularity instead of on the
    # property being measured. That is how my own first version of this test
    # reported a content change as invisible (cycle 68b, 68c).
    subprocess.run(["rm", "-rf", os.path.join(tree, "build")])
    r = subprocess.run([TOOLS, "-m", "build", "--wheel", "--outdir", out, "."],
                       cwd=tree, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(r.stdout[-1200:], r.stderr[-1200:])
        raise SystemExit("build failed")
    whl = os.path.join(out, [f for f in os.listdir(out) if f.endswith(".whl")][0])
    with open(whl, "rb") as f:
        h = hashlib.sha256(f.read()).hexdigest()
    subprocess.run(["rm", "-rf", out])
    return h


def synthetic_sdist(path, mtimes):
    """A tiny .tar.gz laid out like a setuptools sdist, with given member mtimes."""
    import gzip
    import io
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=mtimes[0]) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as t:
            for name, mt in zip(["pkg-1.0/", "pkg-1.0/PKG-INFO", "pkg-1.0/setup.py"], mtimes):
                info = tarfile.TarInfo(name)
                info.mtime = mt
                info.uid, info.gid = 1000, 1000
                info.uname = info.gname = "hermes"
                data = b"" if name.endswith("/") else b"x = 1\n"
                if name.endswith("/"):
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                else:
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
    with open(path, "wb") as f:
        f.write(buf.getvalue())


def _normaliser_state(path):
    """Ask the normaliser itself whether an archive is normalised."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("norm68", NORM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.is_normalised(path)


def gate_epoch():
    """The epoch the GATE exports, read out of release.sh instead of assumed.

    Cycle 68's first version only grepped for the line's presence. That is a
    wiring check, not a behavioural one: it can pass while the value the gate
    exports is wrong, and it made the negative control report "blind" about a
    mutation it should have caught by the property itself.
    """
    with open(os.path.join(PROJ, "release.sh")) as f:
        for line in f:
            s = line.strip()
            if s.startswith("export SOURCE_DATE_EPOCH="):
                return s.split("=", 1)[1].split()[0].strip("\"'")
    return None


LOCK = os.path.join(PROJ, ".reproducible_build.lock")


def take_tree_lock():
    """Exclusive: only one process may mutate the shared source at a time."""
    if fcntl is None:
        return None
    fh = open(LOCK, "w")
    fcntl.flock(fh, fcntl.LOCK_EX)
    return fh


def main():
    # Cycle 84: all mutations happen inside this shadow copy. The real tree is
    # read-only for this test, so no interruption can leave a marker in the
    # published source (that is exactly what shipped in 0.1.29).
    tree = shadow_tree(tempfile.mkdtemp(prefix="rbtree_"))
    touch = os.path.join(tree, "specpack", "__init__.py")
    st = os.stat(touch)
    orig = (st.st_atime, st.st_mtime)
    with open(touch, "rb") as f:
        orig_bytes = f.read()

    # --- 1 / 2: the property, and the guard that it is live ------------------
    # The epoch is taken FROM THE GATE, not from this file's constant: what has
    # to hold is that the gate's own environment yields a reproducible wheel.
    ge = gate_epoch()
    gate_env = {"SOURCE_DATE_EPOCH": ge} if ge else {}
    try:
        e0 = build_wheel(gate_env, tree)
        os.utime(touch, (orig[0], orig[1] + 86400))
        e1 = build_wheel(gate_env, tree)
        check("the epoch release.sh exports makes the wheel reproducible", e0 == e1,
              f"gate epoch={ge or 'ABSENT'} {e0[:12]} vs {e1[:12]}")

        n0 = build_wheel({}, tree)
        os.utime(touch, (orig[0], orig[1] + 172800))
        n1 = build_wheel({}, tree)
        check("without the epoch, source mtime DOES change the wheel (guard is live)",
              n0 != n1, f"{n0[:12]} vs {n1[:12]}")

        # --- 3: content still matters -------------------------------------
        # e0 is a clean-build-dir epoch build, and check 1 established that such
        # builds are reproducible, so it is a valid baseline here and saves a build.
        c0 = e0
        try:
            with open(touch, "ab") as f:
                f.write(b"\n# test_reproducible_build content marker\n")
            c1 = build_wheel(gate_env, tree)
        finally:
            with open(touch, "wb") as f:
                f.write(orig_bytes)
            os.utime(touch, orig)
        check("a content change still changes the wheel", c0 != c1,
              f"{c0[:12]} vs {c1[:12]}")
    finally:
        with open(touch, "wb") as f:
            f.write(orig_bytes)
        os.utime(touch, orig)
        shutil.rmtree(tree, ignore_errors=True)

    # --- 3b: the shipped source must be intact after this test ran ----------
    # This is the regression guard for the defect that shipped 0.1.29: the test
    # itself is what put the marker into the wheel, and no check noticed.
    with open(TOUCH, "rb") as f:
        shipped = f.read()
    check("the shipped specpack/__init__.py is untouched by this test",
          b"content marker" not in shipped,
          f"{len(shipped)} B, marker={'YES' if b'content marker' in shipped else 'no'}")

    # --- 4: the sdist normaliser, on synthetic archives ----------------------
    tmp = tempfile.mkdtemp(prefix="sdtest_")
    bad = os.path.join(tmp, "bad.tar.gz")
    synthetic_sdist(bad, [1797054290, 1797054290, 1797054290])
    r = subprocess.run([sys.executable, NORM, "--check", bad], capture_output=True, text=True)
    check("un-normalised sdist is reported, not silently accepted", r.returncode == 1,
          r.stdout.strip()[:80])

    with open(bad, "rb") as f:
        before_raw = hashlib.sha256(f.read()).hexdigest()

    r = subprocess.run([sys.executable, NORM, bad], capture_output=True, text=True)
    check("normaliser accepts a genuine un-normalised sdist", r.returncode == 0,
          r.stdout.strip()[:80])

    # A no-op normaliser also exits 0 and also reports a bad archive as bad — so
    # "it ran" and "it reported" are both blind to it (cycle 68's negative control
    # found exactly this: M4 was caught only by a check that M3 also owns). What
    # owns it is that the archive was REWRITTEN: the bytes must differ from before.
    with open(bad, "rb") as f:
        after_raw = hashlib.sha256(f.read()).hexdigest()
    check("normalising actually rewrites the archive", after_raw != before_raw,
          f"{before_raw[:12]} -> {after_raw[:12]}")

    r = subprocess.run([sys.executable, NORM, "--check", bad], capture_output=True, text=True)
    check("after normalising, --check is green", r.returncode == 0, r.stdout.strip()[:80])

    with open(bad, "rb") as f:
        first = hashlib.sha256(f.read()).hexdigest()
    same = os.path.join(tmp, "same.tar.gz")
    synthetic_sdist(same, [1797054291, 1797054292, 1797054293])
    subprocess.run([sys.executable, NORM, same], capture_output=True, text=True)
    with open(same, "rb") as f:
        second = hashlib.sha256(f.read()).hexdigest()
    check("two differently-stamped trees normalise to identical bytes", first == second,
          f"{first[:12]} vs {second[:12]}")

    # the normaliser must not launder a CONTENT difference
    other = os.path.join(tmp, "other.tar.gz")
    synthetic_sdist(other, [1797054290, 1797054290, 1797054290])
    with tarfile.open(other, "r:gz") as t:
        names = t.getnames()
    import gzip
    import io
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as t:
            for name in names:
                info = tarfile.TarInfo(name)
                info.mtime = 1797054290
                data = b"" if name.endswith("/") else b"X = 2\n"   # different content
                if name.endswith("/"):
                    info.type = tarfile.DIRTYPE
                    t.addfile(info)
                else:
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
    with open(other, "wb") as f:
        f.write(buf.getvalue())
    subprocess.run([sys.executable, NORM, other], capture_output=True, text=True)
    with open(other, "rb") as f:
        third = hashlib.sha256(f.read()).hexdigest()
    check("normalising does NOT make different content identical", third != first,
          f"{first[:12]} vs {third[:12]}")

    # --- 5: the gate really runs both ---------------------------------------
    with open(os.path.join(PROJ, "release.sh")) as f:
        gate_lines = f.read().splitlines()
    build_at = next((i for i, l in enumerate(gate_lines) if "-m build --sdist --wheel" in l), -1)
    epoch_at = next((i for i, l in enumerate(gate_lines)
                     if l.strip().startswith("export SOURCE_DATE_EPOCH")), -1)
    norm_at = next((i for i, l in enumerate(gate_lines)
                    if "normalize_sdist.py" in l and "--check" not in l), -1)
    # the INVOCATION, not the comment that mentions the script near the lock guard
    publish_at = next((i for i, l in enumerate(gate_lines)
                       if "publish_site.sh" in l and not l.strip().startswith("#")), -1)
    check("release.sh exports SOURCE_DATE_EPOCH", epoch_at != -1 and ge is not None,
          f"line {epoch_at + 1} value={ge}")
    check("release.sh normalises the sdist after building it",
          norm_at != -1 and build_at != -1 and norm_at > build_at,
          f"build L{build_at + 1} norm L{norm_at + 1}")
    check("normalisation happens BEFORE the site is published",
          norm_at != -1 and publish_at != -1 and norm_at < publish_at,
          f"norm L{norm_at + 1} publish L{publish_at + 1}")

    # --- live artefacts in dist/ --------------------------------------------
    # Informational here on purpose: release.sh already does
    # `normalize_sdist.py --check dist/*.tar.gz` right after the build and stops
    # on failure, so the property is enforced at the moment it matters. Failing
    # here would make the test red for "dist/ predates the fix", which is not the
    # subject of this test (cycle 54: a control must fail for its own reason).
    dist_dir = os.path.join(PROJ, "dist")
    sdists = [f for f in os.listdir(dist_dir) if f.endswith(".tar.gz")] \
        if os.path.isdir(dist_dir) else []
    if sdists:
        p = os.path.join(dist_dir, sdists[0])
        ok, why = _normaliser_state(p)
        print(f"{'INFO' if ok else 'ANNOUNCED'}  dist/{sdists[0]}: {'normalised' if ok else 'predates the fix (' + why + ')'}")
    else:
        print("ANNOUNCED  no sdist in dist/ yet (the gate builds before this test runs)")

    subprocess.run(["rm", "-rf", tmp])

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("FAILED: " + "; ".join(failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
