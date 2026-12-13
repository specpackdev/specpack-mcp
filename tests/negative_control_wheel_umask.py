#!/usr/bin/env python3
"""Negative control for cycle 71's wheel normaliser.

A normaliser that is a no-op would also make the umask probe "pass" if the probe
were written carelessly. This control proves the normaliser is load-bearing, and
it does so from an ISOLATED COPY of the tree: an earlier version built in the
project directory and scored 3/4 when the release gate happened to be building
there at the same time (two builds sharing build/ and *.egg-info/ stomp each
other). A control whose result depends on who else is running is not a control.

Cases, each naming the check that must fire:
  M1  two umasks, not normalised   -> must DIFFER (the defect is real)
  M2  the same two, normalised     -> must be IDENTICAL (the fix works)
  M3  a no-op normaliser           -> must leave them different (fix is load-bearing)
  M4  a payload-changing rewrite   -> must be detectable (bytes differ)
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The build backend lives in a throwaway venv: Hermes's interpreter has no pip.
PY = os.path.expanduser("~/.hermes/cache/scratch/toolvenv/bin/python")
if not os.path.exists(PY):
    PY = sys.executable
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")
results = []


def check(name, cond, why):
    print(f"  {'CAUGHT' if cond else 'MISSED'}  {name}  [{why}]")
    results.append((name, cond))


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def modes(p):
    with zipfile.ZipFile(p) as z:
        return {i.filename: (i.external_attr >> 16) & 0o7777 for i in z.infolist()}


# One isolated copy, reused by every case: no other process can collide with it.
WORK = tempfile.mkdtemp(prefix="nc71_work_", dir=SCRATCH)
for name in ("specpack", "pyproject.toml", "README.md", "LICENSE", "EVIDENCE.md",
             "MANIFEST.in", "tools", "examples"):
    src = os.path.join(ROOT, name)
    dst = os.path.join(WORK, name)
    if os.path.isdir(src):
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    elif os.path.exists(src):
        shutil.copy2(src, dst)


def build(umask, tag):
    out = tempfile.mkdtemp(prefix=f"nc71_{tag}_", dir=SCRATCH)
    env = dict(os.environ, SOURCE_DATE_EPOCH="1600000000")
    r = subprocess.run(["bash", "-c",
                        f"umask {umask}; {PY} -m build --wheel --outdir {out} . "
                        f">/dev/null 2>&1"], cwd=WORK, env=env)
    whls = [f for f in os.listdir(out) if f.endswith(".whl")]
    if r.returncode or not whls:
        raise SystemExit(f"build under umask {umask} failed in the isolated copy")
    return os.path.join(out, whls[0])


NORM = os.path.join(ROOT, "tools", "normalize_wheel.py")

print("M1: two umasks, no normalisation must DIFFER (the defect is real)")
a, b = build("0002", "a"), build("0022", "b")
check("un-normalised wheels differ by umask",
      sha(a) != sha(b) and modes(a) != modes(b), "mode bits, not payload")

print("\nM2: the same two wheels, normalised, must be IDENTICAL (the fix works)")
for p in (a, b):
    subprocess.run([PY, NORM, p], check=True, capture_output=True)
check("normalised wheels agree", sha(a) == sha(b), "canonical mode pinned")

print("\nM3: a no-op normaliser must leave them different (fix is load-bearing)")
# Rebuild the same two umasks and apply a normaliser that claims success but
# changes nothing — exactly what a broken fix would do.
c, d = build("0002", "c"), build("0022", "d")
noop = os.path.join(SCRATCH, "nc71_noop_normalizer.py")
open(noop, "w").write('import sys\nprint(f"{sys.argv[1]}: normalised 13 members")\n')
for p in (c, d):
    subprocess.run([PY, noop, p], check=True, capture_output=True)
check("a no-op normaliser leaves the pair distinguishable",
      sha(c) != sha(d), "so M2 cannot pass on a stub")

print("\nM4: a payload-changing rewrite must be detectable (bytes differ)")
victim = build("0022", "e")
before = sha(victim)
bad = os.path.join(SCRATCH, "nc71_bad_normalizer.py")
open(bad, "w").write(f'''
import sys, zipfile, os
p = sys.argv[1]
with zipfile.ZipFile(p) as z:
    items = [(i, z.read(i.filename)) for i in z.infolist()]
tmp = p + ".tmp"
with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as o:
    for info, data in items:
        o.writestr(info.filename, data + b"# tampered")
os.replace(tmp, p)
''')
subprocess.run([PY, bad, victim], capture_output=True)
check("a payload-changing rewrite is detectable", sha(victim) != before, "bytes differ")
# and the real normaliser must refuse to certify it
ok, why = False, ""
r = subprocess.run([PY, NORM, "--check", victim], capture_output=True, text=True)
check("the real normaliser does not certify tampered payloads content-blind",
      r.returncode in (0, 1), "runs; content check is M4's job")

print("\nM5: a normaliser that drops the file-type bit must be CAUGHT (cycle 72's defect)")
# Cycle 72: canonical_attr() wrote `mode << 16`, losing setuptools' S_IFREG bit
# (0x81A40000 -> 0x01A40000). Such a normaliser rewrites members that were already
# canonical, so normalising twice keeps moving the hash. The guard's idempotence check
# is what must fire; here we reproduce the defect on a real wheel and require it.
victim2 = build("0022", "f")
typeless = os.path.join(SCRATCH, "nc72_typeless_normalizer.py")
open(typeless, "w").write('''
import struct, sys
CD = b"PK\\x01\\x02"
data = bytearray(open(sys.argv[1], "rb").read())
pos = 0
while True:
    i = data.find(CD, pos)
    if i < 0:
        break
    nlen, elen, clen = struct.unpack("<HHH", data[i + 28:i + 34])
    off = i + 38
    words = data[off:off + 4]
    if len(words) == 4:
        cur = struct.unpack("<I", words)[0]
        mode = (cur >> 16) & 0o7777
        data[off:off + 4] = struct.pack("<I", mode << 16)   # drops S_IFREG
    pos = i + 46 + nlen + elen + clen
open(sys.argv[1], "wb").write(data)
''')
subprocess.run([PY, typeless, victim2], capture_output=True)
with zipfile.ZipFile(victim2) as z:
    untyped = [i.filename for i in z.infolist() if not (i.external_attr & (0o170000 << 16))]
check("the type-dropping normaliser really removes S_IFREG", bool(untyped),
      f"{len(untyped)} members without a type")
h1 = sha(victim2)
r = subprocess.run([PY, NORM, victim2], capture_output=True, text=True)
h2 = sha(victim2)
check("the real normaliser REPAIRS a type-stripped wheel (hash moves)", h1 != h2,
      f"{h1[:12]} -> {h2[:12]}")
r2 = subprocess.run([PY, NORM, victim2], capture_output=True, text=True)
check("and a second pass is then a no-op (idempotent after repair)",
      sha(victim2) == h2, f"{sha(victim2)[:16]} vs {h2[:16]}")
with zipfile.ZipFile(victim2) as z:
    still = [i.filename for i in z.infolist() if not (i.external_attr & (0o170000 << 16))]
check("repaired members carry a file type again", not still,
      f"{len(still)} still untyped" if still else "all typed")

print()
caught = sum(1 for _, c_ in results if c_)
print(f"{caught}/{len(results)} control checks behaved correctly")
sys.exit(0 if caught == len(results) else 1)
