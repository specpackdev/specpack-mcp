#!/usr/bin/env python3
"""The page-artifact test must run AFTER the artifacts are published.

Why this exists (cycle 28): the first version bump since cycle 23 failed the
gate on a completely correct build. The page-artifact test renders the page and
compares it with `dist/`, but `render_site.py` reads artifact names from
`www/downloads/` — which the gate only refreshed at its very end. So the test
compared the new `dist/` against the *previous* release's files and reported
"page names artifacts dist/ does not contain". The drift was real; the ordering
that exposed it was wrong, and it would have failed every future release.

These checks are structural (no build, no network): they read release.sh and
publish_site.sh and assert the order and the flag exist. Cheap enough to stay in
the gate forever.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ok = fail = 0


def check(name, cond, detail=""):
    global ok, fail
    if cond:
        ok += 1
        print(f"PASS {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fail += 1
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


gate = open(os.path.join(ROOT, "release.sh"), encoding="utf-8").read()
pub = open(os.path.join(ROOT, "publish_site.sh"), encoding="utf-8").read()

# Strip comment lines so a comment mentioning a step cannot satisfy a positional
# check (this repo has been bitten by assertions matching prose).
gate_code = "\n".join(l for l in gate.splitlines() if not l.lstrip().startswith("#"))
pub_code = "\n".join(l for l in pub.splitlines() if not l.lstrip().startswith("#"))


def pos(code, needle):
    i = code.find(needle)
    return i


publish_no_deploy = pos(gate_code, "publish_site.sh\" --no-deploy")
publish_final = gate_code.rfind("publish_site.sh")
page_test = pos(gate_code, "tests/test_page_artifact.py")
deploy_marker = pos(gate_code, "release gate passed")

check("gate invokes publish_site.sh with --no-deploy", publish_no_deploy != -1)
check("the page-artifact test exists in the gate", page_test != -1)
check("publishing happens BEFORE the page-artifact test",
      publish_no_deploy != -1 and page_test != -1 and publish_no_deploy < page_test,
      f"publish@{publish_no_deploy} test@{page_test}")
check("the deploy step is still the last thing the gate does",
      publish_final != -1 and page_test != -1 and publish_final > page_test,
      f"final publish@{publish_final}")

check("publish_site.sh understands --no-deploy",
      '"${1:-}" = "--no-deploy"' in pub_code or "-z \"${1:-}\"" in pub_code)
check("--no-deploy exits before the firebase deploy call",
      pos(pub_code, "--no-deploy") != -1
      and pos(pub_code, "firebase deploy") != -1
      and pos(pub_code, "--no-deploy") < pos(pub_code, "firebase deploy"))

# The renderer must keep deriving names from what is published, never from a
# constant — the whole reason the ordering matters.
render_path = os.path.join(os.path.dirname(os.path.dirname(ROOT)), "render_site.py")
render = open(render_path, encoding="utf-8").read()

# Cycle 64: this check used to scan the renderer's RAW text, and went red on
# render_site.py's own docstring ("...e.g. specpack_mcp-0.1.21-py3-none-any.whl").
# The renderer derives every name with newest(...); the literal was an example in
# prose. That is exactly the cycle-57 class — a control that fails on a comment
# measures the comment, not the code — and it went unseen because the whole gate
# had never been run end to end. The scan below therefore reads string literals
# that are part of the PROGRAM (ast), not text that happens to sit in the file:
# a docstring is skipped, a real `WHL = "..."` assignment is not.
import ast

render_code_strings = []
try:
    tree = ast.parse(render)
except SyntaxError as e:                     # a renderer that will not parse
    tree = None
    check("renderer parses (so the version scan means something)", False, str(e))
if tree is not None:
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) \
                    and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docstrings:
            render_code_strings.append(node.value)

# Strip comment lines too: a comment naming a wheel is prose as well.
render_scan = "\n".join(l for l in render.splitlines() if not l.lstrip().startswith("#"))
# Cycle 42: the stable alias IS a constant, by design — it is the one filename
# the docs promise and it must not move. It is exempt from the "no literal
# version" rule only because 0.0.0 is a placeholder, never a released version;
# a literal real version (0.1.7, ...) stays forbidden.
hard_versions = []
for s in render_code_strings:
    hard_versions += re.findall(r'specpack_mcp-(\d+\.\d+\.\d+)-py3-none-any\.whl', s)
real_versions = [v for v in hard_versions if v != "0.0.0"]
check("renderer derives artifact names from www/downloads/, not a constant",
      "DOWNLOADS" in render_scan and "newest(" in render_scan and not real_versions,
      f"hardcoded versions: {real_versions}" if real_versions else "")
check("renderer's only hardcoded wheel name is the stable alias",
      hard_versions == ["0.0.0"] or not hard_versions, f"{hard_versions}")

print(f"\n{ok}/{ok + fail} checks passed")
if fail:
    print("GATE ORDERING NOT VERIFIED")
    sys.exit(1)
print("GATE ORDERING VERIFIED: publish -> page test -> deploy")
