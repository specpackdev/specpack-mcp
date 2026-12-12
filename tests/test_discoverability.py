"""Is the published page discoverable, and does it still say what it says?

Every earlier cycle verified that the page *works*: download, install, MCP
session. None asked whether anything could *find* it. Measured in cycle 32:

    /robots.txt    HTTP 404
    /sitemap.xml   HTTP 404
    <link rel=canonical>  absent
    og:/twitter: tags      absent

So the page was reachable only by someone who already had the URL — which, with
no launch channel (P-005) and one directory queue, meant nobody. That is a
distribution defect, and like every other one in this repo it gets a test.

Checks (no network needed):
  1. render_site.py generates robots.txt and sitemap.xml next to index.html
  2. robots.txt points at the sitemap on the SAME host the page is served from
  3. sitemap.xml is well-formed XML and its <loc> matches that host
  4. the rendered page carries a canonical link, og:title/og:url and ld+json
  5. the canonical host equals the host in the install command
     (a page that canonicalises to one host and installs from another is the
      cycle-4 stale-URL defect wearing a hat)
  6. negative control: a template with the crawler block removed must FAIL
     check 4, so the test is not decoration

Run: python3 tests/test_discoverability.py
"""
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

GENESIS = os.path.expanduser("~/genesis")
WWW = os.path.join(GENESIS, "www")
RENDER = os.path.join(GENESIS, "render_site.py")
TEMPLATE = os.path.join(WWW, "index.template.html")
INDEX = os.path.join(WWW, "index.html")

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def host_of(url):
    m = re.match(r"https://([A-Za-z0-9.-]+)", url or "")
    return m.group(1) if m else None


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main():
    # 1. generated files exist
    robots_p = os.path.join(WWW, "robots.txt")
    sitemap_p = os.path.join(WWW, "sitemap.xml")
    check("robots.txt generated", os.path.exists(robots_p), robots_p)
    check("sitemap.xml generated", os.path.exists(sitemap_p), sitemap_p)
    if not (os.path.exists(robots_p) and os.path.exists(sitemap_p)):
        return finish()

    robots = read(robots_p)
    sitemap = read(sitemap_p)
    html = read(INDEX)

    # base host, taken from the page's own install command (ground truth)
    m = re.search(r"pip install \"(https://[A-Za-z0-9.-]+)/downloads/", html)
    check("page still carries an install URL", bool(m))
    base_host = host_of(m.group(1)) if m else None

    # 2. robots points at the sitemap on the same host
    sm = re.search(r"^Sitemap:\s*(\S+)\s*$", robots, re.M)
    check("robots.txt declares a sitemap", bool(sm))
    sm_url = sm.group(1) if sm else ""
    check("robots sitemap host == install host",
          bool(sm_url) and host_of(sm_url) == base_host,
          f"{host_of(sm_url)} vs {base_host}")
    check("robots.txt does not disallow everything",
          "Disallow: /" not in robots.replace("Disallow: /*.json", ""))

    # 3. sitemap is real XML naming the same host
    loc = ""
    try:
        root = ET.fromstring(sitemap)
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [e.text.strip() for e in root.findall(".//s:loc", ns) if e.text]
        loc = locs[0] if locs else ""
        check("sitemap.xml is well-formed and has a <loc>", bool(loc), loc)
    except ET.ParseError as e:
        check("sitemap.xml is well-formed and has a <loc>", False, str(e))
    check("sitemap <loc> host == install host",
          bool(loc) and host_of(loc) == base_host, f"{host_of(loc)} vs {base_host}")

    # 4. the page itself carries crawler metadata
    for label, ok in metadata_failures(html):
        check(label, not ok, "missing" if ok else "")

    # 5. canonical host agrees with the install host
    cm = re.search(r'<link[^>]+rel="canonical"[^>]+href="(https://[^"]+)"', html)
    check("canonical host == install host",
          bool(cm) and host_of(cm.group(1)) == base_host,
          f"{host_of(cm.group(1)) if cm else None} vs {base_host}")

    # 6. IndexNow key file: exactly one, its content is its own name, and the
    #    renderer (not some other tool) produced it. The key is the whole
    #    handshake for Bing/Yandex/Seznam — there is no account to log into — so
    #    a second file or a mismatched body silently breaks indexing.
    txts = [f for f in os.listdir(WWW)
            if re.fullmatch(r"[0-9a-f]{32}\.txt", f)]
    check("exactly one IndexNow key file", len(txts) == 1, str(txts))
    if len(txts) == 1:
        kname = txts[0]
        kbody = read(os.path.join(WWW, kname)).strip()
        check("indexnow key file content == its own name",
              kbody == kname[:-4])
    if sm_url:
        key_loc = f"{sm_url.rsplit('/sitemap.xml', 1)[0]}/{txts[0]}" if txts else ""
        check("indexnow key location is on the sitemap host",
              bool(txts) and host_of(key_loc) == base_host, key_loc)

    # 7. negative control: strip the crawler block from a copy of the template,
    #    render it, and run THE SAME predicate. If the predicate still passes,
    #    it is decoration — this repo has caught that eleven cycles running.
    tpl = read(TEMPLATE)
    mutated = re.sub(
        r"<link rel=\"canonical\".*?</script>\s*(?=<style>)",
        "", tpl, flags=re.S)
    check("control: mutation actually removed something", mutated != tpl)
    if mutated != tpl:
        page = mutated.replace("{{BASE}}", f"https://{base_host}")
        page = re.sub(r"\{\{[A-Z_]+\}\}", "x", page)
        caught = [label for label, missing in metadata_failures(page) if missing]
        check("control: same predicate catches the stripped page",
              len(caught) >= 3, f"{len(caught)} caught: {caught[:3]}")

    return finish()


def metadata_failures(html):
    """The metadata predicate, returned as (label, is_missing).

    Extracted so the negative control runs exactly this code on a mutant
    template rather than a second, weaker copy of the rules.
    """
    return [
        ("canonical link present",
         not re.search(r'<link[^>]+rel="canonical"[^>]+href="https://', html)),
        ("og:title present", 'property="og:title"' not in html),
        ("og:url present", 'property="og:url"' not in html),
        ("ld+json block present", "application/ld+json" not in html),
    ]


def finish():
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print(f"\n{passed}/{total} checks passed")
    if passed != total:
        print("DISCOVERABILITY FAILED")
        return 1
    print("DISCOVERABILITY VERIFIED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
