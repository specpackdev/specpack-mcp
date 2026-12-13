#!/usr/bin/env python3
"""Cycle 91 -- a published download URL must keep working after later releases.

The defect this guards, measured on our only live channel (mcpservers.org):
that listing was crawled at 0.1.27 and still tells a reader to fetch

    https://specpack.web.app/downloads/specpack_mcp-0.1.27.tar.gz   -> HTTP 404

The cache is not our file and we cannot edit it, so the page someone else
stores keeps pointing at a name we deleted. Cause was ours: `publish_site.sh`
began with

    rm -f "$DEST"/*.whl "$DEST"/*.tar.gz

so every release destroyed the artifacts of every earlier release. A reader who
follows the one channel that actually sends us traffic gets a dead download,
which is precisely the class cycles 66 and 68 closed for the registry record and
for same-version bytes: a name that points at bytes which no longer exist.

The rule now: publishing ADDS artifacts and never removes a published version.
SHA256SUMS is regenerated each release and globs the directory, so retained
files stay covered.

Why this test runs the real script. A grep for `rm -f` would pass on a script
that deleted the files some other way, and checking the live directory only
would pass on a machine where no second release had happened yet. So this
executes `publish_site.sh` -- the file the gate actually invokes -- twice in a
throwaway HOME: first "release" writes 0.1.30, second writes 0.1.31, and the
older wheel and sdist must both still be there, byte for byte, and both must
still be listed in SHA256SUMS. The deploy step is neutralised by shadowing
`firebase` on PATH (a fake that succeeds), and the renderer runs against the
scratch tree via SPECPACK_GENESIS.
"""
import hashlib
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "publish_site.sh"

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"OK   {name}" + (f"  [{detail}]" if detail else ""))
    else:
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))
        fails.append(name)


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def write_artifact(path, seed):
    """Deterministic bytes per (version, kind) so a copy is recognisable."""
    path.write_bytes((seed * 400).encode())


def make_release(proj, version):
    """Fill proj/dist the way the gate does: one wheel + one sdist."""
    dist = proj / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    for old in dist.iterdir():
        old.unlink()
    whl = dist / f"specpack_mcp-{version}-py3-none-any.whl"
    tar = dist / f"specpack_mcp-{version}.tar.gz"
    write_artifact(whl, f"wheel-{version}")
    write_artifact(tar, f"sdist-{version}")
    return whl, tar


def main():
    # Cycle 91: this guard drives `publish_site.sh`, a maintainer-only script
    # that `stage_public_repo.sh` does not ship. Measured in a staged clone: it
    # exited with "publish script exists (... publish_site.sh missing)" and made
    # the reader's suite red at 21/27 — the cycle-87/88/89 class exactly, a check
    # blaming the product for an input the reader is not given. The skip is bound
    # to the maintainer marker (release.sh), so it cannot hide a regression where
    # this check is actually enforceable: in the gate both files exist.
    if not (ROOT / "release.sh").exists() or not SCRIPT.is_file():
        print(f"SKIPPED  not a maintainer tree (release.sh/publish_site.sh absent): "
              f"publishing is done by the release gate, not by a reader")
        return 3

    tmp = Path(tempfile.mkdtemp(prefix="pub91_"))
    home = tmp / "home"
    genesis = home / "genesis"
    proj = tmp / "proj"
    (genesis / "www" / "downloads").mkdir(parents=True)
    proj.mkdir(parents=True)

    # The script reads these two; give it a template and a base URL so the
    # renderer has something real to render.
    (genesis / "site.url").write_text("https://specpack.web.app\n", encoding="utf-8")

    # A minimal project body: only what publish_site.sh touches.
    shutil_proj = proj
    (shutil_proj / "examples").mkdir(parents=True, exist_ok=True)
    (shutil_proj / "examples" / "widgets.json").write_text('{"example": true}\n',
                                                          encoding="utf-8")

    # Stage the real script and the real renderer next to the scratch tree.
    import shutil
    staged = genesis / "publish_site.sh"
    shutil.copy2(SCRIPT, staged)
    shutil.copy2(Path(os.path.expanduser("~/genesis/render_site.py")),
                 genesis / "render_site.py")
    shutil.copy2(Path(os.path.expanduser("~/genesis/www/index.template.html")),
                 genesis / "www" / "index.template.html")

    # `firebase` must appear to succeed: the deploy is not what this tests.
    fakebin = tmp / "bin"
    fakebin.mkdir()
    fb = fakebin / "firebase"
    fb.write_text("#!/bin/sh\necho 'Deploy complete! Hosting URL: https://x'\nexit 0\n",
                  encoding="utf-8")
    fb.chmod(fb.stat().st_mode | stat.S_IEXEC)
    (genesis / ".firebaserc").write_text('{"projects":{"default":"specpack"}}\n',
                                         encoding="utf-8")

    env = dict(os.environ,
               HOME=str(home),
               SPECPACK_GENESIS=str(genesis),
               PATH=f"{fakebin}:{os.environ['PATH']}")

    # proj/ is where the script expects to live, so run it from there; the copy
    # in genesis/ is only to satisfy the renderer's absolute path.
    (proj / "publish_site.sh").write_text(staged.read_text(encoding="utf-8"),
                                          encoding="utf-8")

    def run_release(version):
        make_release(proj, version)
        r = subprocess.run(["bash", str(proj / "publish_site.sh")],
                           cwd=str(proj), env=env,
                           capture_output=True, text=True, timeout=120)
        return r

    r1 = run_release("0.1.30")
    check("publishing 0.1.30 exits 0", r1.returncode == 0,
          (r1.stdout + r1.stderr).strip()[-300:])

    dl = genesis / "www" / "downloads"
    whl30 = dl / "specpack_mcp-0.1.30-py3-none-any.whl"
    tar30 = dl / "specpack_mcp-0.1.30.tar.gz"
    check("0.1.30 wheel published", whl30.is_file())
    check("0.1.30 sdist published", tar30.is_file())
    old_whl_sha, old_tar_sha = sha(whl30), sha(tar30)

    r2 = run_release("0.1.31")
    check("publishing 0.1.31 over it exits 0", r2.returncode == 0,
          (r2.stdout + r2.stderr).strip()[-300:])

    # THE assertion: the older release's URLs still resolve.
    check("the 0.1.30 wheel survives the 0.1.31 release", whl30.is_file(),
          "a cached page's link would 404")
    check("the 0.1.30 sdist survives the 0.1.31 release", tar30.is_file(),
          "the exact file mcpservers.org links")
    if whl30.is_file() and tar30.is_file():
        check("the retained wheel is byte-identical to what was published",
              sha(whl30) == old_whl_sha, f"{sha(whl30)[:12]} vs {old_whl_sha[:12]}")
        check("the retained sdist is byte-identical to what was published",
              sha(tar30) == old_tar_sha, f"{sha(tar30)[:12]} vs {old_tar_sha[:12]}")

    check("the new wheel was published too",
          (dl / "specpack_mcp-0.1.31-py3-none-any.whl").is_file())

    sums = (dl / "SHA256SUMS").read_text(encoding="utf-8") if (dl / "SHA256SUMS").is_file() else ""
    names = {ln.split()[1] for ln in sums.splitlines() if len(ln.split()) == 2}
    check("SHA256SUMS still covers the retained 0.1.30 wheel",
          "specpack_mcp-0.1.30-py3-none-any.whl" in names, str(sorted(names)))
    check("SHA256SUMS still covers the retained 0.1.30 sdist",
          "specpack_mcp-0.1.30.tar.gz" in names, str(sorted(names)))
    check("SHA256SUMS covers the new 0.1.31 artifacts",
          {"specpack_mcp-0.1.31-py3-none-any.whl", "specpack_mcp-0.1.31.tar.gz"} <= names,
          str(sorted(names)))
    check("SHA256SUMS lists the stable alias", "specpack_mcp-0.0.0-py3-none-any.whl" in names)

    # A stale hash must not be invented for a kept file.
    listed = {}
    for ln in sums.splitlines():
        p = ln.split()
        if len(p) == 2:
            listed[p[1]] = p[0]
    check("the retained sdist's listed hash is its real hash",
          listed.get("specpack_mcp-0.1.30.tar.gz") == old_tar_sha,
          f"listed={str(listed.get('specpack_mcp-0.1.30.tar.gz'))[:12]}")

    # The alias must follow the NEWEST release, not silently stay on the old one.
    alias = dl / "specpack_mcp-0.0.0-py3-none-any.whl"
    check("the alias tracks the newest release",
          alias.is_file() and sha(alias) == sha(dl / "specpack_mcp-0.1.31-py3-none-any.whl"),
          "alias must be the 0.1.31 bytes")

    print(f"\n{checks - len(fails)}/{checks} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        print("A published version's URL is a promise. Do not delete published "
              "artifacts on release; caches of our page outlive our tree.")
        return 1
    print("PUBLISHED URLS KEPT ACROSS RELEASES")
    return 0


if __name__ == "__main__":
    sys.exit(main())
