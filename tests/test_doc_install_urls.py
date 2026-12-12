"""Every install URL the docs hand a reader must resolve, and resolve to THIS build.

Cycle 41. Measured before writing this: LAUNCH.md -- the file the owner is meant
to paste into Hacker News / r/mcp -- said

    pip install "https://specpack.web.app/downloads/specpack_mcp-0.1.2-py3-none-any.whl"

while the host answered that exact URL with **404**: publish_site.sh replaces
www/downloads/ on every release, so a pinned version rots on the next version
bump. The landing page was correct at the time (it renders {{WHL}} from the
published bytes) and the instruction beside it was dead -- the same "two copies
of the release" class cycles 4, 10 and 28 fixed one level up. Fourteen cycles of
verify_* scripts checked the page; nothing checked the text a human copies.

Cycle 42. Cycle 41's fix was itself broken, and this test did not notice because
it only asserted that a *file existed* at the alias URL. The alias was named

    specpack_mcp-latest-py3-none-any.whl

and current pip (26.2.2) rejects it before reading anything:

    ERROR: Invalid wheel filename (invalid version): 'specpack_mcp-latest-py3-none-any'

So the one install command the docs print failed for every reader. pip 24.0
accepts that name, and cycle 41's verifier ran /usr/bin/python3's old pip -- so
the check passed while the product was broken. This is the cycle-35 lesson once
more: *the verifier lied, not the product.* A test that asks "does the file
exist" cannot catch "pip refuses to install it"; the assertion has to be the
claim the reader relies on.

What this asserts, without network (the gate runs it after publish, locally):
  1. every https://<host>/downloads/<file> URL in README/LAUNCH/docs exists in
     www/downloads/, i.e. is a file publish_site.sh actually produced
  2. no doc pins a versioned wheel filename; the stable alias is what they say,
     because a pinned name is guaranteed to 404 after the next release
  3. **the documented wheel filename parses as a wheel name the way pip parses
     it** -- this is the assertion cycle 41 lacked, and the one that would have
     caught `latest`
  4. the alias is byte-identical to the newest versioned wheel, so the stable
     name cannot silently mean "some older artifact"
  5. the versioned wheel named in SHA256SUMS is the one the alias copies
  6. negative control A: a doc string carrying the historical 0.1.2 URL must be
     REJECTED by the same checker
  7. negative control B: the cycle-41 `-latest-` alias must be REJECTED by the
     filename parser, so this test cannot pass by decoration

Run: python3 tests/test_doc_install_urls.py
"""
import os
import re
import sys

GENESIS = os.path.expanduser("~/genesis")
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOWNLOADS = os.path.join(GENESIS, "www", "downloads")

DOCS = [
    os.path.join(PROJ, "README.md"),
    os.path.join(PROJ, "LAUNCH.md"),
    os.path.join(PROJ, "USAGE.md"),
    os.path.join(GENESIS, "www", "index.template.html"),
]
# Not asserted here on purpose: PENDING.md and STATE.md are history, and
# rewriting a record of what was true in cycle 9 to satisfy a linter would be
# falsifying the log. They are read by nobody at install time.

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


URL_RE = re.compile(r"https://[A-Za-z0-9.-]+/downloads/([A-Za-z0-9._+-]+)")

# Cycle 65: README and GITHUB_README pinned
#   .../releases/download/v0.1.21/specpack_mcp-0.1.21-py3-none-any.whl
# The scan above only looked at /downloads/ URLs, so a GitHub release URL was invisible to it
# and rotted one release behind silently while the gate stayed green. A README that names a
# version is the cycle-41 class: the page is right and the instruction beside it is dead.
PINNED_RELEASE_RE = re.compile(
    r"https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/releases/download/v\d[^\"\s)]*")

# The stable alias carries a placeholder version because pip validates the
# filename before reading metadata; there is no version-free wheel name.
ALIAS = "specpack_mcp-0.0.0-py3-none-any.whl"


def is_alias(name):
    return name == ALIAS


def wheel_name_ok(name):
    """Does pip's own wheel-name parser accept this filename?

    Uses packaging's parser, which is what pip calls. Deliberately NOT a regex:
    the whole point is to agree with pip, not with my idea of a wheel name.
    Returns (ok, message).
    """
    try:
        from packaging.utils import parse_wheel_filename
    except ImportError as e:  # packaging ships with pip; be explicit if absent
        return None, f"packaging unavailable: {e}"
    try:
        parse_wheel_filename(name)
        return True, ""
    except Exception as e:  # noqa: BLE001 - InvalidWheelFilename et al.
        return False, f"{type(e).__name__}: {e}"


def scan_download_urls():
    """(doc, filename, url) for every /downloads/ reference in the docs."""
    found = []
    for path in DOCS:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for m in URL_RE.finditer(text):
            found.append((os.path.basename(path), m.group(1), m.group(0)))
    return found


def problems_for(urls, downloads_dir):
    """The checker as a pure function, so the controls can run it on bad input."""
    out = []
    for doc, name, url in urls:
        if not os.path.exists(os.path.join(downloads_dir, name)):
            out.append(f"{doc}: {name} is not served by {downloads_dir}")
            continue
        if name.endswith(".whl"):
            ok, msg = wheel_name_ok(name)
            if ok is False:
                out.append(f"{doc}: {name} is not a filename pip will install ({msg})")
        if re.search(r"-\d+\.\d+(\.\d+)*-(py3|tar)", name) and not is_alias(name):
            out.append(f"{doc}: pins versioned filename {name} "
                       f"(rots on the next release; use the stable alias)")
    return out


def main():
    if not os.path.isdir(DOWNLOADS):
        check("www/downloads exists", False, DOWNLOADS)
        return finish()

    urls = scan_download_urls()
    check("docs reference at least one download URL", bool(urls), f"{len(urls)} refs")
    docs_seen = sorted({d for d, _, _ in urls})
    print(f"      docs scanned: {', '.join(docs_seen)}")

    probs = problems_for(urls, DOWNLOADS)
    check("every documented download URL is served by a pip-installable name",
          not probs, "" if not probs else f"{len(probs)} bad: " + "; ".join(probs[:3]))

    # Every wheel the docs name must parse the way pip parses it. Redundant with
    # the check above on purpose: a future edit that loosens problems_for must
    # not be able to drop this assertion silently.
    wheels = sorted({n for _, n, _ in urls if n.endswith(".whl")})
    check("docs name at least one wheel", bool(wheels), f"{wheels}")
    unparseable = []
    for name in wheels:
        ok, msg = wheel_name_ok(name)
        if ok is None:
            check("pip's wheel-name parser is available", False, msg)
            break
        if not ok:
            unparseable.append(f"{name} ({msg})")
    else:
        check("every documented wheel filename is one pip accepts",
              not unparseable, "; ".join(unparseable)[:200])

    # The alias exists and is the newest build, byte for byte.
    check("stable alias published", os.path.exists(os.path.join(DOWNLOADS, ALIAS)), ALIAS)

    versioned = sorted(n for n in os.listdir(DOWNLOADS)
                       if re.fullmatch(r"specpack_mcp-\d[^-]*-py3-none-any\.whl", n)
                       and not is_alias(n))
    check("a versioned wheel is published", bool(versioned), f"{versioned}")
    if versioned:
        alias = ALIAS
        newest = versioned[-1]
        same = open(os.path.join(DOWNLOADS, alias), "rb").read() == open(
            os.path.join(DOWNLOADS, newest), "rb").read()
        check("alias is byte-identical to the newest versioned wheel", same, newest)

        # And SHA256SUMS describes that same versioned wheel, AND the alias.
        sums_p = os.path.join(DOWNLOADS, "SHA256SUMS")
        if os.path.exists(sums_p):
            with open(sums_p, encoding="utf-8") as f:
                sums = f.read()
            check("SHA256SUMS lists the newest wheel", newest in sums, newest)
            # Cycle 43: the alias MUST be listed. Cycle 42 asserted the reverse
            # ("SHA256SUMS does not list the alias") so that one of our own
            # helper scripts could keep using `tail -1`. That bought an internal
            # convenience with a broken promise: the page says "Verify the
            # download yourself", links SHA256SUMS, and the file it tells the
            # reader to install was missing from it -- measured,
            # `sha256sum -c SHA256SUMS` exits 1. A checksum list that omits the
            # advertised artifact is the defect; the consumer gets fixed.
            check("SHA256SUMS lists the alias the page tells readers to install",
                  alias in sums, alias)
            # The alias must carry the same hash as the versioned wheel it copies.
            sums_map = {}
            for line in sums.splitlines():
                parts = line.split()
                if len(parts) == 2:
                    sums_map[parts[1]] = parts[0]
            check("alias's listed hash equals the newest wheel's hash",
                  sums_map.get(alias) and sums_map.get(alias) == sums_map.get(newest),
                  f"alias={str(sums_map.get(alias))[:12]} newest={str(sums_map.get(newest))[:12]}")
        else:
            check("SHA256SUMS exists", False, sums_p)

    # The page must not offer a bare PyPI install of a name this project does
    # not control: measured 2026-12-11 that command installs an unrelated 0.1.0.
    # Scoped to the <pre> install blocks on purpose -- prose may (and should)
    # name the command to warn people away from it.
    page = os.path.join(GENESIS, "www", "index.template.html")
    if os.path.exists(page):
        with open(page, encoding="utf-8") as f:
            html = f.read()
        blocks = re.findall(r"<pre><code>(.*?)</code></pre>", html, re.S)
        commands = [ln for b in blocks for ln in b.splitlines()
                    if "pip install" in ln]
        bare = [c for c in commands
                if re.search(r"pip install\s+\"?specpack-mcp(\[yaml\])?\"?\s*$", c.strip())]
        check("page's install block does not offer a bare PyPI install",
              not bare, "; ".join(bare)[:120])

        # The page's install block must not pin a version either -- the same rot
        # as the docs, one surface later (cycle 41 fixed docs and left the page).
        pinned = [c for c in commands
                  if re.search(r"specpack_mcp-\d+\.\d+", c)]
        check("page's install block does not pin a version", not pinned,
              "; ".join(pinned)[:140])

    # Negative control A: the historical dead URL must be rejected.
    bad = [("LAUNCH.md",
            "specpack_mcp-0.1.2-py3-none-any.whl",
            "https://specpack.web.app/downloads/specpack_mcp-0.1.2-py3-none-any.whl")]
    caught = problems_for(bad, DOWNLOADS)
    check("control: the historical 0.1.2 URL is caught", len(caught) >= 1,
          caught[0] if caught else "checker accepted a dead URL")

    # Negative control B: the cycle-41 alias name must be rejected by the same
    # parser this test relies on. If packaging ever accepts `latest`, this test
    # is no longer able to catch that class and says so.
    ok, msg = wheel_name_ok("specpack_mcp-latest-py3-none-any.whl")
    check("control: the cycle-41 '-latest-' alias is rejected by pip's parser",
          ok is False, msg or "parser accepted 'latest' -- this guard is blind")

    # Cycle 65: a GitHub release URL pinning a version rots exactly like a /downloads/ pin,
    # and the scan above could not see it (measured: README and GITHUB_README both still
    # named v0.1.21 while the release under test was 0.1.22, and the gate was green).
    pinned = []
    for path in DOCS:
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for m in PINNED_RELEASE_RE.finditer(text):
            pinned.append((os.path.basename(path), m.group(0)))
    check("no doc pins a versioned GitHub release URL",
          not pinned,
          "" if not pinned else "; ".join(f"{d}: {u[:70]}" for d, u in pinned[:3]))

    # And the control: the historical line must be caught by that same predicate.
    historic = ("https://github.com/specpackdev/specpack-mcp/releases/download/"
                "v0.1.21/specpack_mcp-0.1.21-py3-none-any.whl")
    caught = PINNED_RELEASE_RE.search(historic)
    check("control: the pinned v0.1.21 release URL is caught",
          bool(caught), caught.group(0)[:60] if caught else "predicate missed the historical line")

    return finish()


def finish():
    bad = [n for n, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(bad)}/{len(checks)} passed")
    if bad:
        print("FAILED: " + "; ".join(bad))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
