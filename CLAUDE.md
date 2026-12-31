# wwMcp

A FastMCP server (Python, stdio) that lets a pi agent author wwApi content:
concept questions, base scenarios and computed problems. A thin client of wwApi's `/v1`
instructor endpoints, bound at launch to one wwApi profile; it reuses no
wwUtils code. wwApi is the sibling checkout `../wwApi`; its working branch is
`develop`, and `main` holds releases.

## Commands (uv only)

```bash
uv sync
uv run pytest                                            # no network
node --experimental-strip-types pi/test-wwapi-guard.ts   # the pi guard
WWMCP_PROFILE=dev uv run python scripts/smoke.py         # live, see warning
```

The smoke test WRITES to the bound wwApi as `mcptest`. Run it only when Dave says so.

## Standing rules

- Thin client: method names, field names and field kinds come from wwApi at run time. Kind guidance comes from the spec's `kind_shapes` when wwApi sends it; `logic.KIND_HELP` is only the fallback for older servers.
- House rules are pulled from the server, never copied here.
- Every mutating tool must be in `CONFIRMED_TOOLS` (server.py), in `pi/wwapi-guard.ts` and its test, and in `PROFILE_TOOLS` in pi_harness's `extensions/mcp-scope.ts`, or pi cannot see or guard it.
- wwApi's wire word `retired` is "archived" in all agent-facing text.
- Never edit the wwApi repo from here.
- When wwApi changes, start from its `dev/CLIENT_CHANGES.md`, then verify against the wwApi source: the code wins.

## Where things are

- [README.md](README.md): setup, config profiles, test commands.
- [docs/design.md](docs/design.md): shape, tiers, and the design decisions by topic.
- [docs/tools.md](docs/tools.md): every tool with its tier and wwApi route, and how to add one.
- [docs/authoring-workflow.md](docs/authoring-workflow.md): how an authoring session runs, the pool-check subagent.
- [docs/testing.md](docs/testing.md): unit, guard and smoke tests, cleanup.
- [docs/roadmap.md](docs/roadmap.md): open items and later phases.
- [pi/INSTALL.md](pi/INSTALL.md): wiring into pi (catalog, scope, guard, launcher).
- [PLAN.md](PLAN.md): the original 2026-11-10 plan, now a pointer to the above.
