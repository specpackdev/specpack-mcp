"""Cycle 76: does any surface warn the reader about the same-name project?

Measured defect this closes (2026-12-12, no credentials):
  Official MCP Registry, query "specpack": 7 records, and the FIRST is
  `io.github.THE-KIPDEV/specpack` 0.1.0 (npm `specpack`, published
  2026-09-18, 47 downloads/week) — a different product that lints/generates
  CLAUDE.md and Cursor rules. Ours sorts LAST in the same response.
  `specpack` does not exist on PyPI (404); `specpack-mcp` is ours at 0.1.0.
  Until this cycle no surface of this project mentioned any of that, so a
  stranger who searched the name landed on a different project and had no way
  to tell. A name collision is a distribution defect: it costs the first
  install exactly like a dead URL does.

Checks (offline — the facts are pinned as measured values, and the gate must
not depend on a third party's ranking at run time):
  1. the README states the collision, names the namesake by npm package name,
     and gives the registry identifier that disambiguates
  2. the rendered landing page states it too (rendered by render_site.py, so
     this fails if the template loses the paragraph)
  3. both surfaces agree on the same identifier and the same namespace
  4. the page claim is not merely "there is another package" but names what
     the OTHER project does, so a reader can recognise it
  5. the README claim counts: the same disclaimer string appears in the
     published repo README too (it is copied by stage_public_repo.sh)
  6. negative control: strip the paragraph from a template copy -> must FAIL

Run: python3 tests/test_namesake_disclosure.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from surfaces import read_repo_readme  # noqa: E402

GENESIS = os.path.expanduser("~/genesis")
WWW = os.path.join(GENESIS, "www")
TEMPLATE = os.path.join(WWW, "index.template.html")
RENDER = os.path.join(GENESIS, "render_site.py")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
IDENT = "io.github.specpackdev/specpack-mcp"
NAMESAKE = "THE-KIPDEV"

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))


def render(template_path, out_dir):
    """Render the page with the REAL renderer against a throwaway HOME.

    render_site.py resolves `~/genesis/www` at import time, so the honest way to
    render a mutant template is a fake HOME whose `genesis/` holds that
    template plus the real published downloads and site.url. Nothing in the real
    tree is touched.
    """
    home = tempfile.mkdtemp(prefix="namesake76_home_")
    site = os.path.join(home, "genesis", "www")
    os.makedirs(site)
    shutil.copy2(template_path, os.path.join(site, "index.template.html"))
    os.symlink(os.path.join(WWW, "downloads"), os.path.join(site, "downloads"))
    shutil.copy2(os.path.join(GENESIS, "site.url"),
                 os.path.join(home, "genesis", "site.url"))
    env = dict(os.environ, HOME=home)
    r = subprocess.run([sys.executable, RENDER], capture_output=True, text=True,
                       env=env, cwd=site)
    idx = os.path.join(site, "index.html")
    log = (r.stdout + r.stderr).strip()[-300:]
    if not os.path.exists(idx):
        return None, log or f"renderer exited {r.returncode}"
    with open(idx, encoding="utf-8") as f:
        return f.read(), log


def lower(s):
    return re.sub(r"\s+", " ", s).lower()


# ---- 1 & 3 & 4: README ----------------------------------------------------
readme = open(README, encoding="utf-8").read()
r_low = lower(readme)
check("README states the name collision", "name collision" in r_low)
check("README names the namesake project by its npm name",
      "npm package `specpack`" in readme or "npm package specpack" in r_low)
check("README says what the OTHER project does (CLAUDE.md / Cursor rules)",
      "claude.md" in r_low and "cursor" in r_low)
check("README gives the registry identifier that disambiguates", IDENT in readme)
check("README names the PyPI situation truthfully",
      "`specpack` does not exist" in readme or "specpack does not exist" in r_low)

# ---- 2 & 3 & 4: rendered page --------------------------------------------
html, log = render(TEMPLATE, None)
check("the page renders", bool(html), log.strip()[:120])
if html:
    p_low = lower(html)
    check("the page states the collision", "name collision" in p_low)
    check("the page names what the namesake does",
          "claude.md" in p_low and "cursor" in p_low)
    check("the page gives the same registry identifier", IDENT in html)
    check("the page does not silently drop the PyPI truth",
          "specpack-mcp" in html and "pypi" in p_low)

# ---- 5: the repository README (the surface a stranger lands on) ----------
# Cycle 77: this check used to re-assert the site README twice and claim to
# cover "the published repo README". Measured live: github.com/specpackdev/
# specpack-mcp main had 0 mentions of the namesake — the disclosure never
# reached the one surface search results point at.
# Cycle 78: cycle 77's fix named the file `GITHUB_README.md`, which is the
# maintainer-side source. stage_public_repo.sh copies it OVER README.md, so a
# clone has no file by that name at all: the check passed here and FAILED for
# every reader (6/6 repo-README assertions red on a fresh clone). The surface
# is "the repository README", not a filename — resolve it and say which file
# was read. Offline form; the live copy is verified in tools/verify77_live.sh.
gh, gh_name = read_repo_readme(ROOT)
gh_low = lower(gh)
check("the repo README exists", bool(gh), f"read {gh_name or 'no README'}")
check("the repo README states the name collision", "name collision" in gh_low)
check("the repo README names the namesake by npm name",
      "npm package `specpack`" in gh or "npm package specpack" in gh_low)
check("the repo README says what the OTHER project does",
      "claude.md" in gh_low and "cursor" in gh_low)
check("the repo README gives the same registry identifier", IDENT in gh)
check("the repo README names the PyPI situation truthfully",
      "`specpack` does not exist" in gh or "specpack does not exist" in gh_low)

# ---- 6: negative control ------------------------------------------------
tmpdir = tempfile.mkdtemp(prefix="nc76_")
mutant = os.path.join(tmpdir, "index.template.html")
src = open(TEMPLATE, encoding="utf-8").read()
stripped = re.sub(r"<p>\s*<b>Name collision.*?</p>", "", src, flags=re.S)
with open(mutant, "w", encoding="utf-8") as f:
    f.write(stripped)
check("control: the mutation really removed the paragraph",
      stripped != src and "Name collision" not in stripped)
m_html, m_log = render(mutant, None)
check("control: page WITHOUT the paragraph fails the collision check",
      bool(m_html) and "name collision" not in lower(m_html),
      m_log.strip()[:100])

# ---- report -------------------------------------------------------------
passed = sum(1 for _, ok, _ in checks if ok)
for name, ok, detail in checks:
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
print(f"\n{passed}/{len(checks)} checks passed")
if passed != len(checks):
    sys.exit(1)
print("NAMESAKE DISCLOSURE PRESENT ON BOTH SURFACES")
