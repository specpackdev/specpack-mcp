#!/usr/bin/env python3
"""SpecPack MCP server: O(1) tool surface over a compiled operation index.

The problem (measured, see EVIDENCE.md): one-tool-per-operation servers emit a
`tools/list` payload that grows with API size — GitHub's is ~605k tokens, so the
agent cannot hold its own toolbox.

This server exposes a FIXED 3-tool interface regardless of spec size:
    specpack_search   find operations by intent/keyword (returns compact rows)
    specpack_describe full detail for one operation
    specpack_call     perform the HTTP call, with auth + allowlist guards

`tools/list` is therefore ~constant. Discovery cost is paid per query, in small
pages, and the agent never loads the whole API.

Transport: MCP stdio, JSON-RPC 2.0, newline-delimited (the stdio framing every
MCP client supports).
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import mimetypes
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Must match pyproject.toml. It was left at 0.1.0 while the project shipped
# 0.1.2, so `initialize` told every client a version that was not the artifact
# it was running — a small lie, but the kind a user checks first. A gate test
# now compares the two.
try:  # imported as part of the package (normal path)
    from . import __version__ as VERSION
    from ._locks import LockTimeout, lock_dir
except ImportError:  # imported as a top-level module by a test/tool
    from __init__ import __version__ as VERSION
    from _locks import LockTimeout, lock_dir
PROTOCOL = "2024-11-05"

# Live-call transport policy. A hung API must not become a hung agent: the
# read timeout is bounded, a timeout is reported in seconds rather than as a
# bare `TimeoutError('timed out')`, and transient failures are retried a small
# number of times — but only where repeating the request cannot duplicate an
# effect. Values are overridable so a test can measure the policy in seconds.
def _envnum(name, default, cast=int):
    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


CALL_TIMEOUT = _envnum("SPECPACK_TIMEOUT", 30.0, float)
RETRY_ATTEMPTS = _envnum("SPECPACK_RETRY_ATTEMPTS", 2)
RETRY_BACKOFF = _envnum("SPECPACK_RETRY_BACKOFF", 0.5, float)
RETRY_AFTER_CAP = 10.0
# Statuses that mean "the server is asking you to come back later". Only these
# and transport errors are retried; a 4xx is the caller's answer, not noise.
RETRY_STATUSES = (429, 502, 503, 504)
# Methods whose repetition cannot create a second side effect. A POST/PUT/
# PATCH/DELETE that timed out may already have been applied, so replaying it
# would be a duplicate write — the agent is told the outcome is unknown instead.
IDEMPOTENT = ("GET", "HEAD", "OPTIONS")

MAX_BODY = 200_000

# A binary answer is streamed to a file on disk instead of being squeezed into
# a JSON-RPC string. Cycle 48 made binary payloads work UP TO 64 KB inline and
# then had to admit, in its own note, that above that the caller got only a size
# and a hash: "the same call with a smaller object or a narrower range will
# fit". For `GET /v1/quotes/{q}/pdf` and an octet-stream download that advice is
# wrong — there is no smaller object, the payload *is* the file. Measured in
# cycle 49: a 100 KB PDF came back unsaveable, and a 300 KB one was not even
# recognised as binary, because the `over` cap returned before any binary
# handling and advised page filters on an operation that declares none.
SAVE_MAX = _envnum("SPECPACK_SAVE_MAX", 64 * 1024 * 1024)  # never write more than this
SAVE_CHUNK = 256 * 1024          # streaming read size while writing a file
HEAD_PROBE = 4096                # bytes read first, enough for the binary sniff


def save_dir():
    """Where streamed binary answers land. Overridable so a test can point it at
    a throwaway directory rather than the user's real one."""
    d = os.environ.get("SPECPACK_SAVE_DIR")
    if not d:
        d = os.path.join(os.path.expanduser("~"), ".specpack", "downloads")
    return d


def _safe_stem(text, limit=40):
    """A filename fragment built from a spec-provided id, so a hostile or merely
    odd operation id (`../../etc/passwd`) cannot escape the save directory."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(text or "response")).strip("._-")
    return (s or "response")[:limit]


def _is_binary_response(content_type, head):
    """One definition of "this answer is bytes", used by the streaming path, the
    inline path and the post-hoc branch — three copies would drift.

    Two independent signals, in this order:
      * an unambiguous non-text media type;
      * a byte sniff, for servers that mislabel or omit Content-Type. Valid text
        never contains a NUL, and a UTF-16 BOM is the second reliable marker.
    """
    ct_bare = (content_type or "").split(";")[0].strip().lower()
    if ct_bare and not (
        ct_bare.startswith("text/")
        or ct_bare in ("application/json", "application/xml", "application/javascript")
        or ct_bare.endswith(("+json", "+xml"))
    ):
        return True
    head = head or b""
    return b"\x00" in head or b"\xff\xfe" in head[:2]


def _save_binary_response(handle, first, content_type, op_id, url, status):
    """Write a binary answer to disk while it streams, then describe it.

    Never raises: a full disk or an unwritable directory degrades to the cycle-48
    answer (size + sha256, no bytes) with a note naming the reason, because
    losing the file is better than losing the fact that the call succeeded.

    Every path out must report the PAYLOAD's byte count and hash, not the part
    that happened to be buffered when writing failed. Measured in this cycle's
    own test: the first version answered `bytes: 65537` for a 98,536-byte file
    after an I/O error, i.e. it described its own internal state as the answer.
    """
    sha = hashlib.sha256()
    sha.update(first)
    written = len(first)
    d = save_dir()
    path = None
    fh = None
    try:
        os.makedirs(d, exist_ok=True)
        name = (f"{int(time.time())}-{_safe_stem(op_id)}-"
                f"{hashlib.sha256(first).hexdigest()[:12]}.bin")
        path = os.path.join(d, name)
        fh = open(path, "wb")
        fh.write(first)
    except Exception as e:  # noqa: BLE001 - an I/O failure must not fail the call
        _unlink(path)
        path = None
        note = (f"the payload could not be written to {d!r} "
                f"({e.__class__.__name__}: {e}); set SPECPACK_SAVE_DIR to a "
                "writable directory")

    try:
        while True:
            chunk = handle.read(SAVE_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            sha.update(chunk)
            if written > SAVE_MAX:
                raise _TooBig(written)
            if fh is not None:
                fh.write(chunk)
    except _TooBig:
        _unlink(path)
        path = None
        note = (f"the payload is over the {SAVE_MAX:,}-byte save cap, so it was "
                "not written to disk; raise SPECPACK_SAVE_MAX or request a "
                "narrower range if the API supports one")
    except Exception as e:  # noqa: BLE001 - a write may fail mid-stream (ENOSPC)
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
            fh = None
        _unlink(path)
        path = None
        note = (f"the payload could not be written to {d!r} "
                f"({e.__class__.__name__}: {e}); set SPECPACK_SAVE_DIR to a "
                "writable directory")
    else:
        note = ""
    finally:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                path_failed = True
            else:
                path_failed = False
            if path_failed:
                _unlink(path)
                path = None
                note = note or (f"the payload could not be flushed to {d!r}")

    base = {"content_type": content_type or "application/octet-stream",
            "bytes": written, "sha256": sha.hexdigest()}
    if path:
        base.update({"path": path, "saved": True})
    else:
        base["note"] = note or "the payload was not written to disk"
        if written > SAVE_MAX:
            base["truncated_measurement"] = True
    return base


class _TooBig(Exception):
    """Raised inside the stream loop when a payload exceeds SAVE_MAX."""


def _unlink(path):
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass

# When an oversize response is drained to report its true size, stop here. A
# list endpoint that streams a gigabyte must not be read to the end.
DRAIN_CHUNK = 64 * 1024
DRAIN_CAP = 8 * 1024 * 1024

# Auto-pagination: how many smaller-page attempts to spend on one call, and the
# page sizes to try when the caller named none. Both are bounded on purpose — a
# tool call that retries forever is a hang, not a feature.
PAGE_RETRIES = 4
PAGE_SIZE_PLAN = (50, 20, 8, 3)

# Parameter names that mean "items per response" and "which page". Only a name
# the operation actually declares is ever sent: inventing `per_page` for an API
# that does not implement it turns one failed call into a request for a
# different resource. Ordered most-explicit first.
PAGE_SIZE_NAMES = ("per_page", "perPage", "page_size", "pageSize", "page-size",
                   "limit", "count", "page_count", "maxResults", "max_results",
                   "size", "top", "rows", "first")
PAGE_NUM_NAMES = ("page", "page_number", "pageNumber", "page_number", "offset",
                  "skip", "start", "startIndex", "after", "cursor", "marker",
                  "pageToken", "next_token")

USAGE = (
    "specpack compile <spec.yaml|spec.json> -o <dir>   compile an OpenAPI spec\n"
    "specpack serve <dir>                              run the MCP server on stdio\n"
    "specpack-mcp <dir>                                (same as serve, for client configs)\n"
)

TOOLS = [
    {
        "name": "specpack_search",
        "description": (
            "Search this API's operations by intent. Returns compact rows "
            "(id, method, path, summary). ALWAYS use this first instead of "
            "guessing endpoint names. Supports free-text and tag filters. If "
            "nothing matches, the response carries a 'hint' with the API's real "
            "resource words — retry with one of those."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "what you want to do, e.g. 'list repo issues'"},
                "tag": {"type": "string", "description": "optional tag filter"},
                "method": {"type": "string", "description": "optional HTTP method filter"},
                "limit": {"type": "integer", "description": "max rows (default 12, max 50)"},
                "offset": {"type": "integer", "description": "pagination offset"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "specpack_describe",
        "description": (
            "Get the full contract for one operation id returned by "
            "specpack_search: parameters, request body shape, responses, auth."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "operation id"}},
            "required": ["id"],
        },
    },
    {
        "name": "specpack_call",
        "description": (
            "Execute an operation against the live API. Only runs if SPECPACK_ALLOW_CALLS=1. "
            "Pass path_params, query and body as objects. Never invent credentials; "
            "they come from the server environment."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "path_params": {"type": "object"},
                "query": {"type": "object"},
                "headers": {"type": "object"},
                "body": {"description": "request body"},
            },
            "required": ["id"],
        },
    },
]


# ------------------------------------------------------------------ index
class IndexLoadError(Exception):
    """Raised when an index directory cannot be opened.

    MCP clients launch the server themselves, usually with a cwd of their own
    ($HOME for Claude Desktop, the project root for Cursor). A relative index
    path therefore breaks in a way the user never sees: the process dies with a
    traceback that only lands in the client's log. Every failure mode here must
    carry a sentence that says what to do.
    """


class Index:
    def __init__(self, index_dir):
        self.dir = os.path.abspath(index_dir)
        if not os.path.exists(self.dir):
            raise IndexLoadError(
                f"index directory not found: {self.dir}\n"
                "  MCP clients run this server from their own working directory, so a\n"
                "  relative path like ./mcp-github is resolved against the client's cwd,\n"
                "  not the shell you compiled in. Use an absolute path in the client config.\n"
                "  Build an index first: specpack compile <spec.yaml> -o <dir>"
            )
        if not os.path.isdir(self.dir):
            raise IndexLoadError(f"not a directory: {self.dir}")
        # Load under a SHARED lock. A build publishes four files one `os.replace`
        # at a time, so a reader arriving between two of those moves gets a
        # manifest from one document and operations from another — both valid
        # files, one impossible index.
        #
        # Shared, not exclusive: any number of servers can open one index at
        # once; it only excludes a publisher. The wait is SHORT and bounded
        # (5 s, SPECPACK_READ_LOCK_TIMEOUT): a publish holds the lock only for
        # four renames, so this is reached almost never, and if it is reached
        # the reader must not read anyway — reading unheld is exactly the mixed
        # index the lock exists to prevent (cycle 55: the first version passed
        # `blocking=False`, which polled the full 60 s default and then read the
        # files without the lock). A reader that cannot get the lock says a
        # build is in progress rather than serving half of two documents.
        try:
            with lock_dir(self.dir, exclusive=False,
                          timeout=_envnum("SPECPACK_READ_LOCK_TIMEOUT", 5.0, float)):
                self._read_files()
        except LockTimeout:
            raise IndexLoadError(
                f"a build is publishing into {self.dir} right now.\n"
                "  Reading the index mid-publish would mix two documents, so this load\n"
                "  was refused instead. Retry in a moment — a publish takes milliseconds.\n"
                "  If it never clears, another specpack compile is stuck: check\n"
                "  `ps aux | grep 'specpack compile'`."
            ) from None

    def _read_files(self):
        manifest_path = os.path.join(self.dir, "manifest.json")
        if not os.path.exists(manifest_path):
            raise IndexLoadError(
                f"not a SpecPack index: {manifest_path} is missing\n"
                "  Point serve at the directory produced by: specpack compile <spec> -o <dir>"
            )
        try:
            with open(manifest_path, encoding="utf-8") as f:
                self.manifest = json.load(f)
        except (OSError, UnicodeDecodeError) as exc:
            raise IndexLoadError(f"cannot read {manifest_path}: {exc}") from None
        except json.JSONDecodeError as exc:
            raise IndexLoadError(
                f"{manifest_path} is not valid JSON (line {exc.lineno}, column {exc.colno}).\n"
                "  The index is damaged; rebuild it with: specpack compile <spec> -o <dir>"
            ) from None
        if not isinstance(self.manifest, dict):
            raise IndexLoadError(f"{manifest_path} is damaged (top level is not an object)")
        ops_path = os.path.join(self.dir, "operations.jsonl")
        if not os.path.exists(ops_path):
            raise IndexLoadError(
                f"index is incomplete: {ops_path} is missing.\n"
                "  Rebuild it with: specpack compile <spec> -o <dir>"
            )
        self.ops = []
        self.by_id = {}
        try:
            with open(ops_path, encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        self.ops.append(rec)
                        self.by_id[rec["id"]] = rec
                    except (json.JSONDecodeError, KeyError, TypeError):
                        raise IndexLoadError(
                            f"{ops_path} is damaged at line {lineno}.\n"
                            "  Rebuild it with: specpack compile <spec> -o <dir>"
                        ) from None
        except (OSError, UnicodeDecodeError) as exc:
            raise IndexLoadError(f"cannot read {ops_path}: {exc}") from None
        if not self.ops:
            raise IndexLoadError(
                f"index has no operations: {ops_path} is empty.\n"
                "  The spec probably had no paths; rebuild with: specpack compile <spec> -o <dir>"
            )

        # Declared array serialization, written by compile beside the index when
        # (and only when) an operation declared something other than the
        # form/explode default. Absent file = every operation uses the default,
        # which is exactly the state of every index built before cycle 40 — so
        # an old index keeps working and no reader has to special-case it.
        self.query_styles = {}
        qs_path = os.path.join(self.dir, "query_styles.json")
        if os.path.exists(qs_path):
            try:
                with open(qs_path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    # {op_id: {param_name: encoding}} — the inner value is a dict,
                    # so filtering for strings here would silently load nothing
                    # (which is exactly what the first version of this did).
                    self.query_styles = {
                        k: {p: e for p, e in v.items() if isinstance(e, str)}
                        for k, v in loaded.items() if isinstance(v, dict)
                    }
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                # A corrupt hint file must not take the index down: the default
                # encoding is still a valid request for most APIs.
                self.query_styles = {}

        # Operations that carry bytes, and in which direction ("in"/"out"/
        # "both"). Absent file = none, which is the state of every index built
        # before cycle 48, so an old index keeps working untouched.
        self.binary_ops = {}
        bp = os.path.join(self.dir, "binary_ops.json")
        if os.path.exists(bp):
            try:
                with open(bp, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    self.binary_ops = {k: v for k, v in loaded.items()
                                       if isinstance(v, str)}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                self.binary_ops = {}

        # Vocab of every word that appears in any id or path. Spliced ids like
        # "subscriptionitems" (all lowercase, no separator) are segmented
        # against this vocabulary — without it, "cancel a subscription" can
        # never match "DeleteSubscriptionItemsItem".
        self._vocab = set()
        for r in self.ops:
            for blob in (r["id"], r["p"]):
                for w in re.split(r"[^A-Za-z0-9]+", blob):
                    for part in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", w):
                        if len(part) >= 3:
                            self._vocab.add(part.lower())
        self._vocab |= {
            "customer", "subscription", "payment", "invoice", "charge", "refund",
            "product", "price", "payout", "checkout", "session", "intent", "order",
            "account", "balance", "coupon", "discount", "plan", "review", "source",
            "token", "transfer", "webhook", "endpoint", "file", "link", "tax",
            "quote", "setup", "mandate", "terminal", "reader", "location", "ephemeral",
        }
        self._vocab_sorted = sorted(self._vocab, key=len, reverse=True)

    def _segment(self, word):
        """Greedy longest-match segmentation of a lowercase spliced word."""
        w = word.lower()
        if w in self._vocab:
            return {w}
        out, i = set(), 0
        while i < len(w):
            for v in self._vocab_sorted:
                if len(v) >= 3 and w.startswith(v, i):
                    out.add(v)
                    i += len(v)
                    break
            else:
                i += 1
        return out if out else {w}
        # precomputed search doc; cheap, in-memory, ~spec-sized
        self._doc = []
        for r in self.ops:
            text = " ".join(
                [r["id"], r["m"], r["p"], r.get("s") or "", " ".join(r.get("tags") or [])]
            ).lower()
            self._doc.append(text)

    _STOP = {"a", "an", "the", "to", "of", "for", "in", "on", "and", "or", "with",
             "get", "list", "api", "me", "my", "i", "how", "do"}

    # Verb -> the HTTP methods that verb may legitimately map to. A set, not a
    # single value: Stripe updates with POST while GitHub uses PATCH, and
    # "cancel" is DELETE in some APIs and POST /cancel in others.
    _VERBS = {
        "list": {"GET"}, "get": {"GET"}, "fetch": {"GET"}, "read": {"GET"},
        "show": {"GET"}, "retrieve": {"GET"}, "find": {"GET"}, "search": {"GET"},
        "create": {"POST"}, "add": {"POST"}, "make": {"POST"}, "post": {"POST"},
        "update": {"PATCH", "POST", "PUT"}, "edit": {"PATCH", "POST", "PUT"},
        "modify": {"PATCH", "POST", "PUT"}, "set": {"PATCH", "POST", "PUT"},
        "delete": {"DELETE"}, "remove": {"DELETE"}, "cancel": {"DELETE", "POST"},
        "expire": {"POST"}, "revoke": {"DELETE", "POST"},
    }

    # verbs that assert a write intent; read results must not dominate these
    _WRITE_VERBS = {"delete", "remove", "create", "add", "make", "update", "edit",
                    "modify", "cancel", "revoke", "expire"}

    # Path segments that name an *action* rather than a resource. An endpoint
    # ending in one of these (/v1/payment_intents/{id}/cancel) is a different
    # operation from the collection the user asked for.
    _ACTION_SEGS = {"cancel", "expire", "capture", "confirm", "search", "pay", "send",
                    "refund", "approve", "decline", "close", "reopen", "submit",
                    "finalize", "verify", "authorize", "void", "release", "apply"}

    # Curated synonyms for the vocabularies APIs actually use. Ranking quality is
    # the product; a small table beats a clever heuristic here.
    _ALIASES = {
        "pull": ["pulls", "pull"], "request": ["pulls", "pull", "request"],
        "repository": ["repos", "repositories", "repo"], "repo": ["repos", "repositories"],
        "repositories": ["repos", "repositories"], "issue": ["issues"],
        "user": ["users", "user"], "organisation": ["orgs"], "organization": ["orgs"],
        "org": ["orgs"], "comment": ["comments"], "release": ["releases"],
        "branch": ["branches"], "commit": ["commits"], "label": ["labels"],
        "workflow": ["actions", "workflows"], "package": ["packages"],
        "star": ["star", "stargazers"], "fork": ["forks"], "file": ["contents"],
        "content": ["contents"], "permission": ["permissions", "collaborators"],
    }

    @staticmethod
    def _stem(t):
        if t.endswith("ies") and len(t) > 4:
            return t[:-3] + "y"
        if t.endswith("ss") or t.endswith("us"):
            return t
        if t.endswith("s") and len(t) > 3:
            return t[:-1]
        return t

    @staticmethod
    def _hits(word, stems):
        """Does `word` match any of `stems`?

        Deliberately strict. An earlier prefix test let "sub" (from
        subscription_schedules) satisfy "subscription", which promoted every
        *schedule*/*item* endpoint above the real one. Matching must be exact,
        or equal after stemming joined words ("paymentintent" ~ "payment_intents").
        """
        if word in stems:
            return True
        wj = word.replace("_", "").replace("-", "")
        for s in stems:
            sj = s.replace("_", "").replace("-", "")
            if wj == sj:
                return True
            # equal once a trailing "s" is ignored on either side
            if wj.rstrip("s") == sj.rstrip("s") and len(wj) > 3:
                return True
        return False

    @staticmethod
    def _split_spliced(stems):
        """Handle PascalCase ids like PostProducts -> {'post','products'}."""
        out = set()
        for s in stems:
            parts = re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", s)
            if len(parts) > 1:
                out.update(p.lower() for p in parts)
            else:
                out.add(s.lower())
        return out

    def _path_stems(self, path):
        """Stems for a path, treated exactly like an id: lowercased and
        camel-split, plus the segment's own joined form.

        Cycle 21: this used to be `_stem(t)` on the RAW segment while every
        query token is lowercased first, so a camelCase path could never be
        matched by its own word. Measured over the 45-spec corpus: 351 of 656
        operations (54%) were unfindable by the identifier their spec prints.
        Keeping the joined form as well means a caller can paste the segment
        verbatim ("reportdefinition") and still land on it.
        """
        out = set()
        for t in re.split(r"[^A-Za-z0-9]+", path or ""):
            if not t or t.startswith("{"):
                continue
            parts = re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", t)
            if len(parts) > 1:
                out.update(self._stem(p.lower()) for p in parts)
                out.add(self._stem(t.lower()))
            else:
                out.add(self._stem(t.lower()))
        return out

    # read-style verbs that should not dominate a delete/update request
    _WRITE = {"delete": "DELETE", "remove": "DELETE", "create": "POST", "update": "PATCH"}

    def search(self, query, tag=None, method=None, limit=12, offset=0, _probe=False):
        q = (query or "").lower()
        tokens = [t for t in re.split(r"[^a-z0-9]+", q) if t]
        verb_words = set()
        for t in tokens:
            verb_words |= self._VERBS.get(t, set())
        # Intent, not just HTTP method: Stripe spells both "create" and "update"
        # as POST, so the method alone cannot pick collection vs item. The user's
        # verb is the only signal that separates them.
        intent_create = bool(set(tokens) & {"create", "add", "make", "new", "post"})
        intent_update = bool(set(tokens) & {"update", "edit", "modify", "set", "patch", "rename"})
        intent_delete = bool(set(tokens) & {"delete", "remove", "revoke", "destroy"})
        # "cancel a subscription" is DELETE on the item, but "cancel" also maps
        # to POST, which let the collection endpoint win. It is a lifecycle action
        # on one resource, so it belongs in the item group.
        intent_cancel = bool(set(tokens) & {"cancel", "expire", "revoke", "pause",
                                            "resume", "close", "reopen"})
        intent_list = bool(set(tokens) & {"list", "all", "every"}) or (
            "search" in tokens)
        intent_get = bool(set(tokens) & {"get", "fetch", "retrieve", "read", "show", "find"})
        content = [
            self._stem(t) for t in tokens
            if t not in self._VERBS and t not in self._STOP
            and not (t in ("an", "a", "the", "any", "some"))
        ]
        content = [c for c in content if c]
        # If the query is a bare known endpoint name ("search repos"), the words
        # are the noun, not a verb — otherwise nothing matches /search/repos.
        if not content:
            content = [self._stem(t) for t in tokens if t not in self._STOP
                       and t not in ("an", "a", "the", "any", "some")]

        scored = []
        for rec in self.ops:
            if method and rec["m"] != method.upper():
                continue
            if tag and tag.lower() not in [t.lower() for t in rec.get("tags") or []]:
                continue
            rid = rec["id"].lower()
            if "/" in rid:
                head_s, tail_s = rid.split("/", 1)
            else:
                # Stripe writes PascalCase with no separator: "PostProducts".
                # Splitting "all but the last word" into a *head* is meaningless
                # here: PostCustomerSessions would put the resource "Customer" in
                # the head (+6) while PostCustomers keeps it in the tail (+0.8),
                # which ranked customer_sessions above customers. The leading
                # HTTP verb is the only structural part worth separating.
                parts = re.findall(r"[A-Z][a-z0-9]*|[a-z0-9]+", rec["id"])
                if len(parts) > 1 and parts[0].lower() in ("post", "get", "put",
                                                           "patch", "delete"):
                    head_s = ""
                    tail_s = "_".join(parts[1:]).lower()
                elif len(parts) > 1:
                    head_s = "_".join(parts[:-1]).lower()
                    tail_s = parts[-1].lower()
                else:
                    head_s, tail_s = rid, ""
            head_stems = {self._stem(t) for t in re.split(r"[^A-Za-z0-9]+", head_s) if t}
            tail_stems = {self._stem(t) for t in re.split(r"[^A-Za-z0-9]+", tail_s) if t}
            head_stems = self._split_spliced(head_stems)
            tail_stems = self._split_spliced(tail_stems)
            # segment leftovers that are still long lowercase splices
            head_stems = {s for t in head_stems for s in (self._segment(t) if len(t) > 8 else {t})}
            tail_stems = {s for t in tail_stems for s in (self._segment(t) if len(t) > 8 else {t})}
            path_stems = self._path_stems(rec["p"])

            score = 0.0
            matched = 0
            for c in content:
                variants = [c] + [self._stem(a) for a in self._ALIASES.get(c, [])]
                in_head = any(self._hits(v, head_stems) for v in variants)
                in_path = any(self._hits(v, path_stems) for v in variants)
                in_tail = any(self._hits(v, tail_stems) for v in variants)
                if in_head:
                    score += 6.0
                if in_path:
                    score += 2.5
                if in_tail:
                    score += 0.8
                if in_head or in_path or in_tail:
                    matched += 1

            # every content word must land somewhere, or this is a different topic
            fully_covered = bool(content) and matched == len(content)
            if content:
                if matched == 0:
                    continue          # nothing about the request matched: drop it
                coverage = matched / len(content)
                if coverage < 1.0:
                    score *= 0.25 + 0.5 * coverage

            # "search X" should prefer the API's dedicated search endpoints
            if "search" in tokens and rec["p"].lower().startswith(("/search", "search")):
                score += 7.0
                search_endpoint = True
            else:
                search_endpoint = False
            # ...but a /search endpoint is a *different feature*, not the canonical
            # resource: /search/commits is not "list commits in a repo".
            if not search_endpoint and rec["p"].lower().startswith(("/search", "search")):
                score -= 5.0

            if verb_words and rec["m"] in verb_words:
                score += 1.5
            elif verb_words:
                # asking to delete/update and getting 50 read endpoints back is
                # the classic bad answer; demote the wrong-verb results
                score -= 2.5
            if verb_words:
                if any(v in tail_stems for v in verb_words):
                    score += 3.0
                elif any(v in head_stems for v in verb_words):
                    score += 1.5

            # specificity: extra unrelated words in the resource name mean the
            # operation is a narrower special case ("pull-request-stacks" vs "pulls")
            extra = max(0, len(head_stems) - matched)
            if search_endpoint:
                extra = 0          # /search/... ids are short by construction
            score -= 0.9 * extra

            # Exact-name bonus: the canonical endpoint is usually named exactly
            # after the requested noun ("create a customer" -> .../customers).
            if content:
                want = {self._stem(c) for c in content}
                if want and want <= head_stems and len(head_stems) <= len(want) + 1:
                    score += 2.0
            elif search_endpoint:
                # query was just the verb ("search repos" -> content words are
                # only aliases); the /search endpoint is the intended target
                score += 3.0
            # REST semantics: a collection path (no trailing {param}) is the
            # target for list/create; an item path is the target for
            # get/update/delete. This is the strongest structural signal there is.
            segs = [s for s in rec["p"].strip("/").split("/") if s]
            ends_in_param = bool(segs) and segs[-1].startswith("{")
            last_seg_l = segs[-1].lower() if segs else ""
            ends_in_action = (not ends_in_param) and last_seg_l in self._ACTION_SEGS
            # An action suffix is a distinct operation: /payment_intents/{id}/cancel
            # is not "create a payment intent". Demote it unless the user asked
            # for that action by name.
            if ends_in_action and last_seg_l not in tokens:
                score -= 4.0

            # Create/list want a collection; get/update/delete want an item.
            # Decided by the user's verb, never by HTTP method alone: Stripe uses
            # POST for "update <item>" as well.
            if intent_create:
                score += 3.5 if (not ends_in_param and not ends_in_action) else -2.5
            elif intent_list:
                score += 2.0 if not ends_in_param else -2.0
            elif intent_get:
                score += 2.5 if ends_in_param else -1.5
            elif intent_update or intent_delete or intent_cancel:
                score += 3.0 if ends_in_param else -2.5
                # "cancel" legitimately maps to DELETE in one API and to a POST
                # action in another. When the item endpoint offers both, DELETE is
                # the cancel operation and POST is the "update, cancel later one"
                # variant — prefer DELETE, and prefer an explicit /cancel action
                # over an unqualified POST.
                if intent_cancel and not intent_delete:
                    if rec["m"] == "DELETE":
                        score += 2.0
                    elif rec["m"] == "POST":
                        score += 1.0 if ends_in_action else -1.5
            elif verb_words:
                if verb_words & {"GET", "POST"} and "POST" in verb_words and not ends_in_param:
                    score += 3.0
                elif verb_words == {"GET"} and not ends_in_param:
                    score += 1.5
                elif verb_words & {"GET"} and ends_in_param:
                    score += 1.0
                elif verb_words & {"DELETE", "PATCH", "PUT"} and ends_in_param:
                    score += 3.0

            # Canonical-endpoint rule: for a collection-level request ("create a
            # customer"), the right target is the path that ENDS at the resource
            # (/v1/customers), not a sub-resource (/v1/customers/{id}/cards).
            path_segs = [s for s in rec["p"].strip("/").split("/") if s and not s.startswith("{")]
            last_seg_stem = self._stem(path_segs[-1].lower()) if path_segs else ""
            if content and last_seg_stem:
                if any(self._hits(self._stem(c), {last_seg_stem}) for c in content):
                    score += 3.5
                subs = 0
                for c in content:
                    variants = [self._stem(c)] + [self._stem(a) for a in self._ALIASES.get(c, [])]
                    if any(self._hits(v, {last_seg_stem}) for v in variants):
                        subs += 1
                if subs == 0:
                    score -= 1.5

            depth = rec["p"].strip("/").count("/")
            if depth > 1:
                score -= 1.2 * (depth - 1)
            # Popularity prior, derived from the spec's own shape. Among otherwise
            # tied candidates ("list commits" -> repos/... or gists/...), the one
            # under the resource the API is mostly about is what a user means.
            # Capped small: it must break ties, never override a real match, and
            # never create a match — an empty query must stay empty.
            if content or verb_words:
                root = next((s for s in rec["p"].strip("/").split("/")
                             if s and not s.startswith("{")), "").lower()
                share = self._root_share().get(root, 0.0)
                score += min(2.0, 6.0 * share)
            if len(tail_stems) > 2:
                score -= 0.7 * (len(tail_stems) - 2)
            if re.search(r"(?i)\b(comment|reaction|timeline|event|legacy|dependency|attestation)\b", rid):
                score -= 1.0
            if rec.get("deprecated"):
                score -= 5.0

            if score > 0 or fully_covered:
                score -= 0.001 * len(rec["p"])
                scored.append((score, rec))
        scored.sort(key=lambda x: (-x[0], x[1]["p"]))
        total = len(scored)

        # A zero-result search is a dead end for an agent: it gets an empty list
        # and no way to learn the API's own vocabulary. Since the index is local
        # and tiny, hand back the real resource words to retry with.
        if total == 0 and not _probe:
            # Cycle 21: the hint must not be a second dead end. Measured on the
            # corpus, vocabulary() offered "reportdefinition", and searching that
            # very word returned 0 — so an agent following the hint burned turns
            # on advice the server had not checked. Keep only words this search
            # can actually resolve.
            usable = []
            for word in self.vocabulary():
                probe = self.search(word, limit=1, _probe=True)
                if probe.get("total_matches"):
                    usable.append(word)
                if len(usable) >= 8:
                    break
            return {"total_matches": 0, "offset": offset, "returned": 0, "results": [],
                    "hint": {
                        "message": "no operation matched those words; retry with a "
                                   "word from 'resources' or a shorter query",
                        "resources": usable,
                        "query_terms_used": list(content),
                    }}

        page = scored[offset: offset + limit]
        rows = [
            {
                "id": r["id"], "method": r["m"], "path": r["p"],
                "summary": r.get("s") or "",
            }
            for _s, r in page
        ]
        return {"total_matches": total, "offset": offset, "returned": len(rows), "results": rows}

    def _root_share(self):
        """How many operations hang off each top-level resource.

        Derived from the spec itself. Used as a popularity prior: "list commits"
        has four equally-plausible endpoints, and the one under the API's dominant
        resource (repos, not gists) is the answer a user means. Computed once.
        """
        if getattr(self, "_root_cache", None) is None:
            counts = {}
            for rec in self.ops:
                segs = [s for s in rec["p"].strip("/").split("/")
                        if s and not s.startswith("{")]
                if segs:
                    counts[segs[0].lower()] = counts.get(segs[0].lower(), 0) + 1
            total = sum(counts.values()) or 1
            self._root_cache = {k: v / total for k, v in counts.items()}
        return self._root_cache

    def vocabulary(self, limit=12):
        """The index's own resource vocabulary, most-populated first.

        Derived from the first non-parameter path segment and the spec's tags —
        both are things the API author actually named, not guesses.
        """
        if getattr(self, "_res_vocab", None) is not None:
            return self._res_vocab[:limit]
        counts = {}
        # Prefixes that say nothing about the resource: API versioning and the
        # ubiquitous "api"/"apis" root. Suggesting "v2" to an agent is a dead
        # end, so they only survive if nothing else exists.
        noise = re.compile(r"(?i)^(v\d+(\.\d+)*|api|apis|rest|graphql|openapi|beta|alpha|core_v\d+.*)$")
        for rec in self.ops:
            segs = [s for s in rec["p"].strip("/").split("/") if s and not s.startswith("{")]
            if segs:
                root = re.sub(r"(?i)(\.json|\.xml)$", "", segs[0]).lower()
                if root and len(root) < 40 and not noise.match(root):
                    counts[root] = counts.get(root, 0) + 1
            for t in rec.get("tags") or []:
                t = str(t).strip().lower()
                if t and len(t) < 40 and not noise.match(t):
                    counts[t] = counts.get(t, 0) + 1
        if not counts:
            # nothing but noise: fall back to the raw roots so the hint is never empty
            for rec in self.ops:
                segs = [s for s in rec["p"].strip("/").split("/") if s and not s.startswith("{")]
                if segs:
                    counts[segs[0].lower()] = counts.get(segs[0].lower(), 0) + 1
        # path verbs like "search" are legitimate roots too
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        self._res_vocab = [k for k, _ in ranked]
        return self._res_vocab[:limit]

    def describe(self, op_id):
        rec = self.by_id.get(op_id)
        if not rec:
            near = [r["id"] for r in self.ops if op_id.lower() in r["id"].lower()][:5]
            return {"error": f"unknown operation id {op_id!r}", "did_you_mean": near}
        return _describe_payload(
            rec,
            _compact_auth(self.manifest.get("security_schemes")),
            _eff_auth(rec, self.manifest),
            _root_auth(self.manifest),
            self.binary_ops.get(rec["id"]),
        )


# ------------------------------------------------------------------ call
def _describe_payload(rec, auth, eff_auth=None, root_auth=None, binary=None):
    """`describe` output: the operation's contract, without internal bookkeeping.

    Three fields in the compiled record are not information the caller can act
    on, and together they were 12-15% of every describe (measured over all 1,294
    GitHub and 612 Stripe operations, real BPE tokens):

      i     the row's position in operations.jsonl. Internal; no tool reads it.
      p     the raw path — *always* a suffix of `url` (verified 1,906/1,906 ops),
            so `url` already carries it. Keeping both sent the path twice.
      deprecated:false / tags:[]   `false` and `[]` say "nothing here"; absence
            says the same thing in fewer tokens.

    Everything with content survives untouched — id, m, url, params, body, resp,
    s, tags when non-empty, deprecated only when true. `url` is what
    `perform_call` path-substitutes, so it must stay.

    Cycle 12 followed the same rule one level down and found two more values
    that restate a default rather than say anything:

      body: null                919 GitHub ops. "no request body". Measured
                                cost 4 tok each. Absence says it cheaper.
      params[*].required:false  1,099 GitHub + 959 Stripe params. False is the
                                OpenAPI default for a parameter; only `true`
                                carries news. Measured -5,495 / -4,795 tok.

    Measured over all 1,906 ops (real BPE): -10,090 tok GitHub (-5.0%),
    -4,795 Stripe (-3.8%), -14,885 total (-4.5%).

    Deliberately KEPT after measuring them (they are spec content, not padding):
      resp   the only place a spec's failure codes live (GitHub ships 404/422/
             429 per op). Dropping it is -7.5% but loses information, so no.
      tags   the API's own vocabulary; the zero-match hint derives from it.
    """
    out = {}
    for k, v in rec.items():
        if k in ("i", "p"):
            continue
        if k == "deprecated" and not v:
            continue
        if k == "tags" and not v:
            continue
        if k == "body" and not v:
            continue
        if k == "params" and v:
            v = [{pk: pv for pk, pv in p.items() if not (pk == "required" and pv is False)}
                 for p in v]
        out[k] = v
    if auth:
        out["security_schemes"] = auth
    # Which credential THIS operation actually needs. Emitted only when it says
    # something the manifest-wide scheme list does not already imply: an
    # inheriting operation pays nothing, and GitHub (no security at all) and
    # Stripe (uniform root default) stay byte-identical to the published
    # indexes, so no published token figure moves.
    if eff_auth is not None and not _same_auth(eff_auth, root_auth):
        out["auth"] = "none" if not eff_auth else eff_auth
    # Only the four operations that actually carry bytes pay for this, and they
    # are exactly the ones whose caller must know: without it a file upload
    # arrives as a JSON string and the 4xx that follows describes a request the
    # caller never made. Same rule as `auth` above — no news, no bytes.
    if binary:
        out["binary"] = binary
    return out


def _compact_auth(schemes):
    """The auth block an agent can act on, without the null padding.

    `security_schemes` is echoed into every `describe`. As compiled, OpenAPI
    schemes carry the union of every field any scheme type might use, so a
    Stripe index sends `{"type":"http","in":null,"param":null,"scheme":"basic",
    "flows":null}` — 64 tokens, 12–34% of a small describe, of which the only
    usable part is the scheme name. Dropping the nulls costs the agent nothing:
    it never needed to know that an http scheme has no `param`.
    """
    out = {}
    for name, s in (schemes or {}).items():
        if not isinstance(s, dict):
            continue
        t = s.get("type")
        if t == "apiKey":
            out[name] = {"type": "apiKey", "in": s.get("in"), "param": s.get("param")}
        elif t == "http":
            out[name] = {"type": "http", "scheme": s.get("scheme")}
        elif t == "oauth2":
            out[name] = {"type": "oauth2"}
        else:
            out[name] = {"type": t}
    return out


def _paging_param(rec, names):
    """The page-size or page-number query param this operation actually declares.

    Returns (name, spec) or (None, None). Derived from the compiled record, so a
    name is only ever sent when the spec says the endpoint accepts it.
    """
    declared = {}
    for p in rec.get("params") or []:
        if p.get("in") == "query":
            declared[p["name"]] = p
    for wanted in names:
        for name in declared:
            if name.lower() == wanted.lower():
                return name, declared[name]
    return None, None


def _drain_size(r, read_so_far):
    """Consume the rest of an oversize response to learn its real size.

    Content-Length was absent on the responses that motivated cycle 17, so a
    true byte count has to be counted, not read off a header. Bounded by
    DRAIN_CAP so a streaming endpoint cannot park the server.
    """
    total = read_so_far
    try:
        while total < DRAIN_CAP:
            chunk = r.read(DRAIN_CHUNK)
            if not chunk:
                return total
            total += len(chunk)
    except Exception:  # noqa: BLE001
        pass
    return total


def _paging_advice(rec, query):
    """A concrete next page for this operation, or a generic sentence."""
    size_name, size_spec = _paging_param(rec, PAGE_SIZE_NAMES)
    num_name, num_spec = _paging_param(rec, PAGE_NUM_NAMES)
    if not size_name:
        return (
            "this operation declares no page-size parameter, so narrow it with a "
            "filter (date range, state, path) or call a more specific endpoint"
        )
    current = (query or {}).get(size_name)
    smaller = [n for n in PAGE_SIZE_PLAN if not current or
               (isinstance(current, (int, float)) and n < current) or
               (isinstance(current, str) and current.isdigit() and n < int(current))]
    next_size = smaller[0] if smaller else None
    tip = f"retry with {size_name}={next_size}" if next_size else f"lower {size_name}"
    if num_name:
        tip += f" and {num_name}=1, then {num_name}=2, {num_name}=3 …"
    return tip


def _root_auth(manifest):
    """The document-level default credential requirement, in spec order."""
    root = manifest.get("security")
    if isinstance(root, dict):
        if root.get("none"):
            return []
        return [list(a) for a in root.get("alts") or []]
    return None


def _same_auth(a, b):
    """Order-insensitive equality: two spellings of the same requirement match.

    Order is preserved in the payload (perform_call walks it), but "did this
    operation restate the root default?" is a set question.
    """
    if a is None or b is None:
        return a is b
    return sorted(tuple(x) for x in a) == sorted(tuple(x) for x in b)


def _eff_auth(rec, manifest):
    """The credential requirement that actually applies to THIS operation.

    Returns [] for "no auth declared", None for "nothing to say" (no security
    anywhere in the spec), or a list of alternatives in spec order. An
    alternative that names MORE THAN ONE scheme is a requirement to satisfy all
    of them together (cycle 53, measured at 112 of 680 corpus operations) —
    that is OpenAPI's own reading: the outer list is OR, each inner list is AND,
    so `[[a], [b, c]]` already says "a, or both b and c".

    `describe` used to show only the whole-manifest `security_schemes`, which
    names every scheme the API knows but never says which one an operation
    takes. Measured over the 45-spec apis.guru corpus (656 operations), 244 of
    them (37%) require something other than the document default — vercel 111
    of 113 operations, adyen, twilio, datastore. An agent that read the scheme
    list had no way to tell which of the two alternatives the call needed, so
    the credential it placed was derived from the global list, not from the
    operation. Same defect class as cycle 19 (credential placed by the wrong
    rule), one layer up in the contract.
    """
    sec = rec.get("sec")
    if isinstance(sec, dict):
        if sec.get("none"):
            return []
        return [list(a) for a in sec.get("alts") or []]
    return _root_auth(manifest)


def _sec_alts(rec, manifest):
    """The scheme-name alternatives this operation accepts, in spec order.

    Precedence is OpenAPI's: an operation's own `security` overrides the path
    item's, which overrides the document root. `security: []` compiles to
    {"none": True} and is honoured as "no credential here" rather than being
    read as "inherit" — an endpoint that means "no auth" would otherwise be
    sent a credential it may reject.
    """
    sec = rec.get("sec")
    if isinstance(sec, dict):
        if sec.get("none"):
            return []
        return [list(a) for a in sec.get("alts") or [] if a]
    root = manifest.get("security")
    if isinstance(root, dict):
        if root.get("none"):
            return []
        return [list(a) for a in root.get("alts") or [] if a]
    return []


class CrossOriginRedirectRefused(Exception):
    """A redirect would have carried the credential to a host the spec never named."""

    def __init__(self, from_url, to_url):
        self.from_url = from_url
        self.to_url = to_url
        super().__init__(f"refused cross-origin redirect to {to_url}")


class _NoCrossOriginCredential(urllib.request.HTTPRedirectHandler):
    """Refuse a redirect that changes origin while a credential is attached.

    Measured on CPython 3.12 before this existed: `HTTPRedirectHandler.redirect_request`
    copies every non-content header onto the new request, so a 302 to a DIFFERENT
    host re-sent `X-API-Key`, `Cookie` and `Authorization` to it. Probed on the
    wire with two local servers: all three shapes arrived at the foreign host, and
    that host's body came back as if it were the API's own answer.

    A redirect is the API's doing or an attacker's; either way the credential is
    scoped to the origin the spec declared, never to wherever it points.
    Same-origin redirects (http->https, trailing-slash moves) still work.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = req.full_url
        o_old, o_new = urllib.parse.urlsplit(old), urllib.parse.urlsplit(newurl)
        same_origin = (o_old.scheme.lower() == o_new.scheme.lower()
                       and o_old.hostname == o_new.hostname
                       and (o_old.port or 0) == (o_new.port or 0))
        if not same_origin and (req.headers or req.unredirected_hdrs):
            raise CrossOriginRedirectRefused(old, newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _auth_slot(name, s):
    """The environment variable one named scheme reads its credential from.

    OpenAPI puts many schemes in one requirement list, and they are not
    interchangeable: `{apiKey, clientId}` wants two DIFFERENT values in two
    headers. One global SPECPACK_TOKEN cannot be both, and sending it twice
    would put the same string in two slots the API treats as a pair. So each
    scheme gets its own variable, named after the scheme the spec declares.
    """
    return "SPECPACK_" + re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")


def _slot_value(name, s, used):
    """The credential configured for this scheme, or None.

    `used` maps an environment variable to the scheme that already consumed it,
    so the generic SPECPACK_TOKEN is never silently spent twice (once as a
    bearer token and once as an API key) — the caller would get a 401/403 from
    the API with no way to tell which slot was wrong.
    """
    var = _auth_slot(name, s)
    val = os.environ.get(var)
    if val and val.strip():
        return val.strip()
    t = (s.get("type") or "")
    if t == "http" and (s.get("scheme") or "").lower() == "basic":
        u = os.environ.get("SPECPACK_USER")
        p = os.environ.get("SPECPACK_PASSWORD")
        if u and p:
            return "basic:" + u + ":" + p       # a pair, not a single token
    token = os.environ.get("SPECPACK_TOKEN")
    if token and token.strip():
        owner = used.get("SPECPACK_TOKEN")
        if owner is None:
            used["SPECPACK_TOKEN"] = name
            return token.strip()
        if owner == name:
            return token.strip()
    return None


def _place(name, s, headers, q, cred, used):
    """Put one credential where the spec says this scheme lives.

    Returns True when the slot was filled. `cred` may be a bare token or the
    `basic:user:pass` pair built by `_slot_value_specific`.
    """
    t = s.get("type")
    scheme = (s.get("scheme") or "").lower()
    is_basic = cred.startswith("basic:")
    if t == "apiKey":
        where = s.get("in")
        param = s.get("param") or s.get("name") or name
        if where == "header":
            headers[param] = cred
            return True
        if where == "query":
            q[param] = cred
            return True
        if where == "cookie":
            prev = headers.get("Cookie")
            headers["Cookie"] = f"{prev}; {param}={cred}" if prev else f"{param}={cred}"
            return True
        return False
    if t == "http" and scheme == "basic":
        if not is_basic:
            return False
        _, u, p = cred.split(":", 2)
        headers["Authorization"] = "Basic " + base64.b64encode(f"{u}:{p}".encode()).decode()
        return True
    if t == "http" and scheme == "bearer":
        if is_basic:
            return False
        headers["Authorization"] = f"Bearer {cred}"
        return True
    if t == "oauth2":
        if is_basic:
            return False
        headers["Authorization"] = f"Bearer {cred}"
        return True
    return False


def _slot_hint(name, s):
    """The environment variables a caller must set to fill this scheme's slot.

    Basic auth is a PAIR (`SPECPACK_USER` + `SPECPACK_PASSWORD`), not a
    per-scheme variable — naming `SPECPACK_BASICAUTH` there would send the
    caller after a variable nothing reads.
    """
    if s.get("type") == "http" and (s.get("scheme") or "").lower() == "basic":
        return "SPECPACK_USER + SPECPACK_PASSWORD"
    return _auth_slot(name, s)


def _any_credential(alts, schemes):
    """Is a credential configured for ANY scheme this operation names?

    Deliberately asks about the schemes in THIS requirement rather than about
    the environment as a whole: a caller who set `SPECPACK_APIKEY` for one API
    must not have that value read as "a credential exists" for an unrelated
    scheme, which would turn an ordinary unauthenticated call into a refusal.
    """
    for names in alts:
        for name in names:
            s = schemes.get(name)
            if not isinstance(s, dict):
                continue
            var = _auth_slot(name, s)
            if os.environ.get(var, "").strip():
                return True
            if (s.get("type") == "http"
                    and (s.get("scheme") or "").lower() == "basic"
                    and os.environ.get("SPECPACK_USER")
                    and os.environ.get("SPECPACK_PASSWORD")):
                return True
    return bool(os.environ.get("SPECPACK_TOKEN", "").strip())


def _apply_auth(headers, q, rec, manifest):
    """Place the credential in the shape THIS operation actually declares.

    Before this, perform_call took the first declared scheme and sent
    "Authorization: Bearer <token>" for anything that was not apiKey-in-header.
    Measured over 45 published specs from apis.guru (594 operations), that was
    wrong three separate ways:

      * Stripe — the spec the headline benchmark rests on — declares
        basicAuth BEFORE bearerAuth, so a token set for it went out as Bearer
        and would have been refused. Picking the first scheme is not picking
        the right one.
      * 24 operations require http basic (twilio, adyen) and cannot accept a
        Bearer header at all.
      * 4 operations require the key as a QUERY parameter (mineskin), which a
        header can never satisfy.
      * 129 operations name a scheme other than the first declared; the old
        code could only ever use the first.

    Cycle 53: the loop below returned on the FIRST name it could satisfy, which
    silently read an AND-list as an OR-list. OpenAPI is explicit — every name in
    one requirement object must be satisfied together — and measured over the
    46-spec apis.guru corpus, 112 of 680 operations (16%) declare such a
    requirement. Checked live: a spec requiring `X-Api-Key` AND `X-Client-Id`
    got one header, the server answered 200, and the caller had no way to see
    that the request was not the documented one. Now a requirement is satisfied
    only when ALL of its names are; the first requirement that can be fully
    satisfied wins, and each scheme draws from its own slot.

    Returns an error dict when the operation cannot be called as configured, so
    the caller learns why instead of reading a 401 from the API.
    """
    schemes = manifest.get("security_schemes") or {}
    alts = _sec_alts(rec, manifest)
    token = os.environ.get("SPECPACK_TOKEN")
    if token:
        token = token.strip()
    user = os.environ.get("SPECPACK_USER")
    pwd = os.environ.get("SPECPACK_PASSWORD")
    has_basic = bool(user and pwd)

    if not alts:
        # No security declared for this operation. Sending a credential to an
        # endpoint that declares none is not "helpful": some APIs reject an
        # unexpected Authorization header, and the spec is the contract.
        return None

    if not _any_credential(alts, schemes):
        # Nothing is configured at all. This is NOT a configuration mistake to
        # report: an unauthenticated call is a legitimate request, and the API is
        # the authority on whether it is acceptable (public endpoints under a
        # `security` root are common — petstore's pet lookup answers without a
        # key). Refusing here would break every public endpoint of every spec
        # that declares a document-level default. The refusal below is for the
        # case that matters: a credential IS configured and cannot satisfy what
        # the operation declares, so the call would go out half-authenticated.
        return None

    used = {}                       # env var -> scheme that already spent it
    partial = []                    # requirements we could only partly fill
    for names in alts:
        used_before = dict(used)
        plan = []
        shortage = []
        for name in names:
            s = schemes.get(name)
            if not isinstance(s, dict):
                shortage.append((name, "scheme name is not declared"))
                continue
            cred = _slot_value(name, s, used)
            if cred is None:
                shortage.append((name, f"no credential for {_auth_slot(name, s)}"))
                continue
            plan.append((name, s, cred))
        if shortage:
            used.clear()
            used.update(used_before)
            partial.append((names, shortage))
            continue
        # Every name in this requirement can be satisfied. Place them all into
        # scratch copies first: a scheme whose slot cannot be filled (a basic
        # pair met a bearer scheme, say) must fail the requirement rather than
        # half-fill it and report success.
        h2 = dict(headers)
        q2 = dict(q)
        placed_all = True
        for name, s, cred in plan:
            if not _place(name, s, h2, q2, cred, used):
                placed_all = False
                partial.append((names, [(name, "credential does not fit this scheme")]))
                break
        if not placed_all:
            used.clear()
            used.update(used_before)
            continue
        headers.update(h2)
        q.update(q2)
        return None

    # No requirement could be fully satisfied. Say exactly which slot is empty
    # for the requirement that is closest to working, so a two-key API does not
    # arrive as a bare 401.
    if partial:
        names, shortage = min(partial, key=lambda p: len(p[1]))
        missing = [n for n, _ in shortage]
        vars_ = sorted({_slot_hint(n, schemes.get(n) or {}) for n in names})
        return {
            "error": (f"this operation requires {len(names)} credential(s) together "
                      f"({', '.join(names)}); missing: {', '.join(missing)}"),
            "schemes": {n: {k: v for k, v in (schemes.get(n) or {}).items()
                            if k in ("type", "in", "name", "param", "scheme")}
                        for n in names},
            "fix": (f"set {', '.join(vars_)} in the server's environment "
                    f"(one value per scheme; they are not interchangeable), then retry"),
        }

    need = sorted({n for names in alts for n in names})
    shapes = sorted({f"{schemes.get(n, {}).get('type')}"
                     f"{'/' + str(schemes.get(n, {}).get('in')) if schemes.get(n, {}).get('in') else ''}"
                     f"{'/' + str(schemes.get(n, {}).get('scheme')) if schemes.get(n, {}).get('scheme') else ''}"
                     for n in need})
    env = ("SPECPACK_USER + SPECPACK_PASSWORD" if any("basic" in s for s in shapes)
           else "SPECPACK_TOKEN")
    return {
        "error": (f"this operation requires {', '.join(shapes)} auth "
                  f"(scheme(s): {', '.join(need)}) and no usable credential is configured"),
        "fix": f"set {env} in the server's environment, then retry",
    }


def _classify_transport(exc):
    """Turn a transport exception into (sentence, kind).

    The kinds drive what the caller is told to do, so they are deliberate: a
    timeout, a name that does not resolve, a closed connection and a refused
    connection are four different problems with four different next steps, and
    every one of them used to arrive as an identical `request failed: <repr>`.
    """
    if isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError):
        reason = exc.reason
    else:
        reason = exc
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return (f"no response within {CALL_TIMEOUT:g}s (the server accepted the "
                f"connection and did not answer)", "timeout")
    if isinstance(reason, socket.gaierror):
        return ("the host name does not resolve (domain typo, or an API that no "
                "longer exists)", "dns")
    if isinstance(reason, ConnectionRefusedError):
        return ("the host refused the connection (nothing is listening on that "
                "port)", "refused")
    if isinstance(reason, (ConnectionResetError, BrokenPipeError)):
        return ("the connection was closed mid-request", "reset")
    if isinstance(reason, ssl.SSLError):
        return (f"the TLS handshake failed: {reason}", "tls")
    return (f"{type(reason).__name__}: {reason}", "other")


def _transport_fix(kind, method):
    """What the caller can actually do about each transport failure."""
    if kind == "timeout":
        return (f"the API did not answer within {CALL_TIMEOUT:g}s; retry later, or "
                "raise SPECPACK_TIMEOUT in the server's environment if this "
                "endpoint is known to be slow")
    if kind == "dns":
        return ("check the host in the spec, or recompile the index with "
                "--base-url pointing at the real API host")
    if kind == "refused":
        return ("the documented host is not accepting connections; the index may "
                "point at a sandbox or retired endpoint")
    if kind == "reset":
        return "the server dropped the request; retry, and narrow it if it recurs"
    if kind == "tls":
        return "the certificate could not be verified; do not disable verification"
    return "retry later; if it persists the API or the network is the problem"


def perform_call(index: Index, op_id, path_params=None, query=None, body=None,
                 caller_headers=None):
    if os.environ.get("SPECPACK_ALLOW_CALLS") != "1":
        return {"error": "live calls disabled; set SPECPACK_ALLOW_CALLS=1 to enable"}
    rec = index.by_id.get(op_id)
    if not rec:
        return {"error": f"unknown operation id {op_id!r}"}

    url = rec.get("url") or rec["p"]
    for k, v in (path_params or {}).items():
        url = url.replace("{" + k + "}", urllib.parse.quote(str(v), safe=""))
    leftover = re.findall(r"\{([^}]+)\}", url)
    if leftover:
        return {"error": f"missing path params: {leftover}"}
    if not url.startswith(("http://", "https://")):
        base = index.manifest.get("base_url")
        if isinstance(base, str) and base.startswith(("http://", "https://")):
            url = base.rstrip("/") + url
        else:
            # The spec itself carried no absolute base (relative `servers`, or a
            # Swagger 2.0 doc without `host`). Say so, and say how to fix it —
            # urllib would otherwise raise "unknown url type" from deep inside.
            return {
                "error": (
                    "this index has no absolute base URL, so the operation cannot be "
                    "called: the spec declares only a relative server url"
                ),
                "operation_url": url,
                "fix": (
                    "recompile with an explicit base, e.g. "
                    "specpack compile <spec> -o <out> --base-url https://api.example.com"
                ),
            }
    headers = {"Accept": "application/json", "User-Agent": f"specpack/{VERSION}"}
    q0 = dict(query or {})

    # Caller-supplied header parameters. `describe` already advertises them
    # (`Api-Key`, required) but there was no slot to send one: measured in cycle
    # 39, the call reached the server with the required header absent and
    # answered 200. Two rules, both deliberate:
    #   * only names the spec itself declares as `in: header` are accepted, so
    #     this cannot be used to smuggle arbitrary headers (Host, Cookie,
    #     X-Forwarded-For) past the spec;
    #   * the declared casing is used even if the caller typed another case,
    #     because HTTP header names are case-insensitive but the spec's spelling
    #     is what the API documents.
    declared_header = {}
    for p in rec.get("params") or []:
        if p.get("in") == "header" and p.get("name"):
            declared_header[p["name"].lower()] = p["name"]
    sent_headers = {}
    unknown_headers = []
    for k, v in (caller_headers or {}).items():
        if v is None:
            continue
        name = declared_header.get(str(k).lower())
        if name is None:
            unknown_headers.append(str(k))
            continue
        sent_headers[name] = _scalar(v)
    if unknown_headers:
        # Refusing is the point: silently dropping a header the caller believed
        # it sent is the defect this closes. The message names the real ones.
        return {
            "error": (f"this operation declares no header parameter named "
                      f"{', '.join(sorted(unknown_headers))}"),
            "declared_headers": [p["name"] for p in rec.get("params") or []
                                 if p.get("in") == "header"],
            "fix": "pass only header names that specpack_describe lists with in=header",
        }
    missing_headers = [p["name"] for p in rec.get("params") or []
                       if p.get("in") == "header" and p.get("required")
                       and p["name"] not in sent_headers]
    headers.update(sent_headers)

    auth_err = _apply_auth(headers, q0, rec, index.manifest)
    if auth_err:
        return auth_err
    # A required header the caller did not supply means the request cannot be
    # the one the spec documents. Say so before spending a round trip: the API
    # would answer 401/403 and the caller would blame its credential.
    if missing_headers:
        return {
            "error": (f"missing required header parameter(s): "
                      f"{', '.join(missing_headers)}"),
            "declared_headers": [p["name"] for p in rec.get("params") or []
                                 if p.get("in") == "header"],
            "hint": "pass them in the `headers` argument of specpack_call",
        }

    data = None
    warn = ""
    query_encoding = [""]
    if body is not None and rec["m"] not in ("GET", "HEAD"):
        data, ctype, warn = _encode_body(body, (rec.get("body") or {}).get("content_type"))
        headers["Content-Type"] = ctype

    def _attempt(q):
        """One HTTP attempt. Returns (final_url, result_dict).

        Reads one byte past the cap so an oversized body is *detected* rather
        than silently cut, then drains the stream to learn its true size —
        Content-Length was absent on the responses that motivated cycle 17, so
        `>200000` was all the caller could be told.
        """
        u = url
        if q:
            qs, note = _encode_query(q, index.query_styles.get(rec["id"]))
            query_encoding[0] = note
            u += ("&" if "?" in u else "?") + qs
        req = urllib.request.Request(u, data=data, headers=headers, method=rec["m"])
        # An explicit opener so no cross-origin redirect can carry the credential
        # to a host the spec never named (see _NoCrossOriginCredential).
        opener = urllib.request.build_opener(_NoCrossOriginCredential())
        try:
            with opener.open(req, timeout=CALL_TIMEOUT) as r:
                status = r.status
                declared = r.headers.get("Content-Length")
                try:
                    ctype_hdr = r.headers.get("Content-Type") or ""
                except Exception:  # noqa: BLE001
                    ctype_hdr = ""
                # Look before reading everything: a binary answer must not be
                # judged by the size cap that exists for JSON. Cycle 48 asked
                # this question only AFTER `over` had already returned, so a
                # 300 KB PDF was never recognised as a file at all.
                first = r.read(HEAD_PROBE)
                if _is_binary_response(ctype_hdr, first):
                    buffered = first
                    while len(buffered) <= B64_MAX:
                        more = r.read(min(SAVE_CHUNK, B64_MAX + 1 - len(buffered)))
                        if not more:
                            break
                        buffered += more
                    if len(buffered) > B64_MAX:
                        # Too big for a JSON-RPC string: stream the rest to a
                        # file rather than handing back a size and a hash with
                        # no way to obtain the bytes.
                        saved = _save_binary_response(r, buffered, ctype_hdr,
                                                      rec["id"], u, status)
                        return u, {"saved_binary": saved, "content_type": ctype_hdr,
                                   "over": False, "total": saved.get("bytes") or 0,
                                   "out": {"status": status, "url": u},
                                   "raw": "", "raw_bytes": b"", "parsed": None,
                                   "short": 0, "declared": declared}
                    raw_b = buffered
                else:
                    raw_b = first + r.read(MAX_BODY + 1 - len(first))
                total = _drain_size(r, len(raw_b)) if len(raw_b) > MAX_BODY else len(raw_b)
        except urllib.error.HTTPError as e:
            raw_b = e.read(MAX_BODY + 1)
            status = e.code
            declared = e.headers.get("Content-Length") if e.headers else None
            retry_after = e.headers.get("Retry-After") if e.headers else None
            total = len(raw_b)
            if len(raw_b) > MAX_BODY:
                raw_b = raw_b[:MAX_BODY]
            if status in RETRY_STATUSES:
                # Keep the body (the API may explain itself) but mark the
                # attempt so the caller can decide to come back.
                raw = raw_b.decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw)
                    parse_error = None
                except json.JSONDecodeError as ex:
                    parsed = None
                    parse_error = f"{ex.msg} at char {ex.pos}"
                return u, {"over": len(raw_b) > MAX_BODY, "total": total,
                           "declared": declared, "raw": raw, "parsed": parsed,
                           "parse_error": parse_error,
                           "out": {"status": status, "url": u},
                           "retryable": True, "retry_after": retry_after}
        except CrossOriginRedirectRefused as e:
            # Refused on purpose: the request did NOT go to the foreign host.
            return u, {
                "error": (f"the API answered with a redirect to a different host "
                          f"({e.to_url}); refusing to follow it, because that would "
                          f"send the credential to a host the spec does not name"),
                "url": u,
                "redirected_to": e.to_url,
                "fix": ("call the operation on its documented host, or compile the index "
                        "with --base-url pointing at the real API host"),
            }
        except Exception as e:  # noqa: BLE001
            return u, {"transport_failed": True, "exc": e, "url": u}

        over = len(raw_b) > MAX_BODY
        if over:
            raw_b = raw_b[:MAX_BODY]
        raw = raw_b.decode("utf-8", "replace")
        # The response's own media type, kept so a binary answer (a PDF, an
        # image, an archive) can be described as bytes instead of being handed
        # back as mojibake. Before this, `GET /v1/quotes/{q}/pdf` and
        # `upload-release-asset` sent their bytes through
        # `decode("utf-8", "replace")`, so the caller got `%PDF-1.4\n%????` with
        # the note "response is not valid JSON" — true, useless, and impossible
        # to save as a file.
        resp_ct = ""
        try:
            resp_ct = r.headers.get("Content-Type") or ""
        except Exception:  # noqa: BLE001
            resp_ct = ""

        out = {"status": status, "url": u}
        # A declared length that never arrived means the connection ended early.
        # Measured on a server that promised 1000 bytes and sent 10: the short
        # body came back as `truncated: false`, i.e. a fragment presented as the
        # whole answer — the cycle-17 defect, reached by a different route.
        short = 0
        if not over and declared:
            try:
                short = int(str(declared).strip()) - len(raw_b)
            except (TypeError, ValueError):
                short = 0
            if short > 0:
                out["truncated"] = True
                out["response_bytes"] = len(raw_b)
                out["expected_bytes"] = int(str(declared).strip())
        try:
            parsed = json.loads(raw)
            parse_error = None
        except json.JSONDecodeError as e:
            parsed = None
            parse_error = f"{e.msg} at char {e.pos}"
        return u, {"over": over, "total": total, "declared": declared, "raw": raw,
                   "raw_bytes": raw_b, "content_type": resp_ct,
                   "parsed": parsed, "parse_error": parse_error, "out": out,
                   "short": short}

    def _sleep_for(res, n):
        """How long to wait before attempt n+1. `Retry-After` is honoured, but
        bounded: an API asking for an hour must not turn a tool call into one."""
        ra = res.get("retry_after")
        if ra is not None:
            try:
                wait = float(str(ra).strip())
                return min(max(wait, 0.0), RETRY_AFTER_CAP)
            except (TypeError, ValueError):
                pass  # an HTTP-date is legal; ignored rather than misparsed
        return RETRY_BACKOFF * (2 ** n) if RETRY_BACKOFF else 0.0

    def _send(q):
        """One request with the bounded retry policy applied.

        Returns (final_url, result_dict). A result carrying `transport_failed`
        is a failure this module could not turn into an answer; everything else
        is shaped like a response. Repeating a request is only done when it
        cannot duplicate an effect: a 429/502/503/504 on any method (the server
        says it did not act), or a connection error on an idempotent method. A
        non-idempotent call that timed out is NOT replayed — it may already have
        been applied — so the caller is told the outcome is unknown.
        """
        res = None
        attempts = []
        for n in range(RETRY_ATTEMPTS + 1):
            _, res = _attempt(q)
            attempts.append(res.get("out", {}).get("status") or "transport")
            if res.get("error"):
                return res  # refused on purpose (redirect guard, bad path)
            if not res.get("transport_failed") and not res.get("retryable"):
                break
            if n >= RETRY_ATTEMPTS:
                break
            if res.get("transport_failed") and rec["m"] not in IDEMPOTENT:
                break
            time.sleep(_sleep_for(res, n))
        if len(attempts) > 1 and isinstance(res.get("out"), dict):
            res["out"]["attempts"] = attempts
            if res.get("retryable"):
                # The API is telling us to come back later. Say how many times
                # we already did, and name Retry-After when it was given —
                # before this the body arrived with no hint that it had been
                # asked three times already.
                wait = _sleep_for(res, 0)
                res["out"]["retried"] = True
                res["out"]["hint"] = (
                    f"the API answered {res['out'].get('status')} on "
                    f"{len(attempts)} attempt(s); it is asking for a later retry"
                    + (f" (it asked to wait {res.get('retry_after')}s)"
                       if res.get("retry_after") else "")
                    + (f", so come back in about {wait:.1f}s or narrow the request"
                       if wait else "")
                )
        if res.get("transport_failed"):
            # Name what happened in words a reader can act on, not an exception
            # repr. A bare `TimeoutError('timed out')` never said *how long* it
            # waited, and gave no way to tell a slow API from a dead one.
            exc = res.pop("exc")
            reason, status = _classify_transport(exc)
            busy = len(attempts) > 1
            out = {
                "error": (f"request failed after {len(attempts)} attempt(s): {reason}"
                          + (" (the server kept asking us to come back)"
                             if busy and status == "retryable_status" else "")),
                "url": res["url"],
                "attempts": attempts,
                "fix": _transport_fix(status, rec["m"]),
            }
            if status == "timeout" and rec["m"] not in IDEMPOTENT:
                out["outcome_unknown"] = True
                out["note"] = (
                    f"the request did not finish within {CALL_TIMEOUT:g}s and a "
                    f"{rec['m']} may already have been applied, so it was NOT "
                    "retried: check the resource before sending it again"
                )
            return out
        return res

    # ------------------------------------------------ bounded auto-pagination
    # Cycle 17 made an oversize body *report* itself. Reporting was not enough:
    # a real `list_commits` with per_page=100 is 432 KB, so every list call an
    # agent made came back with zero usable items. Here the same request is
    # retried with a smaller page — only using a page-size parameter the spec
    # itself declares, and only a bounded number of times.
    q = dict(q0)
    size_name, size_spec = _paging_param(rec, PAGE_SIZE_NAMES)
    tried = []
    res = None
    for attempt in range(PAGE_RETRIES + 1):
        res = _send(q)
        if "over" not in res:
            return res  # transport error, already shaped
        if not res["over"]:
            break
        if not size_name:
            break
        current = q.get(size_name)
        if current is None:
            current = size_spec.get("default") if isinstance(size_spec, dict) else None
        if isinstance(current, str) and current.isdigit():
            current = int(current)
        smaller = [n for n in PAGE_SIZE_PLAN
                   if not isinstance(current, (int, float)) or n < current]
        if not smaller:
            break
        q[size_name] = smaller[0]
        tried.append(smaller[0])

    out = dict(res["out"])
    if query_encoding[0]:
        # Some query value could not be expressed in the shape the spec's
        # default style describes. Say it on every path out, for the same reason
        # body_encoding is reported: a caller who is not told reads the API's
        # rejection as its own mistake.
        out["query_encoding"] = {
            "sent_as": "form/explode (k[sub]=v for objects)",
            "note": query_encoding[0],
        }
    if warn:
        # The body was not sent in the shape the operation declares. Say so on
        # every path out, including the truncated one: a caller who is not told
        # reads an API-side validation error as "my arguments were wrong".
        out["body_encoding"] = {"declared": (rec.get("body") or {}).get("content_type"),
                               "sent_as": headers["Content-Type"], "note": warn}

    # An index built before cycle 48 has no table at all: `getattr` keeps that
    # case working rather than assuming every caller of perform_call is an Index
    # (several tests pass a one-field stub, and that is a fair thing to pass).
    bdir = (getattr(index, "binary_ops", None) or {}).get(rec["id"]) or ""
    if bdir in ("in", "both") and "in" not in str(out.get("binary_sent") or ""):
        # Paid only by the four operations that carry bytes. Before this, the
        # caller could not know a payload needed marking: a file upload went out
        # as a JSON string under a JSON Content-Type and the API's rejection
        # looked like the caller's mistake.
        out["binary_body_expected"] = (
            "this operation sends a file; mark the payload as "
            "{\"$base64\": \"...\", \"filename\": \"x.bin\"}"
            + (" (a bare string is sent as its bytes on an octet-stream operation)"
               if (rec.get("body") or {}).get("content_type", "").split(";")[0]
               .strip().lower() == "application/octet-stream" else ""))
    if bdir in ("out", "both"):
        out["binary_response_expected"] = (
            "this operation returns a file: a successful answer comes back as "
            "`binary` with base64, byte count and sha256 "
            "(a file over the inline cap is written to disk and `binary.path` names it)")

    if res.get("saved_binary"):
        # The answer was a file too large to carry in a JSON-RPC string, so it
        # was streamed to disk while it arrived. This branch is deliberately
        # BEFORE the `over` cap: that cap exists for JSON bodies that are too
        # big to be useful, and applying it to a file is what made every large
        # download unsaveable.
        out["binary"] = res["saved_binary"]
        if not out["binary"].get("saved"):
            out["note"] = ("the answer was binary and exceeded the inline cap; it "
                           "was not saved — see binary.note for why")
        return out

    if res["over"]:
        # Never hand back a partial object as if it were the body.
        total = res["total"]
        out["truncated"] = True
        out["response_bytes"] = int(total)
        out["body_preview"] = res["raw"][:2000]
        if tried:
            out["paged_attempts"] = tried
        out["hint"] = (
            f"response is {total:,} bytes, over the {MAX_BODY:,}-byte read cap, so no "
            f"body is returned. Nothing usable came back from a smaller page either: "
            + _paging_advice(rec, q)
        )
        return out

    if res["parsed"] is None:
        # A binary answer (a PDF, an image, an archive) is NOT a malformed
        # response, and handing back `decode("utf-8", "replace")` of it is worse
        # than useless: the caller cannot tell a corrupt file from a corrupt
        # transport, and cannot save what it received. `GET /v1/quotes/{q}/pdf`
        # and the octet-stream download became reachable in cycle 47 and still
        # came back as `%PDF-1.4\n%????` with "response is not valid JSON".
        body_bytes = res.get("raw_bytes") or b""
        binary_ct = _is_binary_response(res.get("content_type"), body_bytes[:HEAD_PROBE])
        if binary_ct:
            sha = hashlib.sha256(body_bytes).hexdigest()
            out["binary"] = {
                "content_type": res.get("content_type") or "application/octet-stream",
                "bytes": len(body_bytes),
                "sha256": sha,
            }
            if len(body_bytes) <= B64_MAX:
                out["binary"]["base64"] = base64.b64encode(body_bytes).decode()
            else:  # unreachable from _attempt, kept for callers passing raw bytes
                out["binary"]["note"] = (
                    f"{len(body_bytes):,} bytes is over the {B64_MAX:,}-byte inline cap")
            return out
        out["body_preview"] = res["raw"][:4000]
        out["truncated"] = bool(res.get("short")) or len(res["raw"]) > 4000
        if res.get("parse_error"):
            out["note"] = (f"response is not valid JSON ({res['parse_error']}); "
                           "body_preview is raw text")
        if res.get("short"):
            out["note"] = (f"the response ended {res['short']:,} bytes before its "
                           f"declared Content-Length, so it is incomplete: "
                           + (out.get("note") or "body_preview is what arrived"))
        return out

    out["body"] = res["parsed"]
    if tried:
        # A page was served, not the whole collection. Say so, and say how to
        # reach the rest — this is paid only in the situation that needs it.
        out["paging"] = {
            "param": size_name,
            "value": q.get(size_name),
            "requested_was_too_large": True,
            "note": ("the requested page was over the read cap, so this is a smaller "
                     "page, not the whole collection: " + _paging_advice(rec, q)),
        }
    return out


# ------------------------------------------------------------------ rpc
def _encode_query(q, styles=None):
    """Turn the caller's query mapping into a request query string.

    Before this, every value went through
    `urllib.parse.urlencode(q, doseq=True)`. That is exactly right for scalars
    and for a list of scalars, and silently wrong for anything else: `doseq`
    iterates a dict too, so `{"filter": {"status": "active", "kind": "x"}}`
    became `filter=status&filter=kind` — the **values gone**, the parameter
    present, and the API answering 200. Measured on the wire against a local
    server that records the request line:

        passed {"expand": ["customer", "invoice"]}  ->  expand=customer&expand=invoice
        passed {"filter": {"status": "active", ...}} ->  filter=status&filter=kind

    Cycle 40 asked the next question about that first line, which looked fine.
    It is not fine everywhere: repeated bare keys are the OpenAPI default
    (style=form, explode=true) and Rack-style parsers — Stripe's stack — keep
    only the LAST one for a parameter the document declares as a scalar, and
    their own docs send `expand[]=customer` instead. Measured against a server
    parsing exactly as Rack does:

        ours        expand=customer&expand=invoice -> server got 'invoice'   (1 of 2)
        documented  expand[]=customer&expand[]=invoice -> ['customer','invoice']

    So `styles` carries what the spec itself declared for this operation
    (`{"expand": "bracket"}`, from the index's query_styles.json), and only the
    parameters listed there change shape. Everything else keeps the documented
    default:

      * scalar            -> key=value
      * list of scalars   -> key=a&key=b            (or the declared encoding)
      * mapping           -> key[sub]=value, nested as a[b][c]=value
      * None              -> omitted entirely (it means "not supplied")
      * nested list       -> same bracket path, repeated (`tag=a&tag=b`)

    Anything that cannot be expressed is reported in the `query_encoding` note
    rather than being dropped in silence, because a parameter that disappears
    looks exactly like one the API never wanted.
    """
    styles = styles or {}
    pairs = []
    unrepresentable = []
    encoded = {}

    def walk(prefix, value):
        if value is None:
            return
        if isinstance(value, dict):
            for k, v in value.items():
                walk(f"{prefix}[{k}]", v)
            return
        if isinstance(value, (list, tuple, set)):
            for v in value:
                walk(prefix, _scalar(v) if not isinstance(v, (dict, list, tuple, set))
                     else v)
            return
        pairs.append((prefix, _scalar(value)))

    def joined(values, sep):
        """ONE key carrying every value, as csv/ssv/tsv/pipes require.

        A value that itself contains the separator is reported instead of being
        sent ambiguously: `a,b` in a csv list is indistinguishable from two
        items, and an API reading it that way is not wrong.
        """
        flat = [_scalar(v) for v in values]
        if any(isinstance(v, (dict, list, tuple, set)) for v in values):
            return None
        if any(sep in str(v) for v in flat):
            return None
        return sep.join(str(v) for v in flat)

    for k, v in q.items():
        if v is None:
            continue
        if isinstance(v, (dict, list, tuple)) and not v:
            # An empty container says "nothing here"; sending `key=` would say
            # "the empty string", which some APIs reject and others store.
            continue
        if isinstance(v, dict):
            unrepresentable.append(k)
        walk(str(k), v)

        enc = styles.get(str(k))
        if not enc or not isinstance(v, (list, tuple)) or not v:
            continue
        # Replace the pairs `walk` just produced for this key with the declared
        # shape. Done after walk so the object case keeps its bracket path.
        if enc in ("csv", "ssv", "tsv", "pipes"):
            sep = {"csv": ",", "ssv": " ", "tsv": "\t", "pipes": "|"}[enc]
            joined_val = joined(v, sep)
            if joined_val is None:
                encoded[k] = (f"values of {k!r} could not be joined with {sep!r} "
                              f"because one of them contains it; sent as repeated keys")
                continue
            pairs[:] = [p for p in pairs if p[0] != str(k)]
            pairs.append((str(k), joined_val))
            encoded[k] = enc
        elif enc in ("bracket", "repeat"):
            # bracket: k[]=a&k[]=b (Rack nests it into a list)
            # repeat:  k=a&k=b — same bytes as the default, but recorded so the
            #          note can say the declaration was honoured rather than
            #          assumed.
            if enc == "bracket":
                pairs[:] = [(p[0], p[1]) if p[0] != str(k) else (f"{k}[]", p[1])
                            for p in pairs]
            encoded[k] = enc

    qs = urllib.parse.urlencode(pairs, doseq=True)
    note = ""
    if unrepresentable:
        note = (
            "object-valued query parameter(s) "
            + ", ".join(sorted(unrepresentable))
            + " were sent as bracketed keys (k[sub]=v), the OpenAPI default for "
            "style=form&explode=true. If this API documents another style "
            "(deepObject, pipeDelimited), the value may be misread by it"
        )
    if encoded:
        said = ", ".join(f"{k} as {v}" for k, v in sorted(encoded.items()))
        note = (note + "; " if note else "") + (
            "the spec declares a non-default encoding for " + said +
            ", so that is what was sent (a list sent the default way arrives at "
            "a Rack-style API as its LAST element only)")
    return qs, note


def _scalar(v):
    """JSON-compatible scalars as the text an API expects.

    Python's `str(True)` is "True"; JSON and every OpenAPI API mean "true".
    `urlencode` would happily send the Python spelling.
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


B64_KEY = "$base64"   # an explicit marker: "this value is raw bytes, not text"
B64_MAX = 65_536      # bytes inlined as base64 in a response before it is refused


def _as_bytes(v):
    """Bytes for a value the caller explicitly marked as binary.

    A JSON-RPC argument cannot carry raw bytes, so a binary payload is written
    as `{"$base64": "...", "filename": "...", "content_type": "..."}`. Only the
    marker is unwrapped; a plain string is NEVER silently base64-decoded, since
    that would corrupt every real text field that happens to look like base64.
    """
    if not isinstance(v, dict) or B64_KEY not in v:
        return None
    try:
        return base64.b64decode(str(v[B64_KEY]), validate=True)
    except (ValueError, TypeError):
        return None  # binascii.Error is a ValueError subclass


def _content_type_of(v, default="application/octet-stream"):
    ct = (v.get("content_type") if isinstance(v, dict) else None) or ""
    if ct:
        return ct
    fn = v.get("filename") if isinstance(v, dict) else None
    if fn:
        guessed = mimetypes.guess_type(str(fn))[0]
        if guessed:
            return guessed
    return default


def _multipart_body(fields):
    """A real multipart/form-data body: boundary, parts, and file bodies.

    Before this, a multipart operation received `json.dumps(body)` labelled
    `application/json` plus a note. Measured on the wire, Stripe's
    `POST /v1/files` — the only way to upload a file to Stripe, and one of the
    three operations whose own host cycle 47 fixed — got

        b'{"purpose": "receipt", "file": "BINARY-PAYLOAD"}'

    A multipart parser sees no boundary and no parts, so the upload carries
    nothing and any 4xx it returns describes a request the caller never made.

    A field whose value carries the `$base64` marker becomes a file part with
    the declared (or guessed) media type; every other value becomes a plain
    text part. Arrays repeat the field name, which is what a form parser reads
    as a list.
    """
    items = []
    for k, v in (fields.items() if isinstance(fields, dict) else []):
        if v is None:
            continue
        for one in (v if isinstance(v, list) else [v]):
            if one is None:
                continue
            raw = _as_bytes(one)
            if raw is None:
                items.append((str(k), None, None, str(_scalar(one)).encode()))
            else:
                items.append((str(k), str(one.get("filename") or k),
                              _content_type_of(one), raw))
    has_file = any(fn is not None for _, fn, _, _ in items)
    boundary = "----specpack0b5f2e7c4a19"
    while any(boundary.encode() in raw for _, _, _, raw in items):
        boundary += "x"  # never let the data contain the delimiter
    out = bytearray()
    for name, fn, ctype, raw in items:
        out += f"--{boundary}\r\n".encode()
        if fn is None:
            out += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        else:
            out += (f'Content-Disposition: form-data; name="{name}"; '
                    f'filename="{fn}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
        out += raw + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    note = "" if has_file else (
        "no field was marked as a file, so this multipart body carries only text "
        "parts; a file part is {\"$base64\": \"...\", \"filename\": \"x.bin\"}")
    return bytes(out), f"multipart/form-data; boundary={boundary}", note


def _encode_body(body, declared_ct):
    """Encode a request body in the shape the operation declares.

    Before this, every body went out as `json.dumps(...)` and the Content-Type
    header was copied from the spec verbatim. So an endpoint declaring
    `application/x-www-form-urlencoded` — 611 real operations, and Stripe
    declares it on the very spec the benchmarks rest on — received a JSON
    document labelled as a form. Measured on the wire against a local server:
    the bytes were `b'{"amount": 500}'` with `Content-Type:
    application/x-www-form-urlencoded`. A form parser sees one key named
    `{"amount": 500}` and no value, so the call "succeeds" (HTTP 200 from the
    stub) while the API has been handed nothing it can read.

    Returns (bytes, content_type, note). `note` is non-empty only when the
    declared type cannot be produced from this body, so the caller is told
    instead of being quietly sent the wrong bytes.
    """
    ct = (declared_ct or "application/json").strip()
    bare = ct.split(";")[0].strip().lower()

    if bare in ("application/json", "text/json") or bare.endswith("+json"):
        return json.dumps(body).encode(), ct, ""

    if bare == "application/x-www-form-urlencoded":
        # Nested objects/arrays are not representable in a form without a
        # convention of its own, so they are JSON-encoded into the field rather
        # than silently dropped or flattened into "a.b" keys — the API's own
        # schema decides what it wants, and inventing a flattening convention
        # would be a guess.
        pairs = []
        for k, v in body.items() if isinstance(body, dict) else []:
            if v is None:
                continue
            if isinstance(v, (dict, list)):
                pairs.append((str(k), json.dumps(v)))
            elif isinstance(v, bool):
                pairs.append((str(k), "true" if v else "false"))
            else:
                pairs.append((str(k), str(v)))
        return (urllib.parse.urlencode(pairs).encode(), ct, "")

    if bare.startswith("text/"):
        if isinstance(body, str):
            return body.encode(), ct, ""
        return json.dumps(body).encode(), ct, ""

    if bare == "multipart/form-data":
        raw, ctype, note = _multipart_body(body)
        return raw, ctype, note

    if bare == "application/octet-stream":
        # The body IS the file. A bare string is taken as its bytes rather than
        # JSON-quoted, because a binary upload has no other representation this
        # tool can express; the marked form `{"$base64": ...}` also works and is
        # what a caller with a real file should use.
        raw = _as_bytes(body)
        if raw is None and isinstance(body, str):
            raw = body.encode()
        if raw is None:
            return (json.dumps(body).encode(), "application/json",
                    f"the operation declares {bare}, but this body is a JSON "
                    f"object: mark the payload as {{\"$base64\": \"...\"}} to send "
                    f"raw bytes")
        return raw, ct, ""

    # A wildcard, or anything else: no honest encoder exists for a JSON object
    # here, so send JSON (the only thing the caller can express through this
    # tool) and say so.
    note = ""
    if bare != "*/*":
        note = (f"the operation declares {bare}, but specpack_call only encodes "
                f"JSON, form, multipart and octet-stream bodies, so this body was "
                f"sent as JSON")
    return json.dumps(body).encode(), "application/json", note


def _missing_required(name, args):
    """The required argument names a tool call did not supply, joined for a message.

    Derived from the same TOOLS schema the client reads, so the server cannot
    accept a call that `tools/list` says is invalid. Returns "" when the call is
    well formed — the common path costs one dict lookup per required field.
    """
    for tool in TOOLS:
        if tool["name"] == name:
            req = tool["inputSchema"].get("required") or []
            missing = [r for r in req if r not in args or args.get(r) in (None, "")]
            return ", ".join(missing)
    return ""


def handle(index: Index, req):
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "specpack", "version": VERSION},
                "instructions": (
                    f"SpecPack index for {index.manifest.get('title')} "
                    f"({index.manifest.get('operation_count')} operations). "
                    "Use specpack_search to find operations, specpack_describe for the "
                    "full contract, specpack_call to execute. Do not guess endpoint names."
                ),
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        a = params.get("arguments") or {}
        # A client that omits a required argument must be told so. Before this,
        # `specpack_search` with no query ran with query="" and returned
        # {"total_matches": 0, ..., "hint": "retry with a word from ..."} — which
        # reads as "your words matched nothing" when the truth was "you sent no
        # words". An agent would follow the hint and burn turns on a request that
        # could never succeed. MCP spells an invalid argument as -32602.
        missing = _missing_required(name, a)
        if missing:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32602,
                              "message": f"invalid arguments for {name}: {missing}"}}
        try:
            if name == "specpack_search":
                res = index.search(
                    a.get("query", ""), a.get("tag"), a.get("method"),
                    min(int(a.get("limit", 12)), 50), int(a.get("offset", 0)),
                )
            elif name == "specpack_describe":
                res = index.describe(a.get("id", ""))
            elif name == "specpack_call":
                res = perform_call(index, a.get("id", ""), a.get("path_params"),
                                   a.get("query"), a.get("body"), a.get("headers"))
            else:
                return {"jsonrpc": "2.0", "id": rid,
                        "error": {"code": -32602, "message": f"unknown tool {name}"}}
        except Exception as e:  # noqa: BLE001
            res = {"error": repr(e)}
        result = {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}]}
        # MCP carries "this call failed" in isError, not in the text. Without it a
        # refused specpack_call (calls disabled, missing path param, unknown id)
        # reached the client as a *successful* tool result, and the model had to
        # parse prose to notice. Every error path in this server returns a
        # top-level {"error": ...} object, so that is the signal.
        if isinstance(res, dict) and "error" in res:
            result["isError"] = True
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": -32601, "message": f"method not found: {method}"}}


class _Dispatcher:
    """Answer tool calls off the read loop, write each one the moment it is ready.

    Cycle 35 measured the cost of answering serially: while one `specpack_call`
    was in flight the server could answer nothing else, so a 10 s API call made
    `search` and `describe` unavailable for the whole 10 s. A client multiplexes
    on one pipe; it does not expect the pipe to freeze.

    Design constraints, each one deliberate:
      * **Cheap methods are answered inline** (`initialize`, `tools/list`,
        `ping`, notifications), so handshake latency is unchanged.
      * **Long operations get a worker**, bounded by `SPECPACK_MAX_INFLIGHT`.
        Past the cap the read loop handles the request itself — backpressure
        instead of unbounded threads on a 4 GB box.
      * **Responses are written as soon as they are ready, not in request
        order.** JSON-RPC carries the id, and MCP stdio clients match replies by
        it; holding a ready answer behind a slow call is exactly the defect this
        fixes. The first version of this class preserved order and re-measured
        as still blocked — the ordering was the bottleneck, not the threads.
      * **Nothing is dropped on exit**: when stdin closes, `join()` waits for
        in-flight work, so a client that writes a batch and closes the pipe
        (`communicate`) still receives every answer.
    """

    def __init__(self, index, out=None, max_inflight=None):
        self.index = index
        self.out = out if out is not None else sys.stdout
        self.max_inflight = max_inflight or MAX_INFLIGHT
        self._write_lock = threading.Lock()
        self._threads = []
        self._mutex = threading.Lock()

    def emit(self, resp):
        """Write one response immediately. `None` (a notification) writes nothing."""
        if resp is None:
            return
        line = json.dumps(resp, ensure_ascii=False) + "\n"
        with self._write_lock:
            self.out.write(line)
            self.out.flush()

    def run_async(self, r):
        t = threading.Thread(target=self._work, args=(r,), daemon=True)
        with self._mutex:
            self._threads.append(t)
        t.start()
        return t

    def _work(self, r):
        try:
            resp = handle(self.index, r)
        except Exception as exc:  # noqa: BLE001 — a worker must never die silently
            rid = r.get("id") if isinstance(r, dict) else None
            resp = {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32603, "message": f"internal error: {exc!r}"}}
        try:
            self.emit(resp)
        except (BrokenPipeError, ValueError):
            pass          # the client went away; nothing to do about it

    def join(self):
        with self._mutex:
            threads = list(self._threads)
        for t in threads:
            t.join(_JOIN_TIMEOUT)

    def inflight(self):
        with self._mutex:
            return sum(1 for t in self._threads if t.is_alive())
# Bounded concurrency: a client may send many requests before reading answers,
# but the box has ~4 GB and each call holds a socket. Backpressure beats growth.
MAX_INFLIGHT = _envnum("SPECPACK_MAX_INFLIGHT", 8)
_JOIN_TIMEOUT = 120.0
# Methods cheap enough to answer on the read loop. Everything else goes to a
# worker, so no client ever loses search/describe to a slow HTTP call.
INLINE_METHODS = ("initialize", "tools/list", "ping",
                  "notifications/initialized", "notifications/cancelled")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(USAGE, end="", file=sys.stderr)
        return 2
    try:
        index = Index(argv[0])
    except IndexLoadError as exc:
        # One sentence, never a traceback: this text is all a user sees in the
        # MCP client's log when the server refuses to start.
        print(f"specpack: {exc}", file=sys.stderr)
        return 1
    disp = _Dispatcher(index)
    stdin = sys.stdin
    while True:
        line = stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        batch = req if isinstance(req, list) else [req]
        for r in batch:
            if not isinstance(r, dict):
                continue
            if (r.get("method") in INLINE_METHODS
                    or disp.inflight() >= disp.max_inflight):
                # Cheap answers and backpressure stay on the read loop.
                disp.emit(handle(index, r))
            else:
                disp.run_async(r)
    disp.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
