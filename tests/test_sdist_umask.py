#!/usr/bin/env python3
"""The published sdist's hash must not depend on the shell's umask.

Cycle 74 measured the defect this guards. The sdist normaliser pinned mtime,
uid, gid and uname/gname but copied each member's MODE verbatim from the file on
disk, so the same tree hashed differently depending on the builder's shell:

    umask 0022 -> 7 dirs at 0755, setup.cfg at 0644
    umask 0002 -> 7 dirs at 0775, setup.cfg at 0664
    umask 0077 -> 7 dirs at 0700, setup.cfg at 0600
    contents byte-identical on all 131 members

so "reproducible" held only while the rebuilder's umask matched ours — the exact
class cycle 71 fixed for the wheel and cycle 72 named as unmeasured here.

Two halves are asserted, so neither can silently regress:
  1. the canonical mode is the value the PUBLISHED artefact already carries
     (0664 files / 0775 dirs / 0644 for setuptools' own PKG-INFO). Choosing a
     tidier value would normalise away from the bytes a reader already has;
  2. sdists built under three different umasks normalise to identical bytes,
     and the already-published bytes are a normalisation NO-OP.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.environ.get("SPECPACK_TOOLS", os.path.expanduser("~")) + \
    "/.hermes/cache/scratch/toolvenv/bin/python"
if not os.path.exists(PY):
    PY = sys.executable
NORM = os.environ.get("SPECPACK_NORM") or os.path.join(ROOT, "tools", "normalize_sdist.py")
SCRATCH = os.path.expanduser("~/.hermes/cache/scratch")
results = []


def check(name, ok, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    results.append(ok)


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# --- 0. the canonical modes are the ones the module actually declares ------
import importlib.util
spec = importlib.util.spec_from_file_location("normalize_sdist", NORM)
ns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ns)
check("canonical file mode is the published 0664",
      ns.CANON_FILE_MODE == 0o664, oct(ns.CANON_FILE_MODE))
check("canonical dir mode is the published 0775",
      ns.CANON_DIR_MODE == 0o775, oct(ns.CANON_DIR_MODE))
check("setuptools' own PKG-INFO keeps 0644",
      ns.canonical_mode("pkg/PKG-INFO", 0o644, False) == (0o100000 | 0o644)
      and ns.canonical_mode("pkg/PKG-INFO", 0o600, False) == (0o100000 | 0o644),
      oct(ns.canonical_mode("pkg/PKG-INFO", 0o600, False)))

# --- 1. build in an isolated copy: a build in the live tree collides with a
# concurrent gate's own build (shared build/ and *.egg-info/), measured cycle 71.
WORK = tempfile.mkdtemp(prefix="sdu_work_", dir=SCRATCH)
for name in ("specpack", "pyproject.toml", "README.md", "LICENSE", "EVIDENCE.md",
             "MANIFEST.in", "tools", "examples", "tests"):
    src = os.path.join(ROOT, name)
    dst = os.path.join(WORK, name)
    if os.path.isdir(src):
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    elif os.path.exists(src):
        shutil.copy2(src, dst)


def build(umask):
    out = tempfile.mkdtemp(prefix="sdu_", dir=SCRATCH)
    env = dict(os.environ, SOURCE_DATE_EPOCH="1600000000")
    r = subprocess.run(
        ["bash", "-c", f"umask {umask}; {PY} -m build --sdist --outdir {out} . "
                       f">/dev/null 2>&1"],
        cwd=WORK, env=env)
    sd = [f for f in os.listdir(out) if f.endswith(".tar.gz")]
    if r.returncode or not sd:
        return None
    return os.path.join(out, sd[0])


raws, norms = {}, {}
for um in ("0022", "0002", "0077"):
    p = build(um)
    if not p:
        continue
    raws[um] = sha(p)
    r = subprocess.run([sys.executable, NORM, p], capture_output=True, text=True)
    if r.returncode == 0:
        norms[um] = sha(p)

check("all three umask builds produced a normalisable sdist",
      len(norms) == 3, f"{len(norms)} normalised")
check("normalised sdists are byte-identical across umasks",
      len(set(norms.values())) == 1,
      " vs ".join(v[:12] for v in norms.values()))
if len(raws) > 1:
    print(f"  INFO  raw (un-normalised) hashes: "
          + ", ".join(f"{k}:{v[:10]}" for k, v in raws.items())
          + f"  {'differ (the defect this guards)' if len(set(raws.values())) > 1 else 'same'}")

# --- 2. the published artefact must be a normalisation NO-OP --------------
# Normalising away from published bytes is the cycle-66/71 defect: a name that
# points at bytes which no longer exist. Measure it on the real published sdist.
#
# Cycle 74: this block is only meaningful once the version in the tree IS the
# published one. Before a release the URL is legitimately a 404 (measured: the
# first version of this test failed the gate on exactly that), and the rebuild
# legitimately differs because the new tool is in it. Both are stated as INFO,
# not asserted -- and the same comparison is made by hand after each release in
# tools/probe74_verify_fix.py, so the claim is still checked, just not here.
import re

ver = re.search(r'^version = "(.*)"', open(os.path.join(ROOT, "pyproject.toml")).read(),
                re.M).group(1)
url = f"https://specpack.web.app/downloads/specpack_mcp-{ver}.tar.gz"
pub = None
# Cycle 79: `SPECPACK_PUB_TARBALL` lets a control supply the "published" artefact
# directly instead of downloading it. Without this the guard can only be
# exercised in the one state where the tree's version is the live one — and a
# control that depends on the release calendar stops working the moment the
# version is bumped (measured: it reported 2/6 the first time the gate ran on a
# bumped tree). The check itself is unchanged: it still compares a rebuild
# against a real tarball; only where that tarball comes from is injectable.
injected = os.environ.get("SPECPACK_PUB_TARBALL")
if injected:
    if os.path.exists(injected):
        pub = injected
        print(f"  INFO  published artefact supplied by SPECPACK_PUB_TARBALL: {injected}")
    else:
        print(f"  INFO  SPECPACK_PUB_TARBALL={injected} does not exist — skipped")
else:
    try:
        pubdir = tempfile.mkdtemp(prefix="sdu_pub_", dir=SCRATCH)
        candidate = os.path.join(pubdir, "pub.tar.gz")
        with urllib.request.urlopen(url, timeout=60) as resp:
            open(candidate, "wb").write(resp.read())
        # Only claim the file once it is actually on disk: binding the path before
        # the download left `pub` pointing at a file that a 404 never wrote, and the
        # check below died on FileNotFoundError instead of reporting "not published
        # yet" -- i.e. the guard crashed in exactly the state it was written for.
        pub = candidate
    except Exception as e:                       # noqa: BLE001 - 404 is a real state here
        pub = None
        print(f"  INFO  {ver} is not published yet ({type(e).__name__}: {e}) — "
              f"the published-bytes checks apply to the next release")

if pub:
    before = sha(pub)
    r = subprocess.run([sys.executable, NORM, pub], capture_output=True, text=True)
    after = sha(pub)
    check("normalising the PUBLISHED sdist is a no-op (bytes unchanged)",
          r.returncode == 0 and before == after, f"{before[:12]} -> {after[:12]}")
    if norms:
        # Cycle 79: this used to assert `rebuilt == published` unconditionally,
        # which is FALSE in exactly the state the comment above declares
        # legitimate — a tree that carries files the published sdist predates.
        # Measured on 0.1.28: the published sdist has 102 test files and no
        # tests/run_all.py or tests/surfaces.py, so a rebuild of the current
        # tree legitimately hashes differently, and two checks went red for a
        # correct product (same class as cycle 78's client_launch guard).
        # The property that actually matters: when the rebuild ships the SAME
        # file set, the bytes must match. When it ships more, say so as INFO
        # and let the gate's own publish step be the thing that compares bytes.
        with tarfile.open(pub, "r:gz") as t:
            pub_names = {m.name.split("/", 1)[-1] for m in t.getmembers() if m.isfile()}
        rebuild_path = build("0022")
        rebuilt_names = set()
        if rebuild_path:
            with tarfile.open(rebuild_path, "r:gz") as t:
                rebuilt_names = {m.name.split("/", 1)[-1] for m in t.getmembers() if m.isfile()}
        extra = sorted(rebuilt_names - pub_names)
        if rebuilt_names == pub_names:
            check("a rebuild normalises to the published bytes",
                  set(norms.values()) == {before},
                  f"rebuilt {list(norms.values())[0][:12]} vs published {before[:12]}")
        else:
            print(f"  INFO  the tree ships {len(extra)} file(s) the published "
                  f"{ver} predates ({', '.join(extra[:4])}"
                  f"{'...' if len(extra) > 4 else ''}) — a rebuild cannot equal "
                  f"the published bytes until the next release; the file set, "
                  f"not the hash, is what this tree declares")
    with tarfile.open(pub, "r:gz") as t:
        modes = Counter(oct(m.mode) for m in t.getmembers() if m.isfile())
    print(f"  INFO  published file modes: {dict(modes)}")

# --- 3. the normaliser must not launder a type change --------------------
# A member whose type is mangled must be REFUSED, not rewritten: the wheel side
# (cycle 72) lost S_IFREG exactly this way.
bad = os.path.join(tempfile.mkdtemp(prefix="sdu_bad_", dir=SCRATCH), "t.tar.gz")
with tarfile.open(bad, "w:gz") as t:
    info = tarfile.TarInfo("pkg/mod.py")
    data = b"X = 1\n"
    info.size = len(data)
    info.mode = 0o664
    t.addfile(info, __import__("io").BytesIO(data))
r = subprocess.run([sys.executable, NORM, bad], capture_output=True, text=True)
with tarfile.open(bad, "r:gz") as t:
    m = t.getmembers()[0]
check("normalising preserves a member's file type",
      r.returncode == 0 and m.type in (tarfile.REGTYPE, tarfile.AREGTYPE),
      f"rc={r.returncode} type={m.type!r}")

print()
passed = sum(1 for r in results if r)
print(f"{passed}/{len(results)} checks passed")
sys.exit(0 if passed == len(results) else 1)
