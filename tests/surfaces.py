"""Resolve the files that change name between the maintainer tree and a clone.

The maintainer tree has two different READMEs:

    README.md         the hosted download page's source
    GITHUB_README.md  the repository README's source

`tools/stage_public_repo.sh` copies the second one *over* the first, so a clone
has exactly one README and it is called `README.md`. A shipped check that
hardcodes `GITHUB_README.md` therefore crashes or fails for every reader while
passing in the maintainer tree — inside out from what a check is for.

This module gives shipped checks one honest way to ask "which file is the
repository README here?", and to say out loud which one it used.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def repo_readme(root=ROOT):
    """Return (path, name) of the repository README, or (None, None).

    In a clone, `GITHUB_README.md` does not exist and `README.md` is the
    repository text. In the maintainer tree both exist, and the repository one
    is `GITHUB_README.md` — because the staging script copies it last.
    """
    gh = os.path.join(root, "GITHUB_README.md")
    if os.path.exists(gh):
        return gh, "GITHUB_README.md"
    rd = os.path.join(root, "README.md")
    if os.path.exists(rd):
        return rd, "README.md"
    return None, None


def read_repo_readme(root=ROOT):
    """Return (text, name). Text is "" and name None when no README exists."""
    path, name = repo_readme(root)
    if not path:
        return "", None
    with open(path, encoding="utf-8") as fh:
        return fh.read(), name


def site_readme(root=ROOT):
    """The hosted page's README source. Same file as the repo README in a clone."""
    return os.path.join(root, "README.md")
