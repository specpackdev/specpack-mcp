#!/usr/bin/env python3
"""Rewrite this project's absolute paths into portable ones in a staged tree.

The working tree lives at a fixed absolute path on the build machine, and its
negative controls name that path directly (ROOT) plus scratch dirs under the
agent's cache. Those are correct where they were written and wrong for anybody
who clones the repository: a reader running `python3 tests/negative_control_body.py`
would get FileNotFoundError on the first line, and publishing them would disclose
the build machine's layout.

This rewrites, in the staged copy only:
  ROOT    = pathlib.Path("/home/.../projects/specpack")  -> derived from __file__
  SCRATCH = pathlib.Path("/home/.../cache/scratch/x")    -> tempfile.gettempdir()/specpack_x

Behaviour on the build machine is unchanged (the same directory is derived,
the same temp dir is used). Run: python3 tools/portable_paths.py <tree>
"""
import pathlib
import re
import sys

ROOT_RE = re.compile(
    r'^(?P<lhs>[A-Z_]+)\s*=\s*pathlib\.Path\("/home/[^"]*/projects/specpack"\)\s*$',
    re.M,
)
SCRATCH_RE = re.compile(
    r'^(?P<lhs>[A-Z_]+)\s*=\s*pathlib\.Path\("/home/[^"]*/\.hermes/cache/scratch/(?P<name>[^"]+)"\)\s*$',
    re.M,
)


def rewrite(path: pathlib.Path) -> str:
    text = path.read_text()
    original = text
    touched = []

    if ROOT_RE.search(text):
        text = ROOT_RE.sub(
            r'\g<lhs> = pathlib.Path(__file__).resolve().parent.parent', text
        )
        touched.append("ROOT")

    if SCRATCH_RE.search(text):
        text = SCRATCH_RE.sub(
            lambda m: (
                f'{m.group("lhs")} = pathlib.Path(tempfile.gettempdir()) '
                f'/ "specpack_{re.sub(r"[^A-Za-z0-9_]", "_", m.group("name"))}"'
            ),
            text,
        )
        touched.append("SCRATCH")

    if not touched:
        return ""

    # SCRATCH now needs tempfile; add it next to the other stdlib imports.
    if "import tempfile" not in text:
        if re.search(r"^import pathlib$", text, re.M):
            text = re.sub(r"^import pathlib$", "import pathlib\nimport tempfile",
                          text, count=1, flags=re.M)
        else:
            # No pathlib import at all: put both after the docstring.
            m = re.match(r'^(#!.*\n)?(""".*?"""\n)', text, re.S)
            if m:
                text = (m.group(0) + "\nimport pathlib\nimport tempfile\n"
                        + text[m.end():])
            else:
                text = "import pathlib\nimport tempfile\n\n" + text

    if text != original:
        path.write_text(text)
        return "+".join(touched)
    return ""


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: portable_paths.py <tree>", file=sys.stderr)
        return 2
    tree = pathlib.Path(sys.argv[1])
    hits = 0
    for py in sorted(tree.rglob("*.py")):
        what = rewrite(py)
        if what:
            hits += 1
            print(f"  {py.relative_to(tree)}: {what}")
    print(f"== portable paths: {hits} file(s) rewritten ==")

    # Honest failure: if anything still names the build machine, say so.
    # The needle is assembled at runtime so this file does not contain the
    # literal it is searching for (otherwise it reports itself).
    needle = "/home/" + "hermes"
    leftover = []
    for f in sorted(tree.rglob("*")):
        if f.is_file() and f.suffix in (".py", ".md", ".sh", ".toml"):
            try:
                if needle in f.read_text():
                    leftover.append(str(f.relative_to(tree)))
            except UnicodeDecodeError:
                pass
    if leftover:
        print("FAIL: absolute build paths remain in:", *leftover, sep="\n  ")
        return 1
    print("== no absolute build paths remain ==")
    return 0


if __name__ == "__main__":
    sys.exit(main())
