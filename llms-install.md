# Installing SpecPack MCP server in Cline

SpecPack compiles any OpenAPI spec into a local stdio MCP server with a fixed
3-tool surface (`specpack_search`, `specpack_describe`, `specpack_call`), so
`tools/list` stays small no matter how big the API is.

Every command below was run for this document on a clean Linux box with
`specpack-mcp 0.1.44` from PyPI, and the final step was verified with a real
MCP stdio session (`initialize` -> `tools/list` -> `tools/call`).

## 1. Install the server

```bash
pip install specpack-mcp
```

`uvx` works too if you prefer no venv:
`uvx --from specpack-mcp specpack-mcp /absolute/path/to/index`

## 2. Compile your OpenAPI spec into an index

```bash
specpack compile /path/to/openapi.json -o /absolute/path/to/specpack-index
```

YAML specs need `pip install pyyaml` first (JSON specs need nothing extra).
No spec of your own yet? From a repo checkout:
`specpack compile examples/widgets.json -o /absolute/path/to/specpack-index`
(a six-operation demo).

## 3. Add the server to Cline's MCP settings

```json
{
  "mcpServers": {
    "specpack": {
      "command": "/absolute/path/to/specpack",
      "args": ["serve", "/absolute/path/to/specpack-index"]
    }
  }
}
```

Two absolutes matter here, and both are the usual cause of a server that shows
up dead in the client:

- **Index path**: Cline launches the server from its own working directory, so
  a relative `./index` resolves somewhere you did not mean.
- **Command path**: GUI clients often do not inherit your shell `PATH`. Get the
  path with `which specpack` (or `which specpack-mcp`) and paste it.

`specpack config /absolute/path/to/specpack-index --name specpack` prints this
block ready-made for your machine.

## 4. Verify

Restart the MCP server from Cline's MCP panel. `tools/list` must show exactly
three tools: `specpack_search`, `specpack_describe`, `specpack_call`. Then ask
the agent to search the API:

> search the API for widgets

## Notes

- **Calls are off by default.** The agent can search and describe without any
  flag; to let it execute real API requests, set `SPECPACK_ALLOW_CALLS=1` in the
  server's environment.
- **Credentials never go in chat.** Put them in the server environment:
  `SPECPACK_TOKEN` for apiKey/bearer/oauth2, `SPECPACK_USER` +
  `SPECPACK_PASSWORD` for basic auth.
- **No-install alternative**: the GitHub release ships `specpack.mcpb`, a
  self-contained stdio server (stdlib only). It serves the demo index it ships
  with, or your own via `SPECPACK_INDEX=/path/to/index`.
- License: MIT. Homepage: https://specpack.web.app
