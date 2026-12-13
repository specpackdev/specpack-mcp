#!/usr/bin/env python3
"""Cycle 62: every surface we publish must link to the Glama listing, consistently.

Why this exists. Glama is the first human-readable directory that lists SpecPack:
it was auto-imported from the Official MCP Registry entry (cycle 61) and re-read
anonymously at cycle 62 —

    GET https://glama.ai/mcp/servers/specpackdev/specpack-mcp   -> 200
    <title>SpecPack by specpackdev | Glama</title>
    "Official" badge, our README rendered, version 0.1.21 in the text
    search for "specpack" returns it at position 1 (the name-collision project
    io.github.THE-KIPDEV/specpack is position 2)

That is the first surface a PERSON can read without a package manager. And it
was linked from nowhere we publish. Glama's own contribution rules
(CONTRIBUTING.md of the awesome-mcp-servers list) say an agent must first
contribute the backlink to the original project repository — so a missing
backlink was blocking the one distribution step available without the owner.

A link that exists in one file and not the others re-creates the class this
project has been bitten by since cycle 41: the product is right, the text the
reader receives is not. So the check is not "the file mentions glama" but:

  1. the canonical URL appears in README.md, GITHUB_README.md (which becomes the
     repository and therefore the Glama README), the landing page template, and
     pyproject [project.urls] (shipped inside the wheel METADATA)
  2. the URL is the SAME in all four — one typo'd slug is a 404 for the reader
  3. the slug in the URL matches the repo in pyproject/the registry record, so a
     page cannot point at a different project with a similar name
  4. negative controls: remove the link from each surface in turn and require the
     validator to reject it; point one surface at the collision project and
     require rejection too

Runs offline: it reads files, it does not fetch glama.ai (the live check is
tools/check_glama_listing62.py, run separately, which IS allowed to fail if their
site is down — a network failure must not fail a release gate).

Run: python3 tests/test_listing_backlink.py
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from surfaces import repo_readme  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
GENESIS = os.path.dirname(os.path.dirname(PROJ))
TEMPLATE = os.path.join(GENESIS, "www", "index.template.html")

CANON = "https://glama.ai/mcp/servers/specpackdev/specpack-mcp"
# The other project that also calls itself "specpack" in the registry. Ours must
# never be confused with it: it is io.github.THE-KIPDEV/specpack.
COLLISION = "THE-KIPDEV"

# Cycle 63: a link is not the same as a promise. Cycle 62 added the backlink and
# worded it as "inspect the tool schema and run it in MCP Inspector" -- three
# published surfaces said that, and the page offered neither. Measured on the live
# listing 2026-12-12:
#   6 inspector links on the page, 0 targeting specpack
#   tool names search_operations / describe_operation / call_operation: x0
#   "does not currently have a deployable release": x4
# A Glama release is created from the listing's Dockerfile admin page by a
# signed-in maintainer (glama.ai/mcp/faq), which this project cannot do without an
# account -- so the honest wording is "you can read the README there".
# Phrases that assert something the page does not have. Checked only near the
# canonical link, because the same words elsewhere (e.g. "run it in MCP Inspector"
# as generic advice) are legitimate.
PROMISES = (
    "inspect the tool schema",
    "see its tool schema",
    "run it in mcp inspector",
    "run them with mcp inspector",
    "browse the tools and run",
    "deployable release on glama",  # unless negated nearby; see _promises()
)
NEGATIONS = ("no ", "not ", "does not", "cannot", "without a release", "yet")

SURFACES = [
    ("README.md", os.path.join(PROJ, "README.md")),
    ("GITHUB_README.md", os.path.join(PROJ, "GITHUB_README.md")),
    ("index.template.html", TEMPLATE),
    ("pyproject.toml", os.path.join(PROJ, "pyproject.toml")),
]

# The landing-page template lives in the release checkout, not in the published
# source tree, so a cloner who runs this suite must not be failed for a file they
# were never given. The rule is: check what is present, and say which surfaces were
# checked -- a silent skip would be the defect, an announced one is not.
PAGE_PRESENT = os.path.exists(TEMPLATE)
ACTIVE = [s for s in SURFACES if os.path.exists(s[1])]

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print("%s  %s%s" % ("PASS" if ok else "FAIL", name, ("  [%s]" % detail) if detail else ""))
    return ok


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def glama_urls(text):
    """Every glama listing URL in the text, normalised (no trailing slash/query)."""
    out = set()
    for m in re.finditer(r"https://glama\.ai/mcp/servers/([A-Za-z0-9._@/-]+)", text):
        out.add("https://glama.ai/mcp/servers/" + m.group(1).rstrip("/."))
    return out


def _promises(text):
    """Unbacked claims about the listing, found in the sentence around the link.

    A neighbouring sentence can legitimately contain the same words ("run it in
    MCP Inspector" as advice for YOUR spec), so the window is the sentence that
    carries the canonical URL plus the two sentences after it -- that is where a
    reader reads what the page will do for them. Negated forms ("no deployable
    release yet") are the honest wording and must pass.
    """
    bad = []
    low = text.lower()
    i = low.find(CANON.lower())
    if i < 0:
        return bad
    window = low[i:i + 900]
    for phrase in PROMISES:
        j = window.find(phrase)
        if j < 0:
            continue
        before = window[max(0, j - 120):j]
        if any(n in before for n in NEGATIONS):
            continue  # honest: "no deployable release yet"
        bad.append(phrase)
    return bad


def validate(texts):
    """Pure validator over {surface_name: content}. Returns list of failure strings."""
    fails = []
    for name in (s[0] for s in ACTIVE):
        text = texts.get(name)
        if text is None:
            fails.append("%s: missing" % name)
            continue
        if CANON not in text:
            fails.append("%s: no canonical listing link" % name)
        if COLLISION.lower() in text.lower():
            fails.append("%s: links to the name-collision project" % name)
        others = glama_urls(text) - {CANON}
        if others:
            fails.append("%s: points at %s instead of the canonical URL"
                         % (name, sorted(others)[0]))
        for phrase in _promises(text):
            fails.append("%s: claims %r but the listing has no release" % (name, phrase))
    return fails


def main():
    texts = {}
    for name, path in SURFACES:
        texts[name] = read(path) if os.path.exists(path) else None

    print("  surfaces checked: %s%s" % (
        ", ".join(n for n, _ in ACTIVE),
        "" if PAGE_PRESENT else "  (landing-page template absent in this checkout)"))

    # 1. every surface we have carries the canonical link
    for name, path in ACTIVE:
        has = CANON in texts[name]
        check("%s links to the listing" % name, has, "absent" if not has else "")

    # 2. the link is identical everywhere (one typo is a 404 for the reader)
    found = {n: glama_urls(t) for n, t in texts.items() if t}
    all_same = all(v == {CANON} for v in found.values()) and len(found) == len(ACTIVE)
    check("all surfaces present use the same URL",
          all_same,
          "" if all_same else str({k: sorted(v) for k, v in found.items() if v != {CANON}}))

    # 3. slug agrees with the repository the package declares
    pyproj = texts["pyproject.toml"] or ""
    m = re.search(r'Source\s*=\s*"https://github\.com/([^/"]+)/([^/"]+)"', pyproj)
    agree = bool(m) and (m.group(1).lower() == "specpackdev" and m.group(2) == "specpack-mcp")
    check("pyproject Source is the same repo as the listing slug", agree,
          (m.group(0) if m else "no Source line"))

    # 4. the page does not merely mention glama in prose: it must be an <a href>
    page = texts["index.template.html"] or ""
    if PAGE_PRESENT:
        is_link = bool(re.search(r'<a href="%s"' % re.escape(CANON), page))
        check("landing page links it as a hyperlink, not prose", is_link)
    else:
        check("landing page check announced, not silently skipped", True,
              "template not in this checkout -- gate checkout does check it")

    # 5. globals
    check("no surface names the collision project", not any(
        COLLISION.lower() in (t or "").lower() for t in texts.values()))

    # 6. cycle 63: no surface may promise what the listing does not have
    promised = {n: _promises(t) for n, t in texts.items() if t}
    unbacked = {n: p for n, p in promised.items() if p}
    check("no surface promises a tool schema / Inspector run the listing lacks",
          not unbacked, "" if not unbacked else str(unbacked))
    # and the honest wording must actually be present, so the fix cannot be
    # "delete the backlink" (that is caught above) or "say nothing".
    # Cycle 78: this read `texts["GITHUB_README.md"]`, a filename a clone does not
    # have (stage_public_repo.sh renames it to README.md), so the check was red for
    # every reader. Ask the resolver which file the repository README is here.
    _repo_path, _repo_name = repo_readme(PROJ)
    says_limits = "deployable release" in (texts.get(_repo_name) or "").lower()
    check("repo README states the listing has no deployable release",
          says_limits, "absent" if not says_limits else "")

    # --- negative controls: the validator must reject, not just accept ------
    # Each mutant is built from the REAL current text, so this cannot pass by
    # being out of date with the files. Each names the failure it must produce:
    # a control that goes red for ANY reason measures nothing (cycle 54).
    mutants = []

    for name, _ in ACTIVE:
        mut = dict(texts)
        mut[name] = (mut[name] or "").replace(CANON, "https://example.com/not-it")
        mutants.append(("link removed from %s" % name, mut, "%s: no canonical" % name))

    mut = dict(texts)
    mut["README.md"] = (mut["README.md"] or "").replace(
        CANON, "https://glama.ai/mcp/servers/THE-KIPDEV/specpack")
    mutants.append(("README points at the collision project", mut, "collision"))

    mut = dict(texts)
    if "index.template.html" in [n for n, _ in ACTIVE]:
        mut["index.template.html"] = re.sub(
            r'<a href="%s"' % re.escape(CANON), '<a href="https://glama.ai/mcp/servers/x/y"',
            mut["index.template.html"] or "")
        mutants.append(("page links a different slug", mut, "instead of the canonical URL"))

    mut = dict(texts)
    # In a source release GITHUB_README.md IS README.md (it is copied over), so the
    # control must target whichever file actually becomes the repository README.
    target = "GITHUB_README.md" if "GITHUB_README.md" in [n for n, _ in ACTIVE] else "README.md"
    mut[target] = (mut[target] or "").replace(CANON + ")", ")")
    mutants.append(("repo README has the URL but not as a link target", mut,
                    "%s: no canonical" % target))

    mut = dict(texts)
    mut["pyproject.toml"] = mut["pyproject.toml"].replace(
        "github.com/specpackdev/specpack-mcp", "github.com/someoneelse/other")
    mutants.append(("pyproject Source disagrees with the listing slug", mut,
                    "Source is the same repo"))

    # Cycle 63: put the FALSE wording back, per surface, and require the promise
    # check to reject it -- otherwise the new check would pass on an empty set and
    # measure nothing (cycle 54). The text used is verbatim what cycle 62 shipped.
    FALSE_WORDING = {
        "README.md": ("where you can read this README in a browser.",
                      "where you can read this README, inspect the tool schema and "
                      "run it in MCP\nInspector without downloading anything."),
        "GITHUB_README.md": ("— the same README, readable in a browser.",
                             "— browse the tools and run them with MCP Inspector "
                             "before installing anything."),
        "index.template.html": ("— readable in a browser without downloading anything.",
                                "— where you can read its README, see its tool schema, "
                                "and run it in\n    Inspector against a real spec."),
    }
    for name, (honest, false) in FALSE_WORDING.items():
        if name not in [n for n, _ in ACTIVE]:
            continue
        mut = dict(texts)
        cur = mut[name] or ""
        if honest not in cur:
            print("  control skipped (anchor moved): %s" % name)
            continue
        mut[name] = cur.replace(honest, false)
        mutants.append(("false promise restored in %s" % name, mut,
                        "but the listing has no release"))

    caught = 0
    for label, mut, expect in mutants:
        fails = validate(mut)
        # the repo-agreement check lives in main(), so mirror it here for that mutant
        if "Source is the same repo" in expect:
            pyproj = mut["pyproject.toml"]
            m2 = re.search(r'Source\s*=\s*"https://github\.com/([^/"]+)/([^/"]+)"', pyproj)
            if not (m2 and m2.group(1).lower() == "specpackdev" and m2.group(2) == "specpack-mcp"):
                fails = fails + ["pyproject Source is the same repo"]
        hit = [f for f in fails if expect.lower() in f.lower()]
        if hit:
            caught += 1
            print("  control caught (right reason): %-50s -> %s" % (label, hit[0][:88]))
        else:
            print("  control MISSED/WRONG REASON: %s -> %s" % (label, fails[:1]))
    check("every negative control is rejected for its own reason",
          caught == len(mutants), "%d/%d" % (caught, len(mutants)))

    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print("\n%d/%d checks passed" % (passed, total))
    if passed != total:
        print("LISTING BACKLINK: FAILED")
        return 1
    print("LISTING BACKLINK: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
