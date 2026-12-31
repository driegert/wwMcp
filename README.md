# wwMcp

MCP server for authoring [wwApi](../wwApi) content from a pi agent: concept
questions (true/false, multiple choice), base scenarios and computed problems.
A thin client of wwApi `/v1`, bound at launch to one wwApi. Docs:

- [docs/design.md](docs/design.md): design and decisions
- [docs/tools.md](docs/tools.md): the tools and the wwApi routes they call
- [docs/authoring-workflow.md](docs/authoring-workflow.md): how an authoring session runs
- [docs/testing.md](docs/testing.md): what each test covers
- [docs/roadmap.md](docs/roadmap.md): open items and later phases

## Setup

```bash
uv sync
mkdir -p ~/.config/wwmcp && cp config.example.json ~/.config/wwmcp/config.json
chmod 600 ~/.config/wwmcp/config.json      # then put real labelled keys in it
```

The server binds to one wwApi for its whole life: `WWMCP_PROFILE` picks the
profile, else `default_profile` in the config. `WWMCP_CONFIG` overrides the
config path. A key with no instructor label refuses to start.

```bash
WWMCP_PROFILE=dev uv run wwmcp             # stdio MCP server
```

Wiring into pi (launcher, confirmation guard, check subagent): [pi/INSTALL.md](pi/INSTALL.md).

## Tests

```bash
uv run pytest                              # logic that lives here; no network
node --experimental-strip-types pi/test-wwapi-guard.ts    # the pi confirmation guard
WWMCP_PROFILE=dev uv run python scripts/smoke.py          # every tool, live, over stdio
WWMCP_PROFILE=dev uv run python scripts/smoke.py --llm    # also the server-draft tools
```

The smoke test writes: each run leaves one archived question and one archived
scenario (once approved, neither can be deleted) and deletes its never-approved
drafts. It refuses to run unless the key's label is the smoke owner
(`mcptest`). Details: [docs/testing.md](docs/testing.md). Clear that owner
from a workspace with:

```bash
uv run python scripts/cleanup_owner.py --db ../wwApi/workspace/workspace.sqlite3 --owner mcptest          # dry run
uv run python scripts/cleanup_owner.py --db ../wwApi/workspace/workspace.sqlite3 --owner mcptest --apply  # backs up first
```
