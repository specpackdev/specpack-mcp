"""Every directory submission must be a record, not a claim.

Cycle 60 filed SpecPack to mcp.directory. The temptation for the next cycle is
to write "listed" because the form said "Server submitted for review!" — and
that string is measurably not evidence: the same endpoint returned HTTP 200
{"ok":true} for a GitHub repository that DOES NOT EXIST (measured, see
tools/negative_control_mcpdirectory.py). So this test enforces the distinction
the project keeps re-learning: a queued form is not a listing, and a status
field may say LISTED only if a URL for it has been fetched and returned 200.

Checks (no network):
  1. submissions.json parses and has at least the recorded entries
  2. every entry carries directory, endpoint, status, checker, control
  3. every checker/control/submit_tool path actually exists on disk
  4. status is one of FILED / LISTED / REJECTED
  5. any entry claiming LISTED must carry listing_url + listing_http_status 200
     + verified_at, and must NOT rely on a form response
  6. every entry states what its response MEANS (response_means), because that
     sentence is the thing that stops the next cycle from overclaiming
  7. negative control: a doctored entry that claims LISTED off a form 200 with
     no URL must FAIL check 5

Run: python3 tests/test_directory_submissions.py
"""
import json
import os
import stat
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
RECORD = os.path.join(PROJ, "submissions.json")

checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))


def validate(data, label="record"):
    """All the semantic checks, so the control can run them on a doctored copy."""
    ok = True
    subs = data.get("submissions") or []
    if not subs:
        print(f"  {label}: no submissions")
        return False
    for e in subs:
        name = e.get("directory", "?")
        # An entry we never filed has no submission endpoint to name; the honest
        # fields are how_it_appeared + submitted_by_us=False. Requiring an
        # "endpoint" there would force us to invent one, which is the exact class
        # of error this file exists to prevent (a plausible field that means nothing).
        filed_by_us = e.get("submitted_by_us", True)
        required = ["directory", "status", "checker", "response_means"]
        if filed_by_us:
            required.append("endpoint")
        for field in required:
            if not e.get(field):
                print(f"  {label}: {name} missing {field}")
                ok = False
        # whatever the origin, the record must say what a LISTED claim rests on
        if not e.get("control"):
            print(f"  {label}: {name} missing control")
            ok = False
        # only an IMPORTED listing needs the in-run control list: it is the one case
        # where no submission response exists to point at.
        if not filed_by_us and not e.get("control_checks_in_the_same_run"):
            print(f"  {label}: {name} was not filed by us and lists no in-run controls")
            ok = False
        if not filed_by_us and not e.get("how_it_appeared"):
            print(f"  {label}: {name} was not filed by us but does not say how it appeared")
            ok = False
        if e.get("status") not in ("FILED", "LISTED", "REJECTED"):
            print(f"  {label}: {name} bad status {e.get('status')!r}")
            ok = False
        # a tool path named in the record must exist
        for field in ("checker", "control", "submit_tool"):
            cmd = e.get(field)
            if not cmd:
                continue
            parts = cmd.split()
            path = parts[-1] if parts else ""
            if not path.startswith("tools/"):
                continue
            if not os.path.isfile(os.path.join(PROJ, path)):
                print(f"  {label}: {name} {field} names a missing file: {path}")
                ok = False
        if e.get("status") == "LISTED":
            if e.get("listing_http_status") != 200 or not e.get("listing_url") or not e.get("verified_at"):
                print(f"  {label}: {name} claims LISTED without a fetched URL "
                      f"(listing_url/listing_http_status/verified_at required)")
                ok = False
    return ok


def main():
    if not os.path.isfile(RECORD):
        check("submissions.json exists", False, RECORD)
        return finish()
    with open(RECORD, encoding="utf-8") as f:
        data = json.load(f)
    subs = data.get("submissions") or []
    check("submissions.json parses", True, f"{len(subs)} entries")

    names = {e.get("directory") for e in subs}
    check("mcpservers.org recorded (cycle 31)", "mcpservers.org" in names)
    check("mcp.directory recorded (cycle 60)", "mcp.directory" in names)

    check("every entry is complete and its tools exist", validate(data, "record"))

    # every claimed status is honest about what is NOT proven
    overclaims = [e["directory"] for e in subs
                  if e.get("status") == "FILED" and "listing" in json.dumps(e.get("response", "")).lower()]
    check("no FILED entry is described as a listing", not overclaims, ",".join(overclaims))

    # check 7 — the control has to be able to fail
    doctored = json.loads(json.dumps(data))
    for e in doctored["submissions"]:
        if e["directory"] == "mcp.directory":
            e["status"] = "LISTED"
            e.pop("listing_url", None)
            e.pop("listing_http_status", None)
            e.pop("verified_at", None)
    control_caught = not validate(doctored, "control")
    check("control: LISTED off a form 200, with no URL, is rejected", control_caught)

    return finish()


def finish():
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    print(f"\n{passed}/{total} checks passed")
    if passed != total:
        print("DIRECTORY SUBMISSIONS: FAILED")
        return 1
    print("DIRECTORY SUBMISSIONS: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
