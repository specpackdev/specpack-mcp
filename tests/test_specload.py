#!/usr/bin/env python3
"""Loader tests: JSON, YAML, and every failure mode a first-time user can hit.

Run: python3 tests/test_specload.py   (exit 0 = all pass)
Cycles: `specpack compile` must either work or explain itself — never traceback.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
sys.path.insert(0, PROJ)

from specpack.specload import SpecLoadError, load_spec  # noqa: E402

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS {name}")
    else:
        failed += 1
        print(f"FAIL {name} {detail}")


YAML_SPEC = """openapi: 3.0.3
info:
  title: Tiny Pets
  version: 1.0.0
servers:
  - url: https://api.example.com
paths:
  /pets:
    get:
      operationId: listPets
      summary: List all pets
      responses:
        '200':
          description: ok
"""

JSON_SPEC = json.dumps({
    "openapi": "3.0.3",
    "info": {"title": "J", "version": "1"},
    "paths": {"/x": {"get": {"operationId": "getX", "responses": {"200": {"description": "ok"}}}}},
})


def main():
    work = tempfile.mkdtemp(prefix="specload-")

    def write(name, text):
        p = os.path.join(work, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    # happy paths
    if not HAVE_YAML:
        # No PyYAML: a YAML file must produce a one-line install hint, never a
        # traceback, and JSON must still work. This is the base-install path.
        print("(PyYAML absent — verifying graceful degradation)")
        try:
            load_spec(write("openapi.yaml", YAML_SPEC))
        except SpecLoadError as exc:
            check("yaml hint without pyyaml", "pip install pyyaml" in str(exc), str(exc))
        else:
            check("yaml hint without pyyaml", False, "no error raised")
        check("json still works without pyyaml",
              load_spec(write("openapi.json", JSON_SPEC)).get("openapi") == "3.0.3")
        print(f"\n{passed} passed, {failed} failed")
        return 1 if failed else 0

    doc = load_spec(write("openapi.yaml", YAML_SPEC))
    check("yaml loads", doc.get("openapi") == "3.0.3" and "/pets" in doc["paths"])
    check("yaml extension-free sniffing", load_spec(write("spec.txt", YAML_SPEC)).get("info", {}).get("title") == "Tiny Pets")

    doc = load_spec(write("openapi.json", JSON_SPEC))
    check("json loads", doc.get("openapi") == "3.0.3")
    check("json without extension", load_spec(write("spec_noext", JSON_SPEC)).get("info", {}).get("title") == "J")

    # swagger 2.0 accepted
    sw = json.dumps({"swagger": "2.0", "info": {"title": "s", "version": "1"}, "paths": {}})
    check("swagger 2.0 accepted", load_spec(write("sw.json", sw)).get("swagger") == "2.0")

    # failure modes must raise SpecLoadError (never a raw json/yaml exception)
    def expect_error(name, path, needle):
        try:
            load_spec(path)
        except SpecLoadError as exc:
            check(name, needle.lower() in str(exc).lower(), f"msg={exc}")
        except Exception as exc:  # noqa: BLE001 - this is the thing under test
            check(name, False, f"wrong exception type: {type(exc).__name__}: {exc}")
        else:
            check(name, False, "no exception raised")

    expect_error("missing file", os.path.join(work, "nope.json"), "not found")
    expect_error("directory", work, "directory")
    expect_error("malformed json", write("broken.json", '{"openapi": "3.0.3", "paths": {},'), "not valid json")
    expect_error("empty file", write("empty.json", "   \n"), "empty")
    expect_error("valid json, wrong shape", write("arr.json", "[1,2,3]"), "expected a mapping")
    expect_error("not an openapi doc", write("other.json", '{"hello": "world"}'), "does not look like")
    expect_error("bad yaml", write("bad.yaml", "openapi: 3.0.3\npaths: [unclosed\n"), "not valid yaml")
    expect_error("empty yaml", write("empty.yaml", "# just a comment\n"), "no yaml document")

    # CLI must print a one-line message and exit 1, not a traceback
    for label, spec, needle in (
        ("cli yaml ok", write("cli.yaml", YAML_SPEC), ""),
        ("cli malformed", write("cli_bad.json", '{"openapi": '), "specpack:"),
    ):
        out_dir = os.path.join(work, "out_" + label.replace(" ", "_"))
        p = subprocess.run([sys.executable, "-m", "specpack.cli", "compile", spec, "-o", out_dir],
                           capture_output=True, text=True, cwd=PROJ)
        if needle:
            check(label, p.returncode == 1 and needle in p.stderr and "Traceback" not in p.stderr,
                  f"rc={p.returncode} err={p.stderr[-300:]}")
        else:
            check(label, p.returncode == 0 and "compiled 1 operations" in p.stdout,
                  f"rc={p.returncode} out={p.stdout} err={p.stderr[-300:]}")

    # compiled YAML must produce the same index as the equivalent JSON
    ydir = os.path.join(work, "y")
    jdir = os.path.join(work, "j")
    subprocess.run([sys.executable, "-m", "specpack.cli", "compile",
                    write("eq.yaml", YAML_SPEC), "-o", ydir], check=True,
                   capture_output=True, cwd=PROJ)
    eq_json = json.loads(json.dumps({"openapi": "3.0.3",
                                     "info": {"title": "Tiny Pets", "version": "1.0.0"},
                                     "servers": [{"url": "https://api.example.com"}],
                                     "paths": {"/pets": {"get": {
                                         "operationId": "listPets", "summary": "List all pets",
                                         "responses": {"200": {"description": "ok"}}}}}}))
    subprocess.run([sys.executable, "-m", "specpack.cli", "compile",
                    write("eq.json", json.dumps(eq_json)), "-o", jdir], check=True,
                   capture_output=True, cwd=PROJ)
    with open(os.path.join(ydir, "operations.jsonl")) as f:
        ylines = f.read()
    with open(os.path.join(jdir, "operations.jsonl")) as f:
        jlines = f.read()
    check("yaml index == json index", ylines == jlines and len(ylines) > 0)

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
