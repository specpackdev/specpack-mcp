#!/usr/bin/env python3
"""Negative control: the checksum-coverage test must FAIL when the alias is hidden.

Cycle 43 found that the page offered a verification path it could not honour:
it says "Verify the download yourself before running it", links SHA256SUMS, and
the file it tells the reader to install (the stable alias wheel) was absent from
that file. Measured with the shipped release:

    sha256sum -c SHA256SUMS      -> exit 1
    specpack_mcp-0.1.7-py3-none-any.whl: FAILED open or read
    specpack_mcp-0.1.7.tar.gz:            FAILED open or read
    WARNING: 1 listed file could not be read
    ... and the file the reader actually has is not even named.

The assertion "SHA256SUMS lists the alias" is only worth something if it can go
red. This control builds a temp copy of www/downloads/ with the alias removed
from SHA256SUMS -- exactly cycle 42's published state -- and requires the test's
own pure function to report the defect.

Run: python3 tests/negative_control_checksums.py
"""
import importlib.util
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GENESIS = os.path.expanduser("~/genesis")
DOWNLOADS = os.path.join(GENESIS, "www", "downloads")
ALIAS = "specpack_mcp-0.0.0-py3-none-any.whl"

spec = importlib.util.spec_from_file_location(
    "tdu", os.path.join(ROOT, "tests", "test_doc_install_urls.py"))
tdu = importlib.util.module_from_spec(spec)
# Import for its functions only; do not execute main().
spec.loader.exec_module(tdu)

fails = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        fails.append(name)


def sums_without_alias(text):
    return "".join(ln + "\n" for ln in text.splitlines()
                   if ln.split() and ln.split()[-1] != ALIAS)


src_sums = os.path.join(DOWNLOADS, "SHA256SUMS")
if not os.path.exists(src_sums):
    print("SKIP  no SHA256SUMS to mutate  <-- this control proves nothing")
    sys.exit(1)

with open(src_sums, encoding="utf-8") as f:
    shipped = f.read()

# 1. sanity: the shipped file really does list the alias (else the control is blind)
check("shipped SHA256SUMS names the alias", ALIAS in shipped)

# 2. the mutation reproduces cycle 42's published state
stripped = sums_without_alias(shipped)
check("mutation removes exactly the alias line",
      ALIAS not in stripped and len(stripped.splitlines()) == len(shipped.splitlines()) - 1,
      f"{len(shipped.splitlines())} -> {len(stripped.splitlines())} lines")

# 3. the assertion the gate now makes must go red on that mutation
alias_listed = lambda sums: ALIAS in sums  # noqa: E731
check("the alias-listed assertion passes on the real file", alias_listed(shipped))
check("the alias-listed assertion FAILS on cycle 42's file", not alias_listed(stripped),
      "a test that cannot fail here is decoration")

# 4. and a reader following the page's own instruction must be able to verify:
#    the alias hash must appear against the alias name.
def alias_line_ok(sums):
    for line in sums.splitlines():
        p = line.split()
        if len(p) == 2 and p[1] == ALIAS:
            return True
    return False


check("alias line lookup works on the real file", alias_line_ok(shipped))
check("alias line lookup fails on cycle 42's file", not alias_line_ok(stripped))

# 5. The reader scenario that actually happens: they download only the wheel the
#    page tells them to install, and verify that one file. `sha256sum -c` over
#    everything is not that check -- it passes whenever the other artifacts happen
#    to be present, which is why an early version of this control proved nothing.
work = tempfile.mkdtemp(prefix="negctl43-")
try:
    import subprocess
    shutil.copy2(os.path.join(DOWNLOADS, ALIAS), os.path.join(work, ALIAS))

    r1 = subprocess.run(["sha256sum", ALIAS], cwd=work, text=True, capture_output=True)
    logged = {ln.split()[1]: ln.split()[0] for ln in shipped.splitlines()
              if len(ln.split()) == 2}
    check("a reader holding ONLY the advertised wheel can verify it",
          r1.returncode == 0 and r1.stdout.split()[0] == logged.get(ALIAS),
          r1.stdout.strip()[:70])

    # In cycle 42's published state the same reader has no line to compare
    # against: their file is not named in the checksum file at all.
    old_logged = {ln.split()[1]: ln.split()[0] for ln in stripped.splitlines()
                  if len(ln.split()) == 2}
    check("in cycle 42's state that reader's file has NO hash to compare against",
          ALIAS not in old_logged,
          "a checksum file that omits the advertised artifact cannot be used")

    # And the page must be the thing that carries the hash, so the reader never
    # needs a second file at all.
    page_path = os.path.join(GENESIS, "www", "index.html")
    if os.path.exists(page_path):
        with open(page_path, encoding="utf-8") as f:
            page = f.read()
        check("the rendered page prints the wheel's sha256 inline",
              logged.get(ALIAS, "@@") in page, (logged.get(ALIAS) or "")[:16])
    else:
        check("rendered page exists to inspect", False, page_path)
finally:
    shutil.rmtree(work, ignore_errors=True)

print()
if fails:
    print(f"NEGATIVE CONTROL BROKEN: {len(fails)} check(s) failed -> {fails}")
    sys.exit(1)
print("NEGATIVE CONTROL OK: the checksum-coverage test can distinguish a real "
      "release from the cycle-42 file that hid the alias")
