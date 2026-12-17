# SpecPack

Compile any OpenAPI spec into an MCP server that has **three tools — always**.

Listed on Glama: [SpecPack MCP server](https://glama.ai/mcp/servers/specpackdev/specpack-mcp)
— the same README, readable in a browser. Measured 2026-12-12: that page has no
deployable release yet, so it does not list tools or run the server for you.
Also registered as `io.github.specpackdev/specpack-mcp` in the Official MCP
Registry.

The problem, measured rather than asserted: the standard "one MCP tool per
endpoint" approach emits a `tools/list` payload proportional to API size. For
GitHub's REST spec that payload is **462,486 tokens** — counted with a real BPE
tokenizer (`tiktoken o200k_base`), not estimated from characters. The agent
cannot hold its own toolbox in context, so the server is unusable no matter how
correct it is. (Full measurements: [EVIDENCE.md](EVIDENCE.md).)

SpecPack compiles the spec into a local operation index and exposes a fixed
3-tool interface instead:

| tool | what it does |
|---|---|
| `specpack_search` | find operations by intent, returns ~10 compact rows |
| `specpack_describe` | full contract for one operation |
| `specpack_call` | execute the call (opt-in, guarded) |

`tools/list` stays at 417 tokens whether the API has 20 endpoints or 1300.

> **Name collision, measured 2026-12-12.** A different, unrelated project is also
> called `specpack`: the npm package `specpack` (published 2026-09-18, 47
> downloads in the week to 2026-12-11), which lints and generates `CLAUDE.md`,
> `AGENTS.md` and Cursor rules. It is **not** this project. In the Official MCP
> Registry that namesake sorts **first** for the query `specpack` and this
> project sorts **last**, so match on the identifier
> `io.github.specpackdev/specpack-mcp`. On PyPI `specpack` does not exist at
> all; `specpack-mcp` is this project's, at 0.1.0.

If a search matches nothing you do not get a dead end: the response carries a
`hint` naming the API's own resource words, so the next query can be a real one
instead of a guess.

## Install

```bash
git clone https://github.com/specpackdev/specpack-mcp
cd specpack-mcp
pip install .
pip install pyyaml                  # optional: adds PyYAML for .yaml/.yml specs
# or install the released wheel directly:
pip install "https://specpack.web.app/downloads/specpack_mcp-0.0.0-py3-none-any.whl"
```

The package is dependency-free without the `yaml` extra. It is not installable
from PyPI at the current version: the `specpack-mcp` name there is this project's
own 0.1.0 build, which predates the `config` command and `--version` (measured
2026-12-12), and publishing newer needs a token this project does not hold.

Listed in the Official MCP Registry as `io.github.specpackdev/specpack-mcp`, with a
downloadable bundle attached — so a client that reads the registry can install it without
knowing anything about this repository:

```
python3 -m specpack compile your-spec.json -o ./index   # then, or use the bundled demo index
curl -fsSL -o specpack.mcpb https://github.com/specpackdev/specpack-mcp/releases/latest/download/specpack.mcpb
```

The `.mcpb` unpacks to a self-contained stdio server (stdlib only, no install step). It serves
the demo index it ships with, or your own via `SPECPACK_INDEX=/path/to/index`. The release
publishes the bundle under a stable asset name (`specpack.mcpb`) on purpose, so this line does
not rot when the version changes.

Check which build you got:

```bash
specpack --version
```


## First run without a spec of your own

```bash
specpack compile examples/widgets.json -o ./mcp-widgets
specpack config ./mcp-widgets --name widgets
```

`examples/widgets.json` is a six-operation example that ships with the project,
so the first run works before you have a spec in hand. The same block is
executed verbatim by `tests/test_firstrun_block.py` — a first-run instruction
that was never run is a guess.

Specs can be JSON or YAML (OpenAPI 3.x or Swagger 2.0). Without PyYAML the
package still installs and runs; `specpack compile` prints a one-line install
hint the first time it is handed a YAML file.

A spec split across files is supported: external `$ref`s are read from disk
relative to the file that writes them, so two files may each define `#/Pet`
without leaking into each other. A spec that yields no operations is a hard
error naming the refs that could not be resolved, rather than an empty index
that answers nothing.

## Use

```bash
# 1. compile a spec (JSON or YAML; OpenAPI 3.x or Swagger 2.0)
specpack compile openapi.json -o ./mcp-api
# the spec can also be an address — it is fetched, and $refs resolve against it
specpack compile https://petstore3.swagger.io/api/v3/openapi.json -o ./mcp-api

# 2. print a ready-to-paste client entry
specpack config ./mcp-api --name api

# 3. serve it over MCP stdio
specpack serve ./mcp-api
```

`specpack_call` is off until you set `SPECPACK_ALLOW_CALLS=1`. Credentials are
read from the environment per security scheme, never from the spec file.

## Tests

```bash
python3 tests/run_all.py               # every check, honest verdict for each
python3 tests/acceptance_test.py       # real MCP stdio session
python3 tests/test_rank.py             # search accuracy
python3 tests/negative_control_paging.py   # proves a test can fail
```

`tests/run_all.py` runs all 98 files and prints a verdict per file rather than a
single pass/fail, because three different things are being counted:

- **OK / FAIL / CRASH** — a check that can run here. Measured 2026-12-12 on a
  fresh clone from GitHub, three states, each verified by
  `tools/verify_clone_suite80.py` in the release gate:

  | state | OK | failed | skipped |
  |---|---|---|---|
  | `git clone` only | 58 | 0 | 41 |
  | after `pip install .` | 60 | 0 | 39 |
  | plus the prerequisites below | 67 | 0 | 32 |

  The third row is what `python3 tests/run_all.py` reports with
  `./fetch_wild_specs.sh`, `pyyaml` and `mcp` present. It never reports a check
  it could not run as a pass.
- **SKIP** — the check needs an input this checkout does not have, and the
  runner names it: `./fetch_wild_specs.sh` for the third-party specs, `pyyaml`
  for YAML, the official `mcp` SDK for the client interop check, and
  `pip install .` for the two checks that inspect an installed console script.
- **maintainer build tree only** — the check drives `release.sh`,
  `tools/render_site.py`, `tools/normalize_wheel.py`, `tools/normalize_sdist.py`,
  `tools/site_guard.py`, `submissions.json`, `LAUNCH.md` or a built `dist/`.
  None of those ship in a source release, so those checks are honest SKIPs here
  and are not counted against the product.

`pytest tests` does not work in this repository and never did: every file is a
standalone script that prints its own PASS/FAIL lines, not a pytest test
function. Use `run_all.py`.

Several checks need the GitHub and Stripe specs, which are third-party
published documents and are not vendored here. `./fetch_wild_specs.sh`
downloads the public ones. Negative controls copy the package into a temp dir,
revert one fix, and require the corresponding check to reject the mutant — a
check that has never failed is not evidence.

## Why not just compress the spec?

Compression keeps the same one-tool-per-endpoint shape and pays a decompression
step plus a protocol layer on every call. SpecPack changes the shape: the model
sees three tools and asks for what it wants. Details and the fair comparison
against grep are in [EVIDENCE.md](EVIDENCE.md).

## License

MIT. See [LICENSE](LICENSE).

## Need an MCP server for your own API?

If you'd rather not do it yourself: I compile and test MCP servers from OpenAPI specs as a service.

- $99 - basic compile: your spec turned into a working MCP server
- $249 - tested, deployment-ready server, 48h turnaround

Site and pricing: https://specpack.web.app

I'm the author of SpecPack (open source, MIT). The free compiler is `pip install specpack-mcp`.
