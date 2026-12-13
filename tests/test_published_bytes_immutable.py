#!/usr/bin/env python3
"""Cycle 68: an already-published version must not change bytes under the host.

How this was found. I changed MANIFEST.in (`exclude tools/probe*`) while
pyproject still said 0.1.23 — a version the host already serves. A rebuild then
produced a different sdist for the SAME version:

    host  0.1.23 sdist  b2bd0f71…   (what readers already downloaded)
    dist/ 0.1.23 sdist  7fd74ccb…   (what the gate would now publish)

Nothing in the gate compares dist/ with what the host already serves for that
version. `publish_site.sh` overwrites www/downloads/ unconditionally, so a gate
run in this state replaces published bytes with different bytes under an
unchanged version number — exactly the defect cycle 66 found in the registry
record (a name pointing at bytes that no longer exist), one surface earlier.

The rule: bytes may change only when the version changes. A fix that changes
what goes into an artefact is a NEW version, not a silent overwrite.

Reads the published file locally (www/downloads/), not over the network, so it
cannot pass or fail on connectivity. When the version is not yet published
there is nothing to compare — that is reported, not silently skipped.
"""
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
# Cycle 72: this defaulted to an absolute build-machine path, which the staging
# guard refuses to publish (cycle 70's class), so the public repo stopped building
# entirely once this file entered the tree. Site dir = sibling `www` of the project,
# overridable for a staged copy.
PUB = Path(os.environ.get("SPECPACK_SITE", ROOT.parent.parent / "www")) / "downloads"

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


def version():
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert m, "no version in pyproject.toml"
    return m.group(1)


def main():
    v = version()
    whl = f"specpack_mcp-{v}-py3-none-any.whl"
    sdist = f"specpack_mcp-{v}.tar.gz"

    # Cycle 87: a public clone ships neither dist/ (the gate builds it) nor the
    # served tree (www/ never leaves the maintainer box). Measured in a staged
    # clone: this check FAILED with "dist/ has ...py3-none-any.whl [missing from
    # dist/]" -- blaming the product for an input the reader is not given. That
    # is the cycle-80 class again (a check that cannot run must say so, not fail).
    # The skip is gated on the maintainer tree's own marker (release.sh), so it
    # can never hide a regression where this check is actually enforceable.
    if not (ROOT / "release.sh").exists():
        print(f"SKIPPED  not a maintainer tree (no release.sh): dist/ and the served "
              f"tree do not ship to a clone — this check runs in the release gate")
        return 3

    if not PUB.is_dir():
        # Cycle 68: this used to return 0 ("nothing to compare"), which made a
        # mis-set path silently GREEN — my own control hit exactly that and
        # reported "no published tree ... /downloads/downloads". A guard that
        # shrugs at a missing surface cannot tell a stale path from a safe one.
        check(f"the published tree exists at {PUB}", False,
              "cannot verify immutability without it")
        print(f"\n{checks - len(fails)}/{checks} checks passed")
        print("FAILED: " + "; ".join(fails))
        return 1

    published = sorted(p.name for p in PUB.iterdir() if p.is_file())
    same_version_published = whl in published or sdist in published

    if not same_version_published:
        print(f"ANNOUNCED  version {v} is not published yet "
              f"(host has {len(published)} files, none for {v}) — first release of these bytes")
        return 0

    print(f"version {v} is ALREADY published — its bytes must not change\n")
    for name in (whl, sdist):
        local = DIST / name
        host = PUB / name
        if not local.is_file():
            check(f"dist/ has {name}", False, "missing from dist/")
            continue
        if not host.is_file():
            check(f"{name}: host copy present", False, "published, but the file is gone")
            continue
        a, b = sha(local), sha(host)
        check(f"{name}: rebuilding {v} reproduces the published bytes", a == b,
              f"host={b[:12]} dist={a[:12]}")

    # The alias wheel is the same bytes as the versioned one — keep that promise.
    alias = PUB / f"specpack_mcp-0.0.0-py3-none-any.whl"
    if alias.is_file() and (PUB / whl).is_file():
        check("the 0.0.0 alias still equals the versioned wheel",
              sha(alias) == sha(PUB / whl),
              f"alias={sha(alias)[:12]} versioned={sha(PUB / whl)[:12]}")

    print(f"\n{checks - len(fails)}/{checks} checks passed")
    if fails:
        print("FAILED: " + "; ".join(fails))
        print("If the artefact really had to change, BUMP THE VERSION: a published "
              "version must keep the bytes its readers already have.")
        return 1
    print("PUBLISHED BYTES UNCHANGED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
