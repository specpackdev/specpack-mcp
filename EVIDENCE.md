# SpecPack — evidence log

## Cycle 1 measurements (2026-12-11, real runs on this box)

### Baseline: raw spec as context
| spec | operations | raw spec tokens (json est.) |
|---|---|---|
| github/rest v3 | 1294 | 4,050,952 |
| stripe | 612 | 2,310,234 |

Neither fits any model context window. Shipping the spec itself is not an option.

### Baseline: naive digest compression (my measure.py)
| spec | digest tokens | reduction |
|---|---|---|
| github | 72,763 | 98.2% |
| stripe | 33,777 | 98.5% |

Big reduction, but still 33–73k tokens of *static* text — and it is a dump, not a
usable interface. Compression alone is a commodity trick (many tools do it).

### Baseline: incumbent generator `openapi-mcp-generator@5.0.1` (106k downloads/mo)
Real runs, not speculation:

1. **github.json → `npm run build` FAILS**
   `src/index.ts(59,67): error TS2590: Expression produces a union type that is
   too complex to represent.` Generated file is 2.64 MB of TypeScript.
   (A stale partial build dir exists, so the server can be run — see 3.)

2. **stripe.json → generator process DIES**
   `FATAL ERROR: Ineffective mark-compacts near heap limit — JavaScript heap out
   of memory`, max RSS 2.12 GB. On a 4 GB box the tool simply cannot process a
   large spec. Reproduced twice.

3. **When it does run, the tool list is unusable.**
   Probed the generated GitHub server over real MCP JSON-RPC (initialize +
   tools/list):
   - `tool_count: 1294`
   - `tools/list` payload: **2,178,162 chars ≈ 605,045 tokens**

   One `tools/list` response is ~605k tokens. No mainstream context window holds
   that. The server "works" and is still unusable: the agent cannot see its own
   toolbox.

### Conclusion
The ecosystem's default answer (generate one MCP tool per operation) has a hard
scaling wall, and it is not a bug in one project — it is the architecture:
**tool-list cost is O(number of operations)**, which is O(spec size).
Corroborating public signal: HN story "MCP server that reduces Claude Code context
consumption by 98%" reached 570 points.

**SpecPack's thesis:** a spec→MCP compiler whose `tools/list` payload is O(1) —
a small fixed meta-interface (search / describe / call) over a local operation
index — instead of O(N). Bounded context regardless of API size, and it must
process a 3.8 GB box's worth of RAM.

Kill criterion (14 days): if no user runs it against a real spec and no
measurable adoption (installs/stars/requests) appears, close the experiment.
