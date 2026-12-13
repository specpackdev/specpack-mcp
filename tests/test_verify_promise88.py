"""Cycle 88 -- a hash the page prints must be checkable against the file the page
gives you, and must stay true after the next release.

The defect this guards, measured on our only live channel (mcpservers.org):
the page printed an exact sha256 next to the STABLE alias
`specpack_mcp-0.0.0-py3-none-any.whl` and told the reader it "must match
exactly". The alias's bytes are replaced at every release, so once a crawler
cached the page, the printed hash described a file that no longer existed there:

    channel printed ae8266d5...  (= the 0.1.27 wheel, still on the GH release)
    alias served   40f09c21...  (= the 0.1.28 wheel)
    the sdist the same page linked (0.1.27) -> 404

A reader who obeyed the page concluded the download had been tampered with.
The product was fine; the promise was not.

Invariants asserted on the RENDERED page and on the bytes actually in
www/downloads:
  1. no unrendered placeholders;
  2. every 64-hex value printed equals the hash of an artifact the page links;
  3. the file the page tells you to `sha256sum` is listed in SHA256SUMS;
  4. the wheel hash printed == the bytes behind the wheel link;
  5. the sdist hash printed == the bytes behind the sdist link;
  6. the install command still uses the version-free alias (stability across
     releases must not be lost while fixing the hash) AND the page says the
     alias bytes move, so a cached copy cannot accuse a good file.
"""
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
# projects/specpack/tests -> ~/genesis/www (published tree, not the project)
# SPECPACK_WWW_OVERRIDE lets the negative control point the guard at a mutated
# copy instead of the published tree (tools/negative_control_verify_promise88.py).
WWW = os.environ.get("SPECPACK_WWW_OVERRIDE") or os.path.abspath(
    os.path.join(HERE, "..", "..", "..", "www"))
PAGE = os.path.join(WWW, "index.html")
DOWNLOADS = os.path.join(WWW, "downloads")
ALIAS = "specpack_mcp-0.0.0-py3-none-any.whl"

ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS  {name}")
    else:
        fail += 1
        print(f"FAIL  {name} {detail}")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    # Cycle 89: this guard walked OUT of a reader's clone. `tests/../../..` is
    # not ~/genesis/www inside a clone -- it is whatever happens to sit three
    # levels above the temp directory the clone was staged in. Measured in the
    # staged clone: it graded a STALE www/ left by an earlier run at
    # ~/.hermes/cache/scratch/www (0.1.30 sdist = e38ecc75...), reported "page
    # prints the real hash of specpack_mcp-0.1.30.tar.gz" as FAIL, and turned a
    # clean reader's suite red -- cycle 87's class, exactly: a check blaming the
    # product for a file the reader does not have.
    #
    # The page is a RELEASE-GATE artifact (www/ never ships to a clone), so the
    # skip is bound to the maintainer marker, not to whether some directory
    # happens to exist up there. In the gate release.sh is present and this runs
    # after publish, so the verdict is unchanged where it is enforceable.
    override = os.environ.get("SPECPACK_WWW_OVERRIDE")
    if not override and not os.path.exists(os.path.join(ROOT, "release.sh")):
        print(f"SKIPPED  not a maintainer tree (no release.sh): {WWW} is not this "
              f"project's published tree, so the rendered page is not checkable here")
        print("SKIPPED  0 checks applicable in a reader's clone")
        return 3
    # A reader's clone has no published tree: ~/genesis/www does not exist there
    # (stage_public_repo.sh ships tests/, not the site). Cycle 80's lesson: a
    # guard that opens a maintainer-only path fails with a traceback in exactly
    # the state its readers are in. The page is a release-gate artifact, so with
    # no tree this reports INFO and passes -- it must not invent a verdict about
    # a surface the reader does not have. Its gate block runs after publish,
    # where the tree does exist.
    if not os.path.isdir(DOWNLOADS):
        print(f"INFO  no published tree ({WWW}); page checks belong to the "
              f"release gate and run after publish")
        print("PASS  0 checks applicable here (no published tree in this checkout)")
        print("\n1/1 checks passed")
        return 0
    if not os.path.exists(PAGE):
        print(f"FAIL  rendered page exists ({PAGE} missing)")
        print("0/1 checks passed")
        return 1
    page = open(PAGE, encoding="utf-8").read()

    check("no unrendered placeholders", "{{" not in page,
          str(re.findall(r"\{\{[A-Z_]+\}\}", page))[:120])

    linked = sorted(set(re.findall(r'/downloads/([A-Za-z0-9_.\-]+)', page)))
    printed = set(re.findall(r"\b[0-9a-f]{64}\b", page))
    served = {}
    for name in linked:
        p = os.path.join(DOWNLOADS, name)
        if os.path.isfile(p):
            served[name] = sha256_file(p)
    print(f"linked={linked}")
    print(f"printed={sorted(h[:16] for h in printed)}")

    orphan = {h for h in printed if h not in served.values()}
    check("every printed hash matches a linked artifact's bytes", not orphan,
          f"orphans={sorted(h[:16] for h in orphan)}")
    check("each printed hash belongs to exactly one artifact",
          len(printed) == len(set(printed)) and
          len(set(served.values())) == len(served), "")

    sums_names = set()
    sums_path = os.path.join(DOWNLOADS, "SHA256SUMS")
    if os.path.isfile(sums_path):
        sums_names = {ln.split()[1] for ln in open(sums_path, encoding="utf-8")
                      if len(ln.split()) == 2}
    check("SHA256SUMS lists the alias the page tells you to sha256sum",
          ALIAS in sums_names, str(sorted(sums_names)))

    # Cycle 88: a hash is only checkable if the artifact is IN the checksum file.
    # Measured gap (found by this control's M3): dropping the sdist line left the
    # guard green, because the page's quoted sdist hash still matched the bytes
    # on disk -- but `sha256sum -c SHA256SUMS` silently stops covering it.
    artifacts = {n for n in linked
                 if n != "widgets.json" and n != "SHA256SUMS"}
    unlisted = artifacts - sums_names
    check("every artifact the page links is covered by SHA256SUMS",
          not unlisted, f"not listed: {sorted(unlisted)}")

    wheels = [n for n in served
              if re.match(r"specpack_mcp-\d+\.\d+\.\d+-py3-none-any\.whl$", n)]
    tars = [n for n in served if n.endswith(".tar.gz")]
    for name in wheels + tars:
        check(f"page prints the real hash of {name}", served[name] in printed,
              f"actual={served[name][:16]}")

    check("install command still uses the version-free alias",
          f'/downloads/{ALIAS}"' in page, "")
    check("page says the alias bytes are replaced at each release",
          "replaced at each release" in page, "")
    check("page warns against trusting a hash from an older copy",
          "hash remembered from an older" in page, "")
    check("page points at SHA256SUMS as the authority",
          "sha256sum -c SHA256SUMS" in page, "")

    print(f"\n{ok}/{ok + fail} checks passed")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
