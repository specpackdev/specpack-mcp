#!/usr/bin/env python3
"""The published wheel's hash must not depend on the shell's umask.

Cycle 69 recorded the wheel as reproducible under SOURCE_DATE_EPOCH, measured by
two builds of the same tree — but both ran under the same umask, so the
measurement could not see a mode-bit dependency. The zip records each member's
UNIX permission bits, copied from the files on disk: sources at mode 664 give
0664 in the archive, a 0022 builder gives 0644, and the same tree then hashes
differently (measured cycle 71: 07c5e12c… vs 4c527c94…, one differing field).

This asserts both halves, so neither can silently regress:
  1. release.sh actually runs the wheel normaliser, before publishing;
  2. a wheel built under two different umasks normalises to identical bytes.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.environ.get("SPECPACK_TOOLS", os.path.expanduser("~")) + "/.hermes/cache/scratch/toolvenv/bin/python"
if not os.path.exists(PY):
    PY = sys.executable
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")
results = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    results.append(ok)


# --- 1. the gate is wired, and wired in the right order --------------------
sh = open(os.path.join(ROOT, "release.sh")).read()
lines = sh.splitlines()


def line_of(pattern):
    for i, l in enumerate(lines, 1):
        if re.search(pattern, l) and not l.lstrip().startswith("#"):
            return i
    return None


norm = line_of(r"normalize_wheel\.py\s+dist/\*\.whl")
check("release.sh normalises the wheel after building it", norm is not None,
      f"norm L{norm}")
check("release.sh verifies the wheel with --check",
      line_of(r"normalize_wheel\.py\s+--check\s+dist/\*\.whl") is not None)
build = line_of(r"-m build --sdist --wheel")
check("normalisation runs after the build", norm and build and norm > build,
      f"build L{build} norm L{norm}")
publish = line_of(r"publish_site\.sh")
check("normalisation runs BEFORE the site is published",
      norm and publish and norm < publish, f"norm L{norm} publish L{publish}")

# --- 2. behaviour: two umasks must normalise to the same bytes ------------
# Build from an isolated copy: a build in the live project tree collides with a
# concurrent release gate's own build (shared build/ and *.egg-info/), which made
# the negative control score 3/4 mid-gate but 4/4 standalone.
WORK = tempfile.mkdtemp(prefix="wu_work_", dir=SCRATCH)
for name in ("specpack", "pyproject.toml", "README.md", "LICENSE", "EVIDENCE.md",
             "MANIFEST.in", "tools", "examples"):
    src = os.path.join(ROOT, name)
    dst = os.path.join(WORK, name)
    if os.path.isdir(src):
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    elif os.path.exists(src):
        shutil.copy2(src, dst)


def build_and_norm(umask):
    out = tempfile.mkdtemp(prefix="wu_", dir=SCRATCH)
    env = dict(os.environ, SOURCE_DATE_EPOCH="1600000000")
    r = subprocess.run(
        ["bash", "-c", f"umask {umask}; {PY} -m build --wheel --outdir {out} . >/dev/null 2>&1"],
        cwd=WORK, env=env)
    whls = [f for f in os.listdir(out) if f.endswith(".whl")]
    if r.returncode or not whls:
        return None, None
    p = os.path.join(out, whls[0])
    raw = hashlib.sha256(open(p, "rb").read()).hexdigest()
    n = subprocess.run([PY, os.path.join(ROOT, "tools/normalize_wheel.py"), p],
                       capture_output=True, text=True)
    if n.returncode:
        return raw, None
    return raw, hashlib.sha256(open(p, "rb").read()).hexdigest()


a_raw, a_norm = build_and_norm("0002")
b_raw, b_norm = build_and_norm("0022")
check("both umask builds produced a normalisable wheel",
      a_norm and b_norm, f"{str(a_norm)[:12]} / {str(b_norm)[:12]}")
check("normalised wheels are byte-identical across umasks",
      a_norm is not None and a_norm == b_norm, f"{str(a_norm)[:16]} vs {str(b_norm)[:16]}")
if a_raw and b_raw:
    print(f"  INFO  raw (un-normalised) hashes: {a_raw[:16]} vs {b_raw[:16]}"
          f"  {'differ (the defect this guards)' if a_raw != b_raw else 'same'}")

# --- 3. normalising an already-canonical wheel must be a NO-OP -------------
# Cycle 72: canonical_attr() wrote `mode << 16`, dropping setuptools' S_IFREG bit
# (0x81A40000 -> 0x01A40000). Every member of an already-correct wheel was therefore
# rewritten, and the published 0.1.23 wheel (which carries 0664, i.e. 0x81B40000) could
# never be regenerated: a rebuild gave 62d8c146…, normalising that gave 21921267… .
# A normalisation that changes bytes it should leave alone is not normalisation.
tmp0 = tempfile.mkdtemp(prefix="wu0_", dir=SCRATCH)
env0 = dict(os.environ, SOURCE_DATE_EPOCH="1600000000")
subprocess.run(["bash", "-c",
                f"umask 0022; {PY} -m build --wheel --outdir {tmp0} . >/dev/null 2>&1"],
               cwd=WORK, env=env0)
w0 = [f for f in os.listdir(tmp0) if f.endswith(".whl")]
if w0:
    p0 = os.path.join(tmp0, w0[0])
    first = hashlib.sha256(open(p0, "rb").read()).hexdigest()
    subprocess.run([PY, os.path.join(ROOT, "tools/normalize_wheel.py"), p0],
                   capture_output=True)
    second = hashlib.sha256(open(p0, "rb").read()).hexdigest()
    third = subprocess.run([PY, os.path.join(ROOT, "tools/normalize_wheel.py"), p0],
                           capture_output=True, text=True)
    step = hashlib.sha256(open(p0, "rb").read()).hexdigest()
    # idempotence: normalising twice must not keep moving the hash
    check("normalisation is idempotent (a second pass changes nothing)",
          second == step, f"{second[:16]} vs {step[:16]}")
    # and the canonical value must keep the file-type bits setuptools wrote
    with zipfile.ZipFile(p0) as z:
        lost = [i.filename for i in z.infolist()
                if not (i.external_attr & (0o170000 << 16))]
    check("normalised members keep their file type (S_IFREG/S_IFDIR)", not lost,
          f"{len(lost)} without a type" if lost else "all typed")

# --- 4. the normaliser must not change package content -------------------
if a_norm:
    p = os.path.join(SCRATCH, "wu_check.whl")
    # rebuild one wheel and confirm members survive normalisation unchanged
    tmp = tempfile.mkdtemp(prefix="wu3_", dir=SCRATCH)
    env = dict(os.environ, SOURCE_DATE_EPOCH="1600000000")
    subprocess.run(["bash", "-c",
                    f"umask 0022; {PY} -m build --wheel --outdir {tmp} . >/dev/null 2>&1"],
                   cwd=WORK, env=env)
    whls = [f for f in os.listdir(tmp) if f.endswith(".whl")]
    if whls:
        src = os.path.join(tmp, whls[0])
        with zipfile.ZipFile(src) as z:
            before = {n: hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist()}
        subprocess.run([PY, os.path.join(ROOT, "tools/normalize_wheel.py"), src],
                       capture_output=True)
        with zipfile.ZipFile(src) as z:
            after = {n: hashlib.sha256(z.read(n)).hexdigest() for n in z.namelist()}
        check("normalising leaves every member's bytes unchanged", before == after,
              f"{len(before)} members")

print()
passed = sum(1 for r in results if r)
print(f"{passed}/{len(results)} checks passed")
sys.exit(0 if passed == len(results) else 1)
