#!/usr/bin/env python3
"""Spec loading: JSON or YAML, with errors a human can act on.

Every real-world OpenAPI spec on disk is as likely to be YAML as JSON, so
`specpack compile` must accept both. YAML support is optional at runtime
(keeping the base package dependency-free): PyYAML is used when importable,
otherwise the user gets a one-line install hint instead of a traceback.

Nothing here may raise a raw JSONDecodeError/YAMLError to the CLI: the whole
point is that the first command a new user types either works or explains
itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request


class SpecLoadError(Exception):
    """Raised with a message that is safe and useful to print to a user."""


# {url: sha256[:16]} of the exact bytes a fetch returned. Read by the manifest
# so `source_sha256` names the bytes that were compiled, not a re-parse.
_FETCHED_SHA = {}

# {url: final_url} for every fetch that was redirected. A relative `$ref` inside
# a fetched document means "next to the document", so it has to be resolved
# against the address that actually answered, not the address the user typed.
# Measured (cycle 52) on two local hosts: a typed URL that 301s to the real host
# resolved `paths/things.json` against the TYPED host, which 404s, and the whole
# compile died with "cannot fetch .../paths/things.json: HTTP 404" — about a
# file that exists, at the host that answered.
_FINAL_URL = {}


def is_url(path):
    """True for the spellings a user means by "the spec is at this address"."""
    return isinstance(path, str) and path.lower().startswith(("http://", "https://"))


def _fetch_timeout():
    raw = os.environ.get("SPECPACK_FETCH_TIMEOUT") or ""
    try:
        val = float(raw)
    except ValueError:
        return 20.0
    return val if val > 0 else 20.0


def fetch_document_text(url):
    """GET a spec over http(s), with errors a user can act on.

    Measured before this existed: `specpack compile https://.../openapi.json`
    printed `spec file not found: https://...` — a false statement about a URL
    that was perfectly alive (petstore3, HTTP 200). Publishing an OpenAPI spec
    at a URL is the normal case, so the URL has to be a first-class input
    rather than something the reader has to explain away with curl.

    Only called for an address the user typed, or for a ref relative to one:
    fetching arbitrary refs out of a local file would be a network side effect
    nobody asked for.
    """
    req = urllib.request.Request(
        url,
        headers={
            # Some hosts serve 403 to the default Python agent.
            "User-Agent": "specpack (OpenAPI -> MCP compiler)",
            "Accept": "application/json, application/yaml, text/yaml, */*",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_fetch_timeout()) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            status = resp.status
            # The address that actually answered. `urlopen` follows redirects,
            # so `geturl()` is the document's real home; every `$ref` inside it
            # is relative to THAT, not to what the user typed.
            final_url = resp.geturl() or url
    except urllib.error.HTTPError as exc:
        hint = ""
        if exc.code in (401, 403):
            hint = ("\n  the server refused this client (not a missing file). Many spec"
                    " hosts need an Authorization header or are behind a bot wall;"
                    "\n  download the document once and compile the local copy instead.")
        elif exc.code == 404:
            hint = "\n  the address answered, but this path does not exist there."
        raise SpecLoadError(
            f"cannot fetch {url}: HTTP {exc.code} {exc.reason}{hint}"
        ) from None
    except urllib.error.URLError as exc:
        raise SpecLoadError(
            f"cannot fetch {url}: {exc.reason}\n"
            "  if the host is unreachable from this machine, download the document"
            " and compile the local file instead."
        ) from None
    except (TimeoutError, OSError) as exc:
        raise SpecLoadError(f"cannot fetch {url}: {exc}") from None

    try:
        text = raw.decode(charset, errors="strict")
    except (LookupError, UnicodeDecodeError):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SpecLoadError(
                f"{url} did not return UTF-8 text (HTTP {status}, {len(raw)} bytes);"
                " if it is gzip/zip, decompress it first"
            ) from None
    # Kept so the manifest can name the bytes this build actually compiled.
    # A URL has no local file to hash afterwards, and hashing a re-parse would
    # be a different measurement than the one the index was built from.
    _FETCHED_SHA[url] = hashlib.sha256(raw).hexdigest()[:16]
    _FETCHED_SHA[final_url] = _FETCHED_SHA[url]
    if final_url != url:
        _FINAL_URL[url] = final_url
    return text


def final_url(url):
    """The address that actually answered `url`, following redirects.

    Same as `url` when nothing redirected. Ref resolution and the manifest use
    this, because "next to the document" means next to the document's real
    home — a redirect is the server's own doing, not the user's spelling.
    """
    return _FINAL_URL.get(url, url)


def fetch_target(url):
    """The URL a redirect led to, or None when `url` was served directly.

    Used to tell the user, in one line, that the document they compiled is not
    the one at the address they typed.
    """
    return _FINAL_URL.get(url)


def _looks_like_yaml(path, text):
    if path.lower().endswith((".yaml", ".yml")):
        return True
    head = text.lstrip()[:200]
    if head.startswith("{"):
        return False
    # A YAML document either starts with a comment, a directive, or `key:`.
    for line in text.splitlines()[:40]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("---") or stripped.startswith("%"):
            return True
        return ":" in stripped and not stripped.startswith("//")
    return False


def read_document(path):
    """Parse one JSON or YAML file into a mapping. No OpenAPI shape check.

    Separate from `load_spec` because external `$ref` targets are frequently
    *fragments*, not documents: `components/schemas.json` is a bare mapping of
    schemas and would fail a "looks like OpenAPI" test. Same error discipline
    though — every failure mode is one actionable sentence.

    An http(s) `path` is fetched instead of opened. That is the only place the
    network is touched, and it is reached only for an address the user typed or
    for a ref resolved against such an address (see `Spec.resolve`).
    """
    remote = is_url(path)
    if remote:
        text = fetch_document_text(path)
    else:
        if not os.path.exists(path):
            raise SpecLoadError(f"spec file not found: {path}")
        if os.path.isdir(path):
            raise SpecLoadError(f"{path} is a directory, not a spec file")

        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
        except UnicodeDecodeError:
            raise SpecLoadError(
                f"{path} is not valid UTF-8 text; if it is gzip/zip, decompress it first"
            )
        except OSError as exc:
            raise SpecLoadError(f"cannot read {path}: {exc.strerror or exc}")

    if not text.strip():
        raise SpecLoadError(f"{path} is empty")

    # JSON first: it is a subset of YAML, and it is the common case.
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as json_exc:
        if not _looks_like_yaml(path, text):
            raise SpecLoadError(
                f"{path} is not valid JSON: {json_exc.msg} "
                f"(line {json_exc.lineno}, column {json_exc.colno})"
            ) from None
        doc = _load_yaml(path, text)

    if not isinstance(doc, dict):
        raise SpecLoadError(
            f"{path} parsed as {type(doc).__name__}, expected a mapping at the top level"
        )
    return doc


def load_spec(path):
    """Load an OpenAPI/Swagger document from a JSON or YAML file.

    Returns the parsed mapping. Raises SpecLoadError with an actionable
    message on every failure mode.

    A root file that is nothing but `{"$ref": "./real/openapi.yaml"}` is
    followed, because that is how some repos point at the generated bundle.
    `last_loaded_path()` reports the file that actually held the document, so
    external refs inside it resolve against the right directory.
    """
    doc, root = _load_spec_with_path(path)
    return doc


_LAST_PATH = {"path": None}


def last_loaded_path(fallback):
    """Path of the file the last `load_spec` actually returned a document from."""
    return _LAST_PATH["path"] or fallback


def fetched_sha256(url):
    """sha256[:16] of the bytes a previous fetch of `url` returned, or None."""
    return _FETCHED_SHA.get(url)


def _load_spec_with_path(path):
    doc = read_document(path)
    root = final_url(path) if is_url(path) else os.path.abspath(path)
    for _ in range(8):
        if not (isinstance(doc.get("$ref"), str) and len(doc) <= 2):
            break
        ref = doc["$ref"]
        if ref.startswith("#"):
            break
        # Each hop is resolved against the address that served the CURRENT
        # document (`root`), not the address the user first typed. Measured
        # (cycle 52) on a chain A -> B/hop.json -> B/spec.json: joining against
        # the typed address asked host A for `spec.json`, which it does not
        # have, and the compile died with "HTTP 404" about a document that
        # exists one hop away.
        remote = is_url(root)
        if "://" in ref:
            # An absolute address. Before this, a root document that was
            # nothing but `{"$ref": "https://..."}` (a published-index
            # spelling) was left unresolved and reported as "does not look
            # like an OpenAPI document". Follow it only when the user is
            # already fetching over the network.
            if not (is_url(ref) and remote):
                break
            target = ref
        elif remote:
            target = urllib.parse.urljoin(root, ref.split("#", 1)[0])
        else:
            target = os.path.normpath(
                os.path.join(os.path.dirname(root), ref.split("#", 1)[0])
            )
        doc = read_document(target)
        root = final_url(target) if is_url(target) else target
        # The manifest's `source_sha256` must name the bytes that were
        # COMPILED. After following a root `$ref` those are the last document's
        # bytes, not the intermediate hop's — measured on a chain, where the
        # hash was that of a two-line `{"$ref": ...}` stub.
        if is_url(path) and is_url(root):
            _FETCHED_SHA.setdefault(path, None)
            if _FETCHED_SHA.get(root):
                _FETCHED_SHA[path] = _FETCHED_SHA[root]
    if not (("openapi" in doc) or ("swagger" in doc) or ("paths" in doc)):
        raise SpecLoadError(
            f"{path} does not look like an OpenAPI/Swagger document "
            "(no 'openapi', 'swagger' or 'paths' key at the top level)"
        )
    _LAST_PATH["path"] = root
    return doc, root


def _load_yaml(path, text):
    try:
        import yaml  # optional dependency
    except ImportError:
        raise SpecLoadError(
            f"{path} looks like YAML, but PyYAML is not installed.\n"
            "  fix: pip install pyyaml   (or: pip install 'specpack-mcp[yaml]')\n"
            "  or convert the spec to JSON first."
        ) from None

    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        detail = str(exc).replace("\n", " ")
        raise SpecLoadError(f"{path} is not valid YAML: {detail}") from None

    if doc is None:
        raise SpecLoadError(f"{path} contains no YAML document")
    return doc
