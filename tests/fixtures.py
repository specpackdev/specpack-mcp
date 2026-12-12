#!/usr/bin/env python3
"""Build the real-spec indexes the tests rank against, outside the source tree.

Cycle 24: the ranker and hint tests pointed at `build/github` and
`build/stripe`. That directory is setuptools' staging area — `python -m build`
recreates it on every release — so the release gate destroyed its own accuracy
fixtures each time it ran. Worse, `test_rank.py` printed `SKIP` and carried on
when the index was missing, so the gate stayed green while its only real ranking
check had silently stopped running. The crash that finally surfaced the problem
came from the guards, not from the SKIP path.

Fixtures now live in a cache directory keyed by the spec's version, so:
  * a build can never delete them (they are not in the source tree);
  * they are reused between runs, so the gate does not pay the compile twice;
  * a missing spec is a hard error, not a skip — `specs/` is part of the repo,
    and a test that quietly does not run protects nothing.
"""
import hashlib
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPECS = os.path.join(ROOT, "specs")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _spec_path(name):
    return os.path.join(SPECS, name + ".json")


def _cache_key(path):
    """Same spec contents -> same fixture dir, so reruns reuse the compile."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def spec_available(name):
    return os.path.exists(_spec_path(name))


def index_for(name):
    """Return an index directory compiled from specs/<name>.json.

    Raises FileNotFoundError when the spec is missing: callers must not turn
    that into a skip.
    """
    src = _spec_path(name)
    if not os.path.exists(src):
        raise FileNotFoundError(
            f"test fixture spec missing: {src}. The ranker cannot verify "
            f"anything without it; restore the spec instead of skipping.")

    out = os.path.join(tempfile.gettempdir(), "specpack-fixtures",
                       f"{name}-{_cache_key(src)}")
    ops = os.path.join(out, "operations.jsonl")
    if os.path.exists(ops) and os.path.getsize(ops) > 0:
        return out

    from specpack.compile import compile_spec

    os.makedirs(out, exist_ok=True)
    compile_spec(src, out)
    if not os.path.exists(ops):
        raise RuntimeError(f"compile produced no operations.jsonl for {src}")
    return out


def op_count(idx_dir):
    with open(os.path.join(idx_dir, "operations.jsonl")) as fh:
        return sum(1 for line in fh if line.strip())


if __name__ == "__main__":
    for name in ("github", "stripe"):
        d = index_for(name)
        print(f"{name}: {op_count(d)} operations -> {d}")
