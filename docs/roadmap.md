# Roadmap

What is not built yet. Current tools: [tools.md](tools.md).

## Open items

Left over from the math-notation render test (2026-11-11). None needs a
wwMcp change. The test problem, on the WeBWorK dev server (six approved
questions, owner `mcptest`, tag `mathtest`, `q_mcptest_0030`-`0035`):

```perl
DOCUMENT();
loadMacros("PGstandard.pl", "wwapi.pl");
wwapi_problem("single_mean", kind => "state_hypotheses,tf,mc",
              tf => 4, mc => 2,
              concept_user => "mcptest", concept_tag => "mathtest");
ENDDOCUMENT();
```

- **Unicode fix not confirmed.** `wwapi.pl` 2026-11-11d should fix garbled
  non-ASCII text. Re-run the problem: the stems labelled `math test 2` and
  `math test 6` (and test 6's choices) should show real symbols (μ, α, √),
  not `Î¼`, `Î±`, `â`.
- **Hardcopy never checked.** The PDF view takes a different escape path
  (`_wwapi_tex_escape`); look at tests 1, 3, 4 and 5 (the LaTeX ones) there.
- **`q_dave_0064`** (approved, tag `ch7`, on dev) still reads
  `H0: mu = 50 against Ha: mu != 50`. It should use `\(H_0: \mu = 50\)` and
  `\(H_A: \mu \neq 50\)`. Owned by `dave`, so the `mcptest` key cannot edit
  it: fix it on the Concept questions page or with a `dave` profile.

## Later phases

- Practice-question scaffolds (draft via server, save onto the scenario,
  review gate, per-kind preview): `/v1/draft/scaffolds`, 409
  `scaffolds_need_review`, mark reviewed.
- Pool routes (`/v1/pools*`, `/v1/scenarios/<id>/pools`), saved-problems CRUD
  (`/v1/problems*`) and `/v1/library`.
- A tool over `POST /v1/problem-check` for concept pool sizes (not built when
  methods on questions landed, 2026-11-11).
- wwApi v0.5.x kinds (`labelled_props`, per-method `select`, generated
  hypotheses, two-way ANOVA preview plot): wwApi describes new kinds itself
  through `kind_shapes`; no wwMcp change needed once production sends it.
- Computed problems (wwApi method `computed`, `builder: "definition"`): tools
  to read the definition schema (`GET /v1/computed/schema?version=1`), preview,
  save, approve and grow a definition. Refused for now (see design.md,
  "Methods not built from fields").
- Delete `logic.KIND_HELP` once no supported wwApi predates `kind_shapes`.
- RPC librarian: a long-lived `pi --mode rpc` pool reader behind an
  `ask_librarian` tool, once pools or sessions outgrow the one-shot check.
- In-session activation (hidden server + a menu toggle) if `mcp-menu` returns.
- Hermetic wwApi for the smoke test (own db copy, own port).
- Digest mode for the pool subagent (coverage map before drafting).
