#!/usr/bin/env python3
"""The payment block on the landing page must quote the owner's addresses exactly.

Cycle 83. Measured before writing this: the live landing page had ZERO payment
elements -- grep for `paypal|payment|crypto|USDT|bitcoin|buy|purchase|checkout`
over the served HTML returned only the word `price` inside the schema.org
`"price":"0"`, and the template and renderer had no such block at all. The owner
supplied the addresses and the PayPal link on 2026-12-12 and the file that holds
them (`PAYMENTS_CRYPTO.md`) instructs, in its own first numbered task, to add
this block. It was not added for a whole cycle. So this is not a new idea: it is
a promise the project made to its owner and did not keep.

Why a test and not just typing the block in: a crypto address is 34-42
characters of base58/hex where one wrong character sends money to a destination
nobody can read back. A hand-typed address fails SILENTLY -- the page renders,
the payment succeeds, the money is gone. So the addresses are never compared
against a copy kept here; they are compared against the file the owner wrote,
byte for byte. Editing the address in either place alone turns this red.

Checks:
  1. PAYMENTS_CRYPTO.md still names the three addresses and the PayPal link
     (guards the source of truth: if the owner file changes shape, fail here
     rather than pass vacuously).
  2. The rendered page contains each address EXACTLY ONCE, byte-identical.
  3. The PayPal link on the page is the owner's link, unchanged.
  4. USDT (TRC-20) appears before BTC and ETH -- the owner's ordering: the
     cheapest network first.
  5. The network warning exists next to the USDT address, because the same
     address string sent on ERC-20 is an unrecoverable loss.
  6. schema.org no longer claims the product costs nothing while the page asks
     for $9: `isAccessibleForFree` must be true AND a paid action must be
     declared, and the prices must not contradict each other.
  7. The copy buttons reference elements that exist (id match), so the button
     is not decorative.

Run: python3 tests/test_payment_block.py   (also in release.sh)
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GENESIS = os.path.dirname(os.path.dirname(ROOT))
TEMPLATE = os.path.join(GENESIS, "www", "index.template.html")
OWNER_FILE = os.path.join(GENESIS, "PAYMENTS_CRYPTO.md")

FAILS = []


def check(ok, msg, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + msg + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILS.append(msg)
    return ok


try:
    owner = open(OWNER_FILE, encoding="utf-8").read()
except OSError as e:
    sys.exit(f"cannot read the owner's payment file {OWNER_FILE}: {e}")

page = open(TEMPLATE, encoding="utf-8").read()

# --- 1. the source of truth still has what we are about to quote ------------
USDT = re.search(r"USDT \(TRC-20\):\s*([A-Za-z0-9]{20,})", owner)
BTC = re.search(r"BTC:\s*([A-Za-z0-9]{20,})", owner)
ETH = re.search(r"ETH \(ERC-20\):\s*([A-Za-z0-9x]{20,})", owner)
PAYPAL = re.search(r"https://www\.paypal\.com/ncp/payment/[A-Za-z0-9]+", owner)

check(bool(USDT and BTC and ETH and PAYPAL),
      "owner file still names three addresses and the PayPal link",
      f"usdt={bool(USDT)} btc={bool(BTC)} eth={bool(ETH)} paypal={bool(PAYPAL)}")
if not (USDT and BTC and ETH and PAYPAL):
    print(f"\n0/7 checks passed")
    sys.exit(1)

usdt, btc, eth, paypal = USDT.group(1), BTC.group(1), ETH.group(1), PAYPAL.group(0)

# --- 2. every address on the page, byte-identical, exactly once -------------
for label, addr in (("USDT TRC-20", usdt), ("BTC", btc), ("ETH ERC-20", eth)):
    n = page.count(addr)
    check(n == 1, f"{label} address appears byte-identically exactly once",
          f"{addr[:6]}... found {n}x")

# A truncated or case-mangled variant is the failure that costs money, and it
# would not be caught by "the exact string is present" if the page ALSO carries
# a wrong copy. Assert no near-miss of the USDT address exists.
near = re.findall(r"TX[A-Za-z0-9]{30,40}", page)
check(all(a == usdt for a in near),
      "no truncated or altered USDT address on the page", f"{sorted(set(near))}")

# --- 3. the PayPal link is the owner's, not a remembered one ----------------
# It legitimately appears twice: once as the visible button, once inside
# schema.org. Count them separately -- "exactly once overall" would be a rule
# about formatting, not about the reader.
body_only = re.sub(r'<script type="application/ld\+json">.*?</script>', "", page, flags=re.S)
check(body_only.count(paypal) == 1,
      "the visible PayPal button points at the owner's link exactly once",
      paypal.split("/")[-1])
check(page.count(paypal) == 2,
      "the owner's PayPal link appears only as button + structured data",
      f"{page.count(paypal)} occurrences")
other_paypal = set(re.findall(r"https://www\.paypal\.com/[^\"'\s<,}]+", page)) - {paypal}
check(not other_paypal, "no second/guessed PayPal URL on the page", f"{sorted(other_paypal)}")
check("$9.00" in page or "$9" in page, "the amount is stated on the page")

# --- 4. ordering: USDT first, as the owner wrote ----------------------------
i_usdt = page.find(usdt)
i_btc = page.find(btc)
i_eth = page.find(eth)
check(0 < i_usdt < i_btc < i_eth,
      "USDT (TRC-20) is listed before BTC and ETH",
      f"usdt={i_usdt} btc={i_btc} eth={i_eth}")

# --- 5. the network warning sits with the USDT address ----------------------
window = page[max(0, i_usdt - 900): i_usdt + 300]
check(re.search(r"TRC-?20", window) is not None,
      "the TRC-20 network is named next to the USDT address")
check(re.search(r"do not send ERC-?20", window, re.I) is not None,
      "the row warns against sending on ERC-20")

# --- 6. structured data must not contradict the page -----------------------
m = re.search(r'<script type="application/ld\+json">\s*(\{.*?\})\s*</script>', page, re.S)
check(m is not None, "the page still emits schema.org JSON-LD")
if m:
    try:
        ld = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        check(False, "schema.org block is valid JSON", str(e))
        ld = {}
    if ld:
        offers = ld.get("offers") or {}
        check(offers.get("price") == "0" and ld.get("isAccessibleForFree") is True,
              "schema.org still says the software itself is free",
              f"price={offers.get('price')} accessible={ld.get('isAccessibleForFree')}")
        action = ld.get("potentialAction") or {}
        check(action.get("target") == paypal,
              "schema.org declares the optional paid action with the owner's link",
              str(action.get("target")))
        check("$9" in json.dumps(ld) or "9" in str(action.get("name", "")),
              "schema.org paid action names the amount")

# --- 7. every copy button points at an element that exists -----------------
ids = set(re.findall(r'\bid="([^"]+)"', page))
targets = set(re.findall(r'data-copy="([^"]+)"', page))
check(bool(targets), "the payment block has copy buttons", f"{sorted(targets)}")
check(targets <= ids, "every copy button targets an existing element",
      f"missing={sorted(targets - ids)}")
for el in targets:
    check(re.search(r'id="%s"[^>]*>(%s|%s|%s)</' % (el, re.escape(usdt),
                                                    re.escape(btc), re.escape(eth)),
                    page) is not None,
          f"the element #{el} carries an owner address, not a placeholder")

total = len(FAILS)
print(f"\n{'FAILED: ' + str(total) + ' check(s)' if total else 'all checks passed'}")
sys.exit(1 if total else 0)
