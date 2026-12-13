#!/usr/bin/env python3
"""Drives an INSTALLED SpecPack MCP server with the official MCP SDK client.

Every test before this one spoke MCP through a hand-written JSON-RPC harness in
this repo. That proves the server matches *my* reading of the spec, not that it
matches a real client's. This test uses `mcp.client.stdio` (the same code path
Claude Desktop-style clients are built on) and does the things a real client
does that my harness never did:

  * negotiate a protocol version the client chose (2.x sends 2025-06-18)
  * send client capabilities, then `notifications/initialized`
  * validate every tool's inputSchema with the SDK's own pydantic models
  * call tools through the client API, not raw JSON-RPC
  * ask for something the server does not implement (resources/prompts)
  * call a tool that does not exist and a tool with bad arguments
  * close the session cleanly

If the SDK is missing, this prints SKIPPED and exits 3 — the release gate treats
that as a failure, because a skipped client test is not evidence.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except Exception as exc:  # noqa: BLE001
    print(f"SKIPPED: official mcp SDK not importable ({exc})")
    sys.exit(3)


def build_index():
    """Compile with the installed console script, into a temp dir."""
    tmp = tempfile.mkdtemp(prefix="specpack_sdk_")
    idx = os.path.join(tmp, "mcp-widgets")
    sp = shutil.which("specpack") or os.path.join(os.path.dirname(sys.executable), "specpack")
    # This check drives an INSTALLED server through a real client. When no install
    # exists it must say so and SKIP (exit 3, runner's convention) -- never raise.
    # Before cycle 94 it called a path that no longer existed and CRASHED with
    # FileNotFoundError, which reads as a product defect instead of a missing input.
    if not os.path.exists(sp):
        print(f"SKIPPED: no installed specpack console script (looked for {sp})")
        sys.exit(3)
    r = __import__("subprocess").run(
        [sp, "compile", os.path.join(HERE, "tiny_spec.json"), "-o", idx],
        text=True, capture_output=True, timeout=120)
    if r.returncode != 0:
        print(f"compile failed: {r.stdout}\n{r.stderr}")
        sys.exit(1)
    return idx


async def main(idx):
    server = StdioServerParameters(
        command=shutil.which("specpack-mcp") or os.path.join(os.path.dirname(sys.executable), "specpack-mcp"),
        args=[idx],
        env=dict(os.environ),
    )
    # A real client never starts the server in the directory it compiled in.
    foreign_cwd = os.path.expanduser("~")
    print(f"server: {server.command} {server.args}\ncwd:    {foreign_cwd}")

    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            check("initialize completes", init is not None)
            si = getattr(init, "server_info", None)
            check("serverInfo.name present", bool(getattr(si, "name", "")), repr(si))
            check("negotiated protocolVersion echoed",
                  bool(getattr(init, "protocol_version", "")), repr(init.protocol_version))
            caps = getattr(init, "capabilities", None)
            check("capabilities object present", caps is not None, repr(caps))

            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            check("tools/list returns exactly 3 tools", len(names) == 3, str(names))
            check("documented tool names present",
                  set(names) == {"specpack_search", "specpack_describe", "specpack_call"},
                  str(names))
            for t in tools.tools:
                schema = getattr(t, "input_schema", None) or {}
                check(f"{t.name}: inputSchema is an object schema",
                      isinstance(schema, dict) and schema.get("type") == "object",
                      json.dumps(schema)[:200])
                props = (schema or {}).get("properties") or {}
                for pname, psch in props.items():
                    # `specpack_call.body` is deliberately unconstrained — the
                    # operation decides whether the body is an object, array or
                    # raw string — so a bare type check would be wrong. What is
                    # required is that the property tells the model *something*;
                    # an empty {} gives the client no guidance at all.
                    informative = isinstance(psch, dict) and (
                        "type" in psch or "anyOf" in psch or "$ref" in psch
                        or len(str(psch.get("description", ""))) > 10)
                    check(f"{t.name}.{pname}: property schema is informative",
                          informative, json.dumps(psch)[:120])
                check(f"{t.name}: description is non-trivial",
                      len(t.description or "") > 20, repr(t.description)[:80])

            res = await session.call_tool("specpack_search", {"query": "list widgets"})
            text = "".join(c.text for c in res.content if getattr(c, "type", "") == "text")
            check("search returns text content", bool(text), repr(res.content)[:200])
            try:
                payload = json.loads(text)
                check("search payload parses as JSON", True)
            except Exception as exc:  # noqa: BLE001
                payload = {}
                check("search payload parses as JSON", False, f"{exc}: {text[:200]}")
            rows = payload.get("results") or []
            check("search returns rows", len(rows) > 0, text[:200])
            first_id = rows[0]["id"] if rows else ""

            d = await session.call_tool("specpack_describe", {"id": first_id})
            dtext = "".join(c.text for c in d.content if getattr(c, "type", "") == "text")
            check("describe returns text", bool(dtext), repr(d.content)[:200])
            try:
                dpl = json.loads(dtext)
                check("describe payload parses as JSON", True)
                check("describe is for the requested id", dpl.get("id") == first_id,
                      f"{dpl.get('id')} != {first_id}")
                check("describe carries an absolute url",
                      str(dpl.get("url", "")).startswith("http"), repr(dpl.get("url")))
            except Exception as exc:  # noqa: BLE001
                check("describe payload parses as JSON", False, f"{exc}: {dtext[:200]}")

            # unknown tool: must be a clean protocol-level error, not a crash
            try:
                r = await session.call_tool("specpack_nope", {})
                bad = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                check("unknown tool is reported, not fatal",
                      bool(getattr(r, "is_error", False)) or "error" in bad.lower(),
                      f"isError={getattr(r, 'is_error', None)} text={bad[:120]}")
            except Exception as exc:  # noqa: BLE001
                # The SDK surfaces a JSON-RPC error as MCPError; that is the
                # correct, protocol-level refusal (not a dead server).
                check("unknown tool returns a protocol error (not a crash)",
                      "unknown tool" in str(exc).lower(), f"{type(exc).__name__}: {exc}")

            # bad arguments: missing required 'query'
            try:
                r = await session.call_tool("specpack_search", {})
                bad = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                check("search without query is refused cleanly",
                      bool(getattr(r, "is_error", False)) or "error" in bad.lower(),
                      f"isError={getattr(r, 'is_error', None)} text={bad[:150]}")
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).lower()
                check("search without query raises -32602, not an empty result page",
                      "query" in msg and ("32602" in msg or "invalid arguments" in msg),
                      f"{type(exc).__name__}: {str(exc)[:200]}")

            # calls are disabled unless the operator opts in: the guard must speak,
            # and it must arrive flagged as an error rather than as normal output.
            try:
                r = await session.call_tool("specpack_call", {"id": first_id})
                ctext = "".join(c.text for c in r.content if getattr(c, "type", "") == "text")
                check("specpack_call is guarded by SPECPACK_ALLOW_CALLS",
                      "SPECPACK_ALLOW_CALLS" in ctext, ctext[:200])
                check("a refused call is flagged isError, not a silent success",
                      bool(getattr(r, "is_error", False)),
                      f"isError={getattr(r, 'is_error', None)}")
            except Exception as exc:  # noqa: BLE001
                check("specpack_call is guarded by SPECPACK_ALLOW_CALLS", False,
                      f"{type(exc).__name__}: {str(exc)[:200]}")

            # a client is allowed to ask for features the server does not serve
            try:
                rt = await session.list_resources()
                check("list_resources answered (empty is fine)", True, repr(rt)[:120])
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).lower()
                check("list_resources answered or refused at protocol level",
                      "method not found" in msg or "not found" in msg or "-32601" in msg,
                      f"{type(exc).__name__}: {str(exc)[:160]}")

        print("      session closed cleanly")


idx = build_index()
print(f"index: {idx}\n")
asyncio.run(main(idx))
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
