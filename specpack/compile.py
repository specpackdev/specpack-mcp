#!/usr/bin/env python3
"""SpecPack compiler: OpenAPI -> compact operation index.

Design constraints this must satisfy (from EVIDENCE.md):
  * Must process large specs on a 3.8 GB box without OOM.
  * Must not depend on npm/node or TypeScript codegen.
  * Output must let an agent discover operations *without* loading all of them:
    an index of compact records, searchable, with details fetched on demand.

The compiled index is a JSONL file (one operation per line) plus a small
manifest. JSONL is chosen deliberately: it can be streamed, grep'd, and indexed
without ever holding the whole thing in memory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse

from ._locks import LockTimeout, lock_dir
from .specload import SpecLoadError, fetched_sha256, final_url, is_url, load_spec, read_document


def _same_origin(a, b):
    """True when two addresses share scheme, host and port.

    Used only to decide whether a `$ref` found inside a spec fetched over the
    network may be fetched too. A spec is trusted to name its own files; it is
    not trusted to make this machine call a third-party host.
    """
    try:
        ua, ub = urllib.parse.urlsplit(a), urllib.parse.urlsplit(b)
    except ValueError:
        return False
    return (ua.scheme, ua.netloc) == (ub.scheme, ub.netloc) and bool(ua.netloc)


class LockBusy(Exception):
    """Another build holds the output directory and did not finish in time.

    Raised instead of publishing into a directory someone else is publishing
    into. Distinct from every other error here: the spec was fine, the index was
    built, and it was thrown away on purpose — because the alternative measured
    (probe55b) is four individually-valid files from two different documents.
    """


class SpecEmptyError(Exception):
    """The spec parsed, but no operation in it could be reached.

    Distinct from SpecLoadError (the file could not be read or was not an
    OpenAPI document): here the document is fine and the *operations* are
    missing, which almost always means an external `$ref` this build could not
    follow. Writing an empty index and exiting 0 would hand the user a server
    that answers nothing, with nothing to read.
    """


# ---------------------------------------------------------------- ref resolution
def resolve_pointer(doc, ref, _depth=0):
    """Resolve a local JSON pointer like '#/components/schemas/Foo'."""
    if not isinstance(ref, str) or not ref.startswith("#/") or _depth > 8:
        return None
    node = doc
    for raw in ref[2:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return None
    return node


class Spec:
    """A spec document plus every file it pulls in through external `$ref`.

    OpenAPI is routinely published split across files — `paths/pets.yaml`,
    `components/schemas.yaml` — and a compiler that follows only `#/...`
    pointers reads such a spec as having *no operations at all*, then exits 0
    with an empty index. That is the worst failure shape available: the user
    gets a green command and a server that can find nothing.

    Each file is loaded once and cached, and a ref is resolved against the
    document that *wrote* it — which is what the spec means when the same
    `#/Pet` name exists in two different files.

    Contexts are `(document, absolute_path)` pairs, threaded through every
    deref, so nested refs keep their own base directory.
    """

    MAX_DEPTH = 8
    MAX_REPORTED_MISSES = 20

    def __init__(self, doc, path):
        self.root = doc
        self.root_remote = is_url(path)
        self.root_path = path if self.root_remote else os.path.abspath(path)
        self._docs = {self.root_path: doc}
        self.unresolved = []          # [(ref, owning file)] — reported, never silent
        self.refused_remote = []      # [(ref, host)] — cross-origin, never fetched

    @property
    def ctx(self):
        return self.root, self.root_path

    def _document(self, path):
        ap = os.path.abspath(path)
        if ap not in self._docs:
            self._docs[ap] = read_document(ap)
        return ap, self._docs[ap]

    def resolve(self, ref, ctx):
        """Follow one `$ref` from `ctx`. Returns (object, context) or None."""
        doc, here = ctx
        if not isinstance(ref, str) or not ref:
            return None
        if ref.startswith("#"):
            target = resolve_pointer(doc, ref)
            return (target, ctx) if target is not None else None
        file_part, _, frag = ref.partition("#")
        # A remote ref inside a spec that was fetched over the network is
        # resolved the same way the spec means it: relative to the document's
        # own URL. Restricted to the SAME origin, because following a spec must
        # not become "fetch anything the document names" — a hosted spec
        # pointing at a third-party host would otherwise make the user's
        # machine request an arbitrary address.
        if "://" in file_part:
            if not (self.root_remote and _same_origin(self.root_path, file_part)):
                self._refuse_remote(file_part)
                return None
            target_url = file_part
            ap, other = self._remote_document(target_url)
            if frag:
                found = resolve_pointer(other, "#" + frag)
                return (found, (other, ap)) if found is not None else None
            return other, (other, ap)
        if self.root_remote:
            # Relative to the document that WROTE the ref (`here`), not to the
            # root. They are the same for a one-file spec, but a ref target
            # fetched into a subdirectory must resolve its own refs there.
            # Measured (cycle 52): a path item at /sub/item.json referring to
            # `get.json` was fetched as /get.json and 404ed.
            base = here if is_url(here) else self.root_path
            target_url = urllib.parse.urljoin(base, file_part)
            if not _same_origin(self.root_path, target_url):
                self._refuse_remote(target_url)
                return None
            ap, other = self._remote_document(target_url)
            if frag:
                found = resolve_pointer(other, "#" + frag)
                return (found, (other, ap)) if found is not None else None
            return other, (other, ap)
        if not file_part:
            self._miss(ref, here)
            return None
        target_path = os.path.normpath(os.path.join(os.path.dirname(here), file_part))
        try:
            ap, other = self._document(target_path)
        except SpecLoadError:
            self._miss(ref, here)
            return None
        if frag:
            found = resolve_pointer(other, "#" + frag)
            return (found, (other, ap)) if found is not None else None
        return other, (other, ap)

    def _miss(self, ref, here):
        item = (ref, os.path.basename(here))
        if item not in self.unresolved and len(self.unresolved) < self.MAX_REPORTED_MISSES:
            self.unresolved.append(item)

    def _refuse_remote(self, url):
        """Record a remote ref this build declined to fetch, with its host."""
        host = urllib.parse.urlsplit(url).netloc or url
        item = (url, host)
        if item not in self.refused_remote and len(self.refused_remote) < self.MAX_REPORTED_MISSES:
            self.refused_remote.append(item)

    def _remote_document(self, url):
        """Load (and cache) a ref target fetched relative to a remote root."""
        if url not in self._docs:
            doc = read_document(url)
            # A ref target may itself be redirected; its own relative refs belong
            # next to wherever it actually came from.
            real = final_url(url)
            self._docs[url] = doc
            if real != url:
                self._docs[real] = doc
                return real, doc
        return url, self._docs[url]

    def deref(self, obj, ctx):
        """Follow a chain of `$ref`s. Returns (object, context)."""
        depth = 0
        while isinstance(obj, dict) and "$ref" in obj and depth < self.MAX_DEPTH:
            nxt = self.resolve(obj["$ref"], ctx)
            if nxt is None:
                return obj, ctx
            obj, ctx = nxt
            depth += 1
        return obj, ctx


# ---------------------------------------------------------------- type summaries
def type_summary(spec, ctx, schema, depth=0):
    """Short, deterministic type string. Bounded by depth and property count."""
    schema, ctx = spec.deref(schema, ctx)
    if not isinstance(schema, dict) or depth > 2:
        return "any"
    if "allOf" in schema:
        parts = [type_summary(spec, ctx, s, depth + 1) for s in schema["allOf"][:4]]
        return "&".join(p for p in parts if p != "any") or "any"
    if "oneOf" in schema or "anyOf" in schema:
        parts = [type_summary(spec, ctx, s, depth + 1) for s in (schema.get("oneOf") or schema.get("anyOf"))[:4]]
        return "|".join(dict.fromkeys(parts)) or "any"
    t = schema.get("type")
    if isinstance(t, list):
        # OpenAPI 3.1 / JSON Schema: `type` may be an array and order carries no
        # meaning, so ["null","string"] and ["string","null"] are the same type.
        # Taking t[0] blindly reported the literal string "null" for the first
        # order — a caller would read a parameter as nullable-only and skip it.
        # Measured on the 96 published 3.1 specs in the apis.guru list: 1153
        # type-as-array nodes, none ordering "null" first, so this is a
        # correctness fix rather than a repair of visible damage.
        non_null = [x for x in t if str(x) != "null"]
        t = str(non_null[0]) if non_null else "null"
    if t == "array":
        return f"{type_summary(spec, ctx, schema.get('items', {}), depth + 1)}[]"
    if t == "object" or "properties" in schema:
        props = schema.get("properties") or {}
        if not props:
            return "object"
        inner = ",".join(
            f"{k}:{type_summary(spec, ctx, v, depth + 1)}" for k, v in list(props.items())[:8]
        )
        suffix = ",+" if len(props) > 8 else ""
        return "{" + inner + suffix + "}"
    if t:
        en = schema.get("enum")
        if isinstance(en, list) and en:
            vals = "|".join(str(v)[:18] for v in en[:5])
            more = "|+" if len(en) > 5 else ""
            return f"{t}~{vals}{more}"
        return t
    return "any"


# ---------------------------------------------------------------- operation scan
# A tuple, not a set: iterating a set of strings varies with PYTHONHASHSEED
# between processes, which made the same spec compile to a different
# operations.jsonl on every run (different hashes, different index order). The
# order below is the canonical HTTP method order and is part of the output
# contract — `specpack compile` must be byte-reproducible for a given spec.
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")


def iter_operations(spec):
    """Yield (method, path, op, shared_params, shared_sec, op_ctx, servers) in canonical order.

    `op_ctx` is the `(document, path)` pair the operation was found in, so its
    own external refs resolve relative to the right file.

    `servers` is whatever the operation itself (or its path item) declares, or
    None when neither does — OpenAPI 3.x lets a single operation live on a
    different host than the document (`servers` at operation level), and this
    is how published specs spell "uploads go somewhere else".
    """
    doc, doc_path = spec.ctx
    paths = doc.get("paths") or {}
    for path, item in paths.items():
        item, item_ctx = spec.deref(item, spec.ctx)
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        # OpenAPI lets `security` sit on the path item as well as the operation,
        # so both levels have to be handed down or an operation that only
        # inherits its auth looks unauthenticated.
        shared_sec = item.get("security")
        item_servers = item.get("servers")
        for method in HTTP_METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            servers = op["servers"] if "servers" in op else item_servers
            yield method.upper(), path, op, shared, shared_sec, item_ctx, servers



def _is_json_media(ct):
    """Is this media type JSON-shaped (either plain or a `+json` suffix)?"""
    ct = (ct or "").split(";")[0].strip().lower()
    return ct in ("application/json", "text/json") or ct.endswith("+json")


_BINARY_TYPES = (
    "application/octet-stream", "application/pdf", "application/zip",
    "application/gzip", "application/x-tar", "application/x-7z-compressed",
    "application/x-rar-compressed", "application/vnd.ms-excel",
    "application/msword", "application/vnd.openxmlformats-officedocument",
    "application/wasm",
)
_BINARY_FAMILIES = ("image/", "audio/", "video/", "font/")


def _is_binary_media(ct):
    """Is this media type a byte stream rather than text or a structured doc?

    Deliberately narrow. GitHub serves `application/vnd.github.diff` and
    `application/vnd.github.patch` with `type: string` and NO `format: binary`:
    those are text, and an earlier version of this function classified them as
    bytes on the strength of the vendor prefix alone. A false positive here
    costs every caller of that operation a wrong warning, so only two signals
    count: an unambiguous binary media type, or the spec's own
    `format: binary` (checked by the caller, which has the schema).
    """
    ct = (ct or "").split(";")[0].strip().lower()
    if not ct:
        return False
    if ct.startswith(_BINARY_FAMILIES):
        return True
    return ct in _BINARY_TYPES


def _schema_has_binary(schema):
    """Does this schema say, in the spec's own words, that the payload is bytes?"""
    if not isinstance(schema, dict):
        return False
    if str(schema.get("format") or "").lower() == "binary":
        return True
    for k in ("items", "additionalProperties"):
        if _schema_has_binary(schema.get(k)):
            return True
    for k in ("properties",):
        for v in (schema.get(k) or {}).values():
            if _schema_has_binary(v):
                return True
    for k in ("oneOf", "anyOf", "allOf"):
        for v in (schema.get(k) or []):
            if _schema_has_binary(v):
                return True
    return False


def _binary_direction(spec, op_ctx, op, shared_params):
    """Which direction of THIS operation carries bytes: "in", "out", or "both".

    Recorded beside the index, never inside a record, because `describe` bytes
    are the published token figures and cycle 17 fixed that contract detail is
    paid only by the caller who needs it. The caller needs this one exactly when
    it is about to upload or download a file, and in that moment it is the
    difference between a real upload and a JSON string labelled as a file.

    Measured reason: cycle 47 routed three published operations to the hosts
    their specs name — GitHub `upload-release-asset` (uploads.github.com),
    Stripe `POST /v1/files` and `GET /v1/quotes/{quote}/pdf` (files.stripe.com).
    All three are binary and none of them worked in either direction.

    Classified over the published specs: 4 operations out of 1,906 —
    GitHub meta/get-octocat (out), repos/upload-release-asset (in),
    Stripe PostFiles (in), GetQuotesQuotePdf (out).
    """
    out_dir = None
    for code, resp in (op.get("responses") or {}).items():
        if str(code) != "200":
            continue
        resp, _ = spec.deref(resp, op_ctx)
        if not isinstance(resp, dict):
            continue
        for ct, body in (resp.get("content") or {}).items():
            if _is_binary_media(ct) or _schema_has_binary(
                    (body or {}).get("schema") or {}):
                out_dir = "out"

    body_dir = None
    rb = op.get("requestBody")
    if isinstance(rb, dict):
        rb, _ = spec.deref(rb, op_ctx)
        if isinstance(rb, dict):
            for ct, body in (rb.get("content") or {}).items():
                schema = (body or {}).get("schema") or {}
                is_multipart = ct.split(";")[0].strip().lower() == "multipart/form-data"
                if _is_binary_media(ct):
                    body_dir = "in"
                elif is_multipart and _schema_has_binary(schema):
                    # Stripe declares `file` with format: binary inside
                    # multipart — a multipart form of plain text fields is text
                    # on the wire, so only the schema can say otherwise.
                    body_dir = "in"
    if body_dir and out_dir:
        return "both"
    return body_dir or out_dir


def _pick_media(content, rb, rb_ctx, spec):
    """Choose the media type the record should advertise for a request body.

    OpenAPI orders `content` by nothing in particular, and taking `[0]` means a
    spec that lists `application/x-www-form-urlencoded` first (Stripe, Adyen —
    611 operations in the corpus) makes the caller believe the endpoint wants a
    form while `perform_call` has always encoded JSON. Preferring a JSON media
    type when one is declared keeps the caller honest: JSON goes to a JSON
    endpoint.

    When the declaration genuinely is not JSON (a form, a raw text endpoint, an
    upload), that is returned as-is and `perform_call` encodes the body to match
    instead of sending JSON bytes under a form Content-Type.
    """
    content = content or {}
    if not isinstance(content, dict) or not content:
        return None
    chosen = None
    for ct in content:
        if _is_json_media(ct):
            chosen = ct
            break
    if chosen is None:
        chosen = next(iter(content))
    return {
        "content_type": chosen,
        "required": bool(rb.get("required")),
        "type": type_summary(spec, rb_ctx, (content.get(chosen) or {}).get("schema") or {}),
    }


def _query_serialization(spec, op_ctx, op, shared_params, path):
    """Which query params of THIS operation declare a non-default array encoding.

    Returns {"name": "bracket"|"repeat"|"csv"|"ssv"|"tsv"|"pipes"} or None.

    Why this exists, and why it is a side table rather than a record field.

    Cycle 38 fixed object-valued query params and stated the remaining hole as
    `spaceDelimited`/`pipeDelimited`. Cycle 40 measured that hole instead of
    trusting the note: **zero** occurrences of either style in the 45-spec
    corpus, zero in Stripe, zero OAS2 `collectionFormat` other than `multi`.
    The note was right about what was theoretically missing and wrong about
    what was actually broken.

    What was actually broken, measured on the wire (probe_style_wire40.py,
    a server parsing exactly the way Rack does — Stripe's stack):

        our encoder sends  expand=customer&expand=invoice
        Rack-style server  -> expand = <str 'invoice'>      ONE value; the other lost
        Stripe's own docs  -> expand[]=customer&expand[]=invoice
        Rack-style server  -> expand = ['customer','invoice']

    So a list sent to Stripe arrives as its LAST element. `compile` kept only
    name/in/required/type, so the declared `style: deepObject` on Stripe's 282
    array params never reached the encoder. That is the same class as cycles 37
    and 38 — the request is not the one the spec documents, and the 200 says
    nothing.

    Cost: zero. This goes to a separate file and never into the record, so
    every published token figure (which is measured on `describe`, i.e. on the
    record) stays byte-identical. Only the 2 specs with such a declaration get
    the file at all.
    """
    out = {}
    for p in list(shared_params) + list(op.get("parameters") or []):
        p, p_ctx = spec.deref(p, op_ctx)
        if not isinstance(p, dict) or p.get("in") != "query" or not p.get("name"):
            continue
        schema, s_ctx = spec.deref(p.get("schema") or p, p_ctx)
        is_array = isinstance(schema, dict) and (
            schema.get("type") == "array" or (p.get("type") == "array"))
        if not is_array:
            continue
        style, explode = p.get("style"), p.get("explode")
        cf = p.get("collectionFormat")          # Swagger 2.0 spelling
        if cf:
            if cf == "multi":
                continue                        # = form/explode: our default
            enc = {"csv": "csv", "ssv": "ssv", "tsv": "tsv", "pipes": "pipes"}.get(cf)
        elif style in ("spaceDelimited", "pipeDelimited"):
            enc = "ssv" if style == "spaceDelimited" else "pipes"
        elif style == "deepObject":
            # OpenAPI's deepObject is defined for objects; Stripe declares it on
            # an ARRAY and its own documentation sends `expand[]=v`. Bracketed
            # keys are what both readings agree on, and it is what Rack nests.
            enc = "bracket"
        elif style == "form" and explode is False:
            enc = "csv"                         # form + explode:false
        elif style not in (None, "form") and explode is not True:
            enc = "csv"                         # any non-form style, un-exploded
        else:
            continue                            # form+explode (or silence) = our default
        if enc:
            out[p["name"]] = enc
    return out or None


def build_record(spec, op_ctx, method, path, op, shared_params, base_url, seq,
                 shared_sec=None, root_sec=None):
    op_id = op.get("operationId") or (
        method.lower() + "_" + re.sub(r"[^a-zA-Z0-9]+", "_", path).strip("_")
    )
    tags = op.get("tags") or []
    summary = " ".join((op.get("summary") or "").split())[:160]

    params = []
    for p in list(shared_params) + list(op.get("parameters") or []):
        p, p_ctx = spec.deref(p, op_ctx)
        if not isinstance(p, dict) or not p.get("name"):
            continue
        params.append(
            {
                "name": p["name"],
                "in": p.get("in", "query"),
                "required": bool(p.get("required")),
                "type": type_summary(spec, p_ctx, p.get("schema") or {}),
            }
        )
    # Header parameters are already recorded above (in == "header") and echoed by
    # `describe`, so the caller is told "Api-Key: required" — but `specpack_call`
    # had three slots (path_params, query, body) and no way to send one. Measured
    # in cycle 39 against a local server that records headers: the call answered
    # 200 with the required header absent, and a `headers` argument was silently
    # dropped by the dispatcher. `perform_call` therefore derives the set of
    # settable header names from `rec["params"]` rather than from a new field, so
    # the compiled index and every published token figure stay byte-identical.

    body = None
    rb, rb_ctx = spec.deref(op.get("requestBody") or {}, op_ctx)
    if isinstance(rb, dict):
        body = _pick_media(rb.get("content"), rb, rb_ctx, spec)

    # Swagger 2.0 declares its request body as `parameters: [{in: body}]` plus
    # `consumes`, not as `requestBody`. compile ignored that form entirely, so
    # the record carried no media type at all and the caller — which defaults to
    # application/json — sent JSON to endpoints that document something else.
    # Measured on the corpus: 241 such operations, all of them Kubernetes.
    if body is None:
        for p in list(shared_params) + list(op.get("parameters") or []):
            p, _ = spec.deref(p, op_ctx)
            if isinstance(p, dict) and p.get("in") == "body":
                consumes = op.get("consumes") or spec.ctx[0].get("consumes") or ["application/json"]
                body = {
                    "content_type": consumes[0],
                    "required": bool(p.get("required")),
                    "type": type_summary(spec, op_ctx, p.get("schema") or {}),
                }
                break

    responses = []
    for code, resp in (op.get("responses") or {}).items():
        resp, _ = spec.deref(resp, op_ctx)
        if isinstance(resp, dict):
            responses.append(str(code))

    rec = {
        "i": seq,                      # stable index id
        "id": op_id,
        "m": method,
        "p": path,
        "tags": tags[:4],
        "s": summary,
        "params": params,
        "body": body,
        "resp": responses[:6],
        "deprecated": bool(op.get("deprecated")),
    }
    # Auth is inherited (operation -> path item -> document root), and only a
    # real override is stored. GitHub and Stripe declare no per-operation
    # security at all, so their indexes stay byte-identical to the published
    # ones — every published token figure is unaffected by this field.
    for level in ("security",):
        if level in op:
            rec["sec"] = _norm_sec(op[level])
    if "sec" not in rec and shared_sec is not None:
        rec["sec"] = _norm_sec(shared_sec)
    return rec


def _norm_sec(sec):
    """Normalise an OpenAPI `security` value to something the caller can use.

    `security: []` means "no auth on this operation" and is NOT the same as an
    absent key (absent = inherit). Both spellings appear in the wild, and
    collapsing them would send a credential to an endpoint that refuses it.

    Alternatives keep their ORDER as written. `perform_call` walks them in that
    order and uses the first one it has credentials for, so sorting them (the
    original bug here) silently changed which credential goes on the wire — the
    exact defect cycle 19 fixed one layer down, reintroduced by a dict/set sort.
    JSON key order inside one alternative is irrelevant: all names in a single
    alternative must be satisfied together.
    """
    if not isinstance(sec, list) or not sec:
        return {"none": True}
    alts = []
    for req in sec:
        if isinstance(req, dict) and req:
            alts.append(list(req))
    return {"alts": alts} if alts else {"none": True}


def url_for(base_url, path):
    return base_url.rstrip("/") + path if base_url else path


_SCHEME_RANK = {"https": 0, "http": 1}


def _subst_server_vars(url, variables):
    """Replace {var} in a server url with its default, per OpenAPI 3.x."""
    if not isinstance(variables, dict):
        return url
    for name, spec in variables.items():
        if not isinstance(spec, dict):
            continue
        default = spec.get("default")
        if default is None:
            continue
        url = url.replace("{" + str(name) + "}", str(default))
    return url


def resolve_base_url(doc, servers=None):
    """Best-effort absolute base URL for a spec, or None.

    Handles four real spellings found in published specs:
      * OpenAPI 3.x  servers[0].url, absolute  -> use as-is
      * OpenAPI 3.x  servers[0].url, relative  -> leave as-is (no host info exists)
        and substitute {variables} from variables[*].default
      * Swagger 2.0  schemes + host + basePath -> "https://host/basePath"
    A relative result is returned unchanged: guessing a host would produce a
    request to a server that does not exist, which is worse than a clear error.
    """
    srv = servers if servers is not None else doc.get("servers")
    if isinstance(srv, list) and srv:
        first = srv[0]
        if isinstance(first, dict):
            url = first.get("url")
            if isinstance(url, str) and url.strip():
                return _subst_server_vars(url.strip(), first.get("variables"))
        return None

    # Swagger 2.0
    host = doc.get("host")
    if isinstance(host, str) and host.strip():
        schemes = doc.get("schemes")
        scheme = "https"
        if isinstance(schemes, list) and schemes:
            valid = [s for s in schemes if isinstance(s, str) and s in _SCHEME_RANK]
            if valid:
                scheme = sorted(valid, key=lambda s: _SCHEME_RANK[s])[0]
        base = doc.get("basePath")
        base = base.strip() if isinstance(base, str) else ""
        if base and not base.startswith("/"):
            base = "/" + base
        if base == "/":
            base = ""          # basePath "/" means the root; a slash here would be doubled
        elif base.endswith("/"):
            base = base.rstrip("/")
        return f"{scheme}://{host.strip()}{base}"
    return None


def compile_spec(spec_path, out_dir, servers=None):
    doc = load_spec(spec_path)
    # `doc` here is the *root* document, already followed through a document
    # level `$ref`. External refs inside it are resolved by `Spec`, one file at
    # a time, cached, relative to the file that wrote them.
    from .specload import last_loaded_path

    spec = Spec(doc, last_loaded_path(spec_path))

    info = doc.get("info") or {}
    base_url = resolve_base_url(doc, servers)

    os.makedirs(out_dir, exist_ok=True)
    # Build into a staging directory and publish file-by-file at the end.
    #
    # Measured before this existed (probe54_stale_index.py), on one directory:
    #   A: compile Alpha (declares a bracketed array param + a binary upload)
    #      -> query_styles.json, binary_ops.json written
    #   B: compile Beta into the SAME directory -> rc=0, and both tables are
    #      still there, keyed by ids that Beta also happens to use. The served
    #      index then encodes Beta's `expand` as `csv` (Alpha's rule) and warns
    #      Beta's JSON operation about a binary payload it does not have. The
    #      caller cannot tell: the wire answers 200 and describe shows hints
    #      from a document that is no longer installed.
    #   C: a FAILED recompile (0 operations) -> operations.jsonl 488 B -> 0 B,
    #      while manifest.json still claims 2 operations. The reader's working
    #      index is destroyed by a command that exits 1.
    #
    # Rebuilding an index in place is the ordinary way people upgrade a server,
    # so all three shapes are ordinary. Staging fixes them together: nothing
    # touches out_dir until the whole build has succeeded.
    # Staged INSIDE out_dir on purpose: that is the one directory the command
    # already requires to be writable, and `os.replace` then stays on one
    # filesystem, so each move is atomic. Staging in the parent would need the
    # parent writable too — a fresh directory the old code never touched.
    stage = tempfile.mkdtemp(dir=os.path.abspath(out_dir), prefix=".specpack-build-")
    try:
        manifest = _build_index(spec, doc, spec_path, out_dir, servers, info,
                                base_url, stage)
        # Two builds into one directory must not interleave. Cycle 54 published
        # ONE build as a set; it did not stop two builds from racing, and that
        # race leaves four individually-valid files from two documents. Measured
        # (probe55b, forced interleaving): Alpha's manifest + Alpha's operations
        # with Alpha's array rule already deleted by Beta's publish, so the wire
        # sent `expand=a&expand=b` where the document says `csv`. Both runs exit
        # 0. The lock is taken for the publish only, so the expensive part of
        # two concurrent builds still overlaps; what is serialised is the
        # window that can leave a mixed index.
        lock = lock_dir(out_dir, exclusive=True)
        try:
            with lock:
                _publish(stage, out_dir)
        except LockTimeout:
            raise LockBusy(
                "another build is publishing into %s and did not finish within "
                "%.0fs, so this build's result was discarded rather than mixed "
                "into it.\n  Nothing in that directory was changed by this run. "
                "Re-run when the other build has finished."
                % (out_dir, lock.timeout)) from None
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return manifest


# Files this build produces. Anything here that the new build did NOT produce
# is a leftover from the previous document and must not survive: the server
# reads a table as authoritative for the index it sits beside (cycle 54).
INDEX_FILES = ("operations.jsonl", "manifest.json", "query_styles.json", "binary_ops.json")


def _publish(stage, out_dir):
    """Move a finished build into `out_dir`, leaving no trace of the old one.

    Side tables and operations go first, the manifest last: the manifest is what
    names the document (and carries the security schemes `describe`/`call`
    trust), so a reader that sees a new manifest sees the rest of the new build
    with it.

    Each file move is atomic, but the SET is not: a crash between two `os.replace`
    calls can still leave a mixed index. That window is microseconds and only a
    crash reaches it, whereas the old writer hit the mixed state on every failed
    build (probe54 measured operations.jsonl 488 B -> 0 B with a manifest still
    claiming 2 operations). A crash window is not a guarantee; it is a far
    smaller exposed surface, and it is named here rather than described as
    atomicity the code does not have.
    """
    order = ["query_styles.json", "binary_ops.json", "operations.jsonl", "manifest.json"]
    for name in order:
        src = os.path.join(stage, name)
        dst = os.path.join(out_dir, name)
        if os.path.exists(src):
            os.replace(src, dst)
        elif os.path.exists(dst):
            # The previous document wrote this table; the new one does not
            # declare anything of the kind. Keeping it would attach the old
            # document's hints to the new document's operations.
            os.remove(dst)


def _build_index(spec, doc, spec_path, out_dir, servers, info, base_url, stage):
    """Write one complete index into `stage` and return its manifest."""
    ops_path = os.path.join(stage, "operations.jsonl")
    count = 0
    seen_ids = set()
    qstyles = {}
    binops = {}
    with open(ops_path, "w", encoding="utf-8") as out:
        for seq, rec_in in enumerate(iter_operations(spec)):
            method, path, op, shared, shared_sec, op_ctx, op_servers = rec_in
            # OpenAPI 3.x lets an operation (or its path item) declare its own
            # `servers`, which overrides the document's. A spec uses this to say
            # "this one endpoint lives on another host". Measured in cycle 47 on
            # two local hosts: without this the request went to the DOCUMENT host
            # and answered 200 from the wrong server, so the caller could not
            # tell. Published specs declare it: GitHub on
            # upload-release-asset (uploads.github.com), Stripe on POST /v1/files
            # and GET /v1/quotes/{quote}/pdf (files.stripe.com). An explicit
            # --base-url still wins over both, because that is the user's override.
            if op_servers and servers is None:
                rec_base = resolve_base_url(doc, op_servers)
            else:
                rec_base = base_url
            rec = build_record(spec, op_ctx, method, path, op, shared, rec_base, seq,
                               shared_sec=shared_sec, root_sec=doc.get("security"))
            # guarantee unique ids (specs do have collisions)
            base_id, n = rec["id"], 1
            while rec["id"] in seen_ids:
                n += 1
                rec["id"] = f"{base_id}_{n}"
            seen_ids.add(rec["id"])
            rec["url"] = url_for(rec_base, path)
            # Declared array serialization lives beside the index, not inside a
            # record: the record is what `describe` sends, and the published
            # token figures are measured on it. Written under the FINAL id, i.e.
            # after the collision rename above, because that is the id a caller
            # passes to specpack_call.
            try:
                q_enc = _query_serialization(spec, op_ctx, op, shared, path)
            except Exception:  # noqa: BLE001 — a style hint must never fail a build
                q_enc = None
            if q_enc:
                qstyles[rec["id"]] = q_enc
            # Which operations carry a binary payload, and in which direction.
            # Also a side table, for the same reason: `describe` bytes are the
            # published token figures, and cycle 17 fixed that contract detail
            # belongs where it is paid only by the caller who needs it. Read by
            # `describe` to warn before a call, and by `perform_call` to warn on
            # the way back.
            bdir = _binary_direction(spec, op_ctx, op, shared)
            if bdir:
                binops[rec["id"]] = bdir
            out.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            count += 1

    if count == 0:
        # A spec that yields no operations is almost never an empty API: it is
        # a document whose operations live in files this build cannot reach
        # (an external `$ref` that is missing, misspelled or remote) or a spec
        # with no `paths`. Writing an empty index and exiting 0 hands the user
        # a server that answers "no matches" to everything, with nothing to
        # read — the same dead end cycles 3 and 6 removed one layer down.
        #
        # OpenAPI 3.1 added `webhooks`: a document may describe ONLY callbacks
        # and have no `paths` at all. Measured on the 96 published 3.1 specs in
        # the apis.guru list: 9 are exactly that shape, and the old message told
        # those users to check their `$ref`s for a file that was perfectly valid.
        # Naming the real reason is the difference between "my spec is broken"
        # and "this document describes callbacks, which is not what this tool
        # compiles".
        webhooks = doc.get("webhooks") or {}
        if not (doc.get("paths") or {}) and webhooks:
            n_hooks = sum(
                1 for item in webhooks.values()
                for m in (item or {}) if isinstance(item, dict) and m in HTTP_METHODS
            )
            hook_word = "webhook" if len(webhooks) == 1 else "webhooks"
            op_word = "callback operation" if n_hooks == 1 else "callback operations"
            raise SpecEmptyError(
                f"{spec_path} compiled to 0 operations.\n"
                f"  this document declares no `paths`, only {len(webhooks)} `{hook_word}`"
                f" ({n_hooks} {op_word}).\n"
                "  OpenAPI 3.1 `webhooks` describe calls the API makes TO you, so they"
                " are not something an MCP client can call.\n"
                "  nothing is wrong with the file's $refs — there is simply no endpoint"
                " in it to compile."
            )
        detail = ""
        if spec.refused_remote:
            shown = ", ".join(f"{host}" for _url, host in spec.refused_remote[:5])
            detail += (
                "\n  refs this build declined to fetch, because they point at a"
                f" different host than the document: {shown}"
                "\n  a spec may name its own files; it may not make this machine call"
                " a third-party host. Fetch those files yourself and compile locally."
            )
        if spec.unresolved:
            shown = ", ".join(f"{ref!r} (in {where})" for ref, where in spec.unresolved[:5])
            detail += ("\n  refs that could not be resolved: " + shown +
                       "\n  external refs are read relative to the file that writes"
                       " them (or the URL, for a spec compiled from a URL).")
        raise SpecEmptyError(
            f"{spec_path} compiled to 0 operations.{detail}\n"
            "  the document has no operations this build can see: check that each "
            "path/item is an inline definition or a file-local $ref, and that no "
            "external $ref target is missing."
        )

    sec = doc.get("components", {}).get("securitySchemes") or doc.get("securityDefinitions") or {}
    schemes = {}
    for name, s in sec.items():
        s, _ = spec.deref(s, spec.ctx)
        if not isinstance(s, dict):
            continue
        schemes[name] = {
            "type": s.get("type"),
            "in": s.get("in"),
            "param": s.get("name"),
            "scheme": s.get("scheme"),
            "flows": list((s.get("flows") or {}).keys()) if isinstance(s.get("flows"), dict) else None,
        }

    manifest = {
        "title": info.get("title"),
        "version": info.get("version"),
        "openapi": doc.get("openapi") or doc.get("swagger"),
        "base_url": base_url,
        "operation_count": count,
        "security_schemes": schemes,
        # Hash of the bytes actually compiled. Read from disk for a file, and
        # from the fetched body for a URL — a URL has no local bytes to hash,
        # and `open()` on it would fail after the index was already written.
        "source_sha256": _source_sha256(spec_path, doc),
        "index_format": "jsonl/1",
    }
    # The document-level default. Stored only when the spec declares one, and
    # only for specs that have schemes at all — GitHub declares neither, so its
    # manifest keeps exactly the bytes it had when it was published.
    if schemes and "security" in doc:
        manifest["security"] = _norm_sec(doc.get("security"))
    with open(os.path.join(stage, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    # Only written when some operation declared a non-default array encoding, so
    # specs that declare none (GitHub) produce exactly the files they did before
    # and no index-identity check can drift.
    if qstyles:
        with open(os.path.join(stage, "query_styles.json"), "w", encoding="utf-8") as f:
            json.dump(qstyles, f, indent=0, sort_keys=True)
    # Same rule, same reason: only written when some operation actually carries
    # bytes, so specs without one produce exactly the files they did before.
    if binops:
        with open(os.path.join(stage, "binary_ops.json"), "w", encoding="utf-8") as f:
            json.dump(binops, f, indent=0, sort_keys=True)
    return manifest


def _source_sha256(spec_path, doc):
    """Hash of the bytes this build compiled.

    For a file, the file's bytes. For a URL there is no local file, and the
    fetch is the only thing that ever saw the bytes, so the value recorded by
    `fetch_document_text` is used. Falls back to hashing the parsed document so
    a manifest always carries a value rather than raising after the index has
    already been written (measured: `open("https://...")` crashed exactly there).
    """
    if not is_url(spec_path):
        try:
            with open(spec_path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()[:16]
        except OSError:
            pass
    fetched = fetched_sha256(spec_path)
    if fetched:
        return fetched
    canonical = json.dumps(doc, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()[:16]


def build_parser():
    """The one argument parser for `specpack compile`.

    Exposed (not inlined in main) so tests/test_usage.py can prove that every
    command example we print in docs or in an error message actually parses.
    """
    ap = argparse.ArgumentParser(prog="specpack-compile")
    ap.add_argument("spec", help="path or http(s) URL of an OpenAPI 3.x / Swagger 2.0 spec (JSON or YAML)")
    ap.add_argument("-o", "--out", required=True, help="output directory")
    ap.add_argument("--base-url", default=None, help="override server base url")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)

    try:
        m = compile_spec(args.spec, args.out, [{"url": args.base_url}] if args.base_url else None)
    except SpecLoadError as exc:
        print(f"specpack: {exc}", file=sys.stderr)
        return 1
    except SpecEmptyError as exc:
        print(f"specpack: {exc}", file=sys.stderr)
        return 1
    except LockBusy as exc:
        print(f"specpack: {exc}", file=sys.stderr)
        return 75
    size = os.path.getsize(os.path.join(args.out, "operations.jsonl"))
    n = max(m["operation_count"], 1)
    # A redirect is the server's doing, not the user's spelling, so it is
    # reported rather than silently absorbed: the document compiled is the one
    # at `to`, and every relative `$ref` was resolved there (cycle 52).
    from .specload import fetch_target
    moved = fetch_target(args.spec) if is_url(args.spec) else None
    if moved and moved != args.spec:
        host = urllib.parse.urlsplit(moved).netloc or moved
        print(f"note: {args.spec} redirects to {moved}")
        print(f"      compiled the document that answered ({host});"
              " relative $refs were resolved there.")
    print(f"compiled {m['operation_count']} operations -> {args.out}")
    # Bytes, not "tokens": this package has no tokenizer, and chars/3.6 was
    # measured to overstate JSON token counts by 31% (cycle 8), so printing an
    # estimate would be publishing a number we already know to be wrong.
    print(f"index size: {size:,} bytes ({size/n:,.0f} bytes per operation)")
    print(f"one page of 20 ops ~= {size/n*20:,.0f} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
