# wwMcp tools

Every `@mcp.tool()` in [server.py](../src/wwmcp/server.py), with its tier
and the wwApi route it calls. Tier 2 ("confirmed") tools are the ones in
`CONFIRMED_TOOLS`; why the line falls where it does: [design.md](design.md#tiers).
"Impact-gated" tools call `POST /v1/problems/impact` before the write
([design.md](design.md#saved-problem-impact-check-and-confirm_token)).

| Tier | Tool | wwApi |
|---|---|---|
| free | `whoami` | `GET /v1/whoami` + profile, base URL |
| free | `authoring_guide` | `GET /v1/scenario-fields` + `GET /v1/draft/chat/prompt`; questions: `GET /v1/draft/questions/prompt` + `GET /v1/methods`; computed problems: the spec's `schema_url` |
| free | `list_pools` | `GET /v1/tags` |
| free | `list_questions` | `GET /v1/questions` (tag/format/status/method filters, compact mode) |
| free | `list_scenarios` | `GET /v1/scenarios` (method/status filters) |
| free | `scenario_status` | `GET /v1/scenarios/status` |
| free | `preview_scenario` | `POST /v1/draft/preview` (variants for focus methods only) |
| free | `preview_computed` | `GET /v1/scenario-fields`, the schema, `POST /v1/draft/preview`; reads the definition file itself |
| free | `save_computed_draft` | `POST /v1/scenarios`, from a definition file |
| free | `update_computed_draft` | `PATCH /v1/scenarios`, from a definition file (server: draft/failed only) |
| free | `save_question_drafts` | `POST /v1/questions` (batch, all-or-nothing) |
| free | `save_scenario_draft` | `POST /v1/scenarios` |
| free | `update_question_draft` | `PATCH /v1/questions/<id>`, drafts only |
| free | `update_scenario_draft` | `PATCH /v1/scenarios` (server: draft/failed only) |
| free | `restore_question` | `POST /v1/questions/<id>/restore` (archived -> draft) |
| free | `restore_scenario` | `POST /v1/scenarios/<id>/restore` (archived -> draft; pools return on approve) |
| free | `server_draft_questions` | `POST /v1/draft/questions`; reads the source file itself |
| free | `server_draft_scenario` | `POST /v1/draft/chat` |
| confirmed | `approve_question` | `POST /v1/questions/<id>/approve` |
| confirmed | `unapprove_question` | `POST /v1/questions/<id>/unapprove` (impact-gated) |
| confirmed | `approve_scenario` | `POST /v1/scenarios/approve` (generates in the background; `confirm_few_variants` for computed problems) |
| confirmed | `unapprove_scenario` | `POST /v1/scenarios/<id>/unapprove` (impact-gated) |
| confirmed | `edit_live_question` | same PATCH, approved rows only (no format/tags) |
| confirmed | `tag_live` | `POST /v1/tags` |
| confirmed | `untag_live` | `DELETE /v1/tags` |
| confirmed | `archive_question` | `POST /v1/questions/<id>/retire` (draft or approved; impact-gated) |
| confirmed | `delete_question_draft` | `DELETE /v1/questions/<id>` (never-approved drafts only) |
| confirmed | `archive_scenario` | `POST /v1/scenarios/retire` (not while generating; impact-gated) |
| confirmed | `delete_scenario_draft` | `DELETE /v1/scenarios/<id>` (never-approved drafts only) |
| confirmed | `grow_scenario` | `POST /v1/scenarios/<id>/grow` (approved; `total` seeds, background) |

The agent-facing detail of each tool is its docstring; the working rules the
agent gets are `INSTRUCTIONS` in server.py.

## Adding a tool

Add it in server.py, then in `EXPECTED_TOOLS` in
[scripts/smoke.py](../scripts/smoke.py) and a row above. If it writes, it
must also go in `CONFIRMED_TOOLS` (server.py), in `CONFIRMED` in
[pi/wwapi-guard.ts](../pi/wwapi-guard.ts) with a case in
[pi/test-wwapi-guard.ts](../pi/test-wwapi-guard.ts), and every tool, free or
not, in `PROFILE_TOOLS` in pi_harness's `extensions/mcp-scope.ts` (and the
copy of that list in [pi/INSTALL.md](../pi/INSTALL.md)). Miss one and pi
either cannot see the tool or does not guard it.
