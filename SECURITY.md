# Security Policy

## Supported versions

The latest release of `specpack-mcp` on PyPI receives security fixes.

## Reporting a vulnerability

Please do not open a public issue for a security problem.

- Preferred: use GitHub private vulnerability reporting on this repository
  (Security tab -> "Report a vulnerability"). It reaches the maintainer
  privately and creates a tracked advisory.
- If that is unavailable, open an issue that says only that you have a
  security report and how to reach you; details can follow privately.

You can expect an acknowledgement within a few days. This project is a local
MCP server with no required dependencies: it reads an OpenAPI spec, serves a
local index over stdio and makes outbound API calls only when enabled
(`SPECPACK_ALLOW_CALLS=1`). Credentials are read from the environment
(`SPECPACK_TOKEN` or `SPECPACK_USER` + `SPECPACK_PASSWORD`) and are never
written to disk by the server.
