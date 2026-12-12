#!/usr/bin/env python3
"""The landing page must link the artifact the gate actually built.

Why this exists (cycle 23): the package was bumped to 0.1.1 and the gate built
`specpack_mcp-0.1.1-...whl`, but the page template still said `0.1.0` — and the
renderer, which derives the version from what is published, had no `{{WHL}}`
placeholder to put it in. Rendering would either fail on an unreplaced
placeholder or advertise a filename that is not served. Same class as cycle 4
(dist/ vs www/downloads/ drift) and cycle 10 (stale build behind a live host):
the page claimed a file nobody could download.

Checks, all structural, no network:
  1. The template contains no version-literal artifact name.
  2. render_site.py substitutes the placeholders the template uses.
  3. Rendering against this dist/ produces a page with exactly the built
     filenames in it, and no version the dist/ does not contain.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
GENESIS = ROOT.parent.parent

checks = 0
fails = []


def check(name, cond, detail=""):
    global checks
    checks += 1
    if cond:
        print(f"  OK   {name}")
    else:
        print(f"  FAIL {name}  {detail}")
        fails.append(name)


tpl_path = GENESIS / "www" / "index.template.html"
render_path = GENESIS / "render_site.py"
tpl = tpl_path.read_text(encoding="utf-8")
renderer = render_path.read_text(encoding="utf-8")

# 1. No hardcoded artifact filename in the template.
hard = re.findall(r"[A-Za-z0-9_.-]*specpack_mcp-\d[^\s\"'<>)]*", tpl)
check("template hardcodes no artifact filename", not hard, f"found {hard}")

# 2. Every placeholder the template uses must be substituted by the renderer.
used = set(re.findall(r"\{\{([A-Z_]+)\}\}", tpl))
subst = set(re.findall(r'\.replace\("\{\{([A-Z_]+)\}\}"', renderer))
missing = used - subst
check("renderer substitutes every placeholder the template uses",
      not missing, f"unsubstituted: {sorted(missing)}")
check("template links the sdist by placeholder", "{{TAR}}" in tpl,
      f"TAR={'{{TAR}}' in tpl}")
# Cycle 42: the install block and the wheel link use the STABLE alias, not
# {{WHL}}. A page printing {{WHL}} is correct until the next release and then
# 404s -- measured: cycle 41 fixed README/LAUNCH but left the page pinned, and
# the page's own install command broke on the following release. The alias must
# still be the built wheel's bytes (asserted below).
check("template links the wheel via the stable alias placeholder",
      "{{ALIAS}}" in tpl, f"ALIAS={'{{ALIAS}}' in tpl}")

# 3. Render against this dist/ and compare with the real artifacts.
built = sorted(p.name for p in (ROOT / "dist").glob("specpack_mcp-*"))
if not built:
    print("\n  SKIP render check: no artifacts in dist/ (run ./release.sh first)")
else:
    sys.path.insert(0, str(GENESIS))
    import subprocess
    out = GENESIS / "www" / "index.html"
    before = out.read_text(encoding="utf-8") if out.exists() else None
    try:
        r = subprocess.run([sys.executable, str(render_path)],
                           capture_output=True, text=True, timeout=60)
        check("renderer exits 0 against the current dist/",
              r.returncode == 0, (r.stdout + r.stderr).strip()[-300:])
        if r.returncode == 0:
            page = out.read_text(encoding="utf-8")
            for art in built:
                if art.endswith(".whl"):
                    continue  # linked through the alias; checked below
                check(f"page links built artifact {art}", art in page)
            linked = set(re.findall(r"specpack_mcp-[0-9][^\s\"'<>)]*", page))
            # The page may only name versioned files that exist in dist/, plus
            # the stable alias (whose bytes are asserted equal to the wheel).
            extras = linked - set(built) - {"specpack_mcp-0.0.0-py3-none-any.whl"}
            check("page names no versioned artifact that dist/ does not contain",
                  not extras, f"stale names on page: {sorted(extras)}")

            # The alias the page prints must be the built wheel, byte for byte.
            alias_page = re.findall(r"specpack_mcp-0\.0\.0-py3-none-any\.whl", page)
            check("page prints the stable alias for the wheel", bool(alias_page),
                  f"{len(alias_page)} occurrences")
            published = GENESIS / "www" / "downloads" / "specpack_mcp-0.0.0-py3-none-any.whl"
            wheels = [p for p in (ROOT / "dist").glob("*.whl")]
            if published.exists() and wheels:
                same = (published.read_bytes() == wheels[0].read_bytes())
                check("published alias is the wheel this gate built", same,
                      f"{wheels[0].name} vs alias")
            else:
                check("published alias exists for comparison", False, str(published))
    finally:
        # Leave the file as found so a test run never changes what is published.
        if before is not None:
            out.write_text(before, encoding="utf-8")

print(f"\n{checks - len(fails)}/{checks} checks passed")
if fails:
    print("FAILURES:")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("PAGE-ARTIFACT WIRING VERIFIED")
