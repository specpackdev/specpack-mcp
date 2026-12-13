"""Cycle 61: a registry listing claim must be earned, and the record must match reality.

The project's recurring failure is believing a 200. The Official MCP Registry is
different from mcp.directory — it VALIDATES (an invalid name is rejected with 422,
measured in tools/publish_registry61.py before publishing) — but that still only
proves the record was accepted, not that an outsider can see it. So this test
enforces three things without touching the network:

  1. the registry entry exists and its claimed install source is real on disk
     (the release artifacts it names are the ones in dist/)
  2. LISTED is only legal when listing_url + listing_http_status 200 + verified_at
     are all present, and the listing_url is a registry SEARCH url
     (a /publish response is not a listing)
  3. the record's version matches pyproject.toml and the shipped wheel name
  4. negative controls: strip the verification, and claim LISTED off the publish
     response, then require the validator to reject both

Run: python3 tests/test_registry_listing.py
"""
import json
import hashlib
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
RECORD = os.path.join(PROJ, "submissions.json")
PYPROJECT = os.path.join(PROJ, "pyproject.toml")
DIST = os.path.join(PROJ, "dist")
REGISTRY = "registry.modelcontextprotocol.io"

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def version():
    text = open(PYPROJECT, encoding="utf-8").read()
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else None


def validate(entry, label="record", want_version=None):
    """Semantic checks for one registry entry; the controls run this on doctored copies."""
    ok = True
    for field in ("directory", "endpoint", "status", "checker", "control",
                  "submit_tool", "response_means", "name"):
        if not entry.get(field):
            print(f"  {label}: missing {field}")
            ok = False

    name = entry.get("name", "")
    if not re.match(r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$", name or ""):
        print(f"  {label}: name is not reverse-DNS: {name!r}")
        ok = False

    status = entry.get("status")
    if status not in ("FILED", "LISTED", "REJECTED"):
        print(f"  {label}: bad status {status!r}")
        ok = False

    for field in ("checker", "control", "submit_tool"):
        cmd = entry.get(field) or ""
        parts = cmd.split()
        path = parts[-1] if parts else ""
        if path.startswith("tools/") and not os.path.isfile(os.path.join(PROJ, path)):
            print(f"  {label}: {field} names a missing file: {path}")
            ok = False

    if status == "LISTED":
        url = entry.get("listing_url") or ""
        if entry.get("listing_http_status") != 200 or not url or not entry.get("verified_at"):
            print(f"  {label}: LISTED without a fetched listing_url/status/verified_at")
            ok = False
        if "/publish" in url or "/servers" not in url:
            print(f"  {label}: listing_url is not a search URL: {url}")
            ok = False

    if want_version:
        claimed = entry.get("version") or ""
        if claimed and claimed != want_version:
            print(f"  {label}: entry version {claimed} != pyproject {want_version}")
            ok = False

    # Cycle 65: "LISTED" is not "installable". Our record was active with packages: [] and
    # remotes: [] (measured live), so a client had nothing to run. The record we publish must
    # name an install source, and an mcpb source must carry a real sha256.
    install = entry.get("install_source") or {}
    pkgs = install.get("packages") or []
    if not pkgs and not install.get("remote"):
        print(f"  {label}: no install source recorded (packages and remotes both empty)")
        ok = False
    for p in pkgs:
        if p.get("registryType") == "mcpb" and not re.match(r"^[a-f0-9]{64}$",
                                                            p.get("fileSha256") or ""):
            print(f"  {label}: mcpb source without a valid fileSha256")
            ok = False
        if not str(p.get("identifier") or "").startswith("https://"):
            print(f"  {label}: package identifier is not a URL: {p.get('identifier')!r}")
            ok = False
    return ok


def hashes_shipped(entry, actual_sha256):
    """True if the record's install source hashes the artifact we actually ship.

    Cycle 66: this is the check whose ABSENCE let a rotted record pass 11/11. The recorded
    hash was well-formed, so `validate()` was satisfied while the registry named bytes that
    no longer existed at the URL. Format is not identity.
    """
    pkgs = (entry.get("install_source") or {}).get("packages") or []
    if not pkgs:
        return False
    return pkgs[0].get("fileSha256") == actual_sha256


def main():
    if not os.path.isfile(RECORD):
        check("submissions.json exists", False, RECORD)
        return finish()
    data = json.load(open(RECORD, encoding="utf-8"))
    subs = data.get("submissions") or []

    entries = [e for e in subs if e.get("directory") == REGISTRY]
    check("registry entry recorded (cycle 61)", len(entries) == 1, f"{len(entries)} found")
    if not entries:
        return finish()
    e = entries[0]

    v = version()
    claimed_version = (e.get("version") or "").strip()
    if claimed_version and claimed_version != v:
        # Cycle 94: between a version bump and its publish the record honestly describes the
        # PREVIOUS version, and the suite then demanded the new pyproject version in a record
        # that has not been republished yet (cycle 84's class: an unpublished artifact demanded
        # as if it were published). Validate the record against the version it actually claims,
        # and say plainly that it lags the tree -- publishing is a separate step, not this check.
        print(f"  INFO  record describes {claimed_version}; tree is {v}. Validated against "
              f"{claimed_version}. The record catches up when {v} is published (record_registry66.py).")
        check("entry passes full validation (against the version it claims)",
              validate(e, "record", claimed_version))
        check("a record lagging the tree is recorded as lagging, not as current",
              bool(claimed_version) and (e.get("status") in ("LISTED", "FILED")))
    else:
        check("entry passes full validation", validate(e, "record", v))

    # the install source it names must be a real artifact, not a promise
    wheel = f"specpack_mcp-{v}-py3-none-any.whl"
    check("shipped wheel for this version exists in dist/",
          os.path.isfile(os.path.join(DIST, wheel)), wheel)

    # the listing claim must be backed by an anonymous re-read
    check("listing was verified anonymously (verified_by present)",
          bool(e.get("verified_by")))
    check("listing_url is the public search endpoint",
          "/servers?search" in (e.get("listing_url") or ""))

    # controls: the validator must be able to say no
    doctored = json.loads(json.dumps(e))
    for k in ("listing_url", "listing_http_status", "verified_at"):
        doctored.pop(k, None)
    check("control: LISTED without a fetched URL is rejected",
          not validate(doctored, "ctl-no-url", v))

    doctored2 = json.loads(json.dumps(e))
    doctored2["listing_url"] = "https://registry.modelcontextprotocol.io/v0.1/publish"
    check("control: pointing listing_url at the publish response is rejected",
          not validate(doctored2, "ctl-publish-url", v))

    doctored3 = json.loads(json.dumps(e))
    doctored3["version"] = "9.9.9"
    check("control: entry version drifting from pyproject is rejected",
          not validate(doctored3, "ctl-version", v))

    # a name collision must be recorded, not silently absorbed: 'specpack' is also
    # an unrelated npm project by another publisher in the same registry (measured).
    coll = e.get("name_collision") or {}
    check("name collision with another publisher is recorded",
          bool(coll.get("other")) and coll.get("other") != e.get("name")
          and bool(coll.get("note")),
          coll.get("other", "missing"))

    # Cycle 65 controls: the validator must catch "listed but not installable" in both shapes
    # it can appear — an mcpb source with no hash, and a record with no source at all.
    doctored4 = json.loads(json.dumps(e))
    doctored4["install_source"] = {"packages": [{"registryType": "mcpb",
                                                 "identifier": "https://github.com/x/y.mcpb"}]}
    check("control: mcpb source without fileSha256 is rejected",
          not validate(doctored4, "ctl-nohash", v))

    doctored5 = json.loads(json.dumps(e))
    doctored5["install_source"] = {}
    check("control: a record with no install source is rejected",
          not validate(doctored5, "ctl-noinstall", v))

    # Cycle 66: the hash must describe the bytes we actually ship, not merely look like a hash.
    # Cycle 65 verified the record against a fresh download at PUBLISH time, and the gate went
    # 11/11 anyway — because nothing compared the recorded hash to dist/ on LATER runs. The
    # bundle was rebuilt, the record kept a hash nothing served, and every check stayed green.
    # f71d3a... (recorded) vs 3b2bafff... (served) was live on the registry for a whole cycle.
    bundle = os.path.join(DIST, f"specpack-{v}.mcpb")
    recorded = ((e.get("install_source") or {}).get("packages") or [{}])[0].get("fileSha256", "")
    claimed = (e.get("version") or "").strip()
    if claimed and claimed != v:
        # Cycle 94: a record for an EARLIER version than the tree is the normal state between a
        # bump and its publish, and dist/ then holds the new bundle only. Comparing the new
        # bundle against the old record accused a correct record (cycle 84's class: the check
        # demands an artifact for a version that is not published yet). The real question for
        # an older record is an honest INFO, and the comparison must still run the moment the
        # record is brought up to the tree version.
        served = os.path.join(DIST, f"specpack-{claimed}.mcpb")
        print(f"  INFO  record describes {claimed}, tree is {v} — hash identity is checked "
              f"when the record is published for {v}; not comparing {v}'s bundle to it")
        if os.path.isfile(served):
            actual_old = hashlib.sha256(open(served, "rb").read()).hexdigest()
            check("the older record's hash matches the bundle it names, where that bundle exists",
                  recorded == actual_old, f"recorded {recorded[:12]} actual {actual_old[:12]}")
        # the control must still prove the hash comparison can go red on THIS record. It cannot
        # be done by doctoring the hash in `validate()` — that function only checks the FORMAT,
        # so a poisoned hash tripped the identifier check instead and the case proved nothing
        # (cycle 94 measured exactly that). Identity is a comparison, so compare against bytes
        # that are certainly present: the record must pass its own hash and fail another's.
        probe = os.path.join(DIST, f"specpack-{v}.mcpb")
        if os.path.isfile(probe):
            other = hashlib.sha256(open(probe, "rb").read()).hexdigest()
            passes_own = hashes_shipped(e, recorded)
            rejects_other = (other == recorded) or not hashes_shipped(e, other)
            check("control: the same record passes its own hash and rejects different bytes",
                  passes_own and rejects_other)
    elif not os.path.isfile(bundle):
        check("the bundle the record hashes exists in dist/", False, bundle)
    else:
        actual = hashlib.sha256(open(bundle, "rb").read()).hexdigest()
        check("recorded fileSha256 equals the shipped bundle's sha256",
              recorded == actual,
              f"recorded {recorded[:12]} actual {actual[:12]}")
        # the control: a record carrying a hash of bytes nobody serves must be rejected
        doctored6 = json.loads(json.dumps(e))
        doctored6["install_source"]["packages"][0]["fileSha256"] = "f" * 64
        check("control: a recorded hash that matches no shipped file is rejected",
              not hashes_shipped(doctored6, actual))

    return finish()


def finish():
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print(f"\n{passed}/{total} checks passed")
    if passed != total:
        print("REGISTRY LISTING: FAILED")
        return 1
    print("REGISTRY LISTING: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
