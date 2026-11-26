# Authoring workflow

How an authoring session is meant to run. Start it with `pi-wwapi [dev|prod]`
(wiring: [pi/INSTALL.md](../pi/INSTALL.md)). The agent gets the same rules,
in agent form, as `INSTRUCTIONS` in [server.py](../src/wwmcp/server.py);
who may write a batch is in [design.md](design.md#shape).

## Working rules for the orchestrator

- **Review, then save.** A question or scenario can be deleted only while it
  is a never-approved draft, so a saved reject is clutter or a confirm
  prompt. Candidates stay in chat (or a local `.md` for big batches) until
  Dave accepts them. Scenarios are shown as rendered previews: every framing
  for a focus method, the one text for a single-framing method.
- **Saved-problem shortfall.** `confirm_short` is the refusal's
  `confirm_token`, sent only after the instructor has seen that refusal's
  findings (or been told the impact is unknown). Mechanics:
  [design.md](design.md#saved-problem-impact-check-and-confirm_token).
- **Read before drafting.** `list_pools` first; reuse an existing tag spelling.
  A new tag needs Dave's confirmation in chat. Before drafting into an existing
  tag, check the pool for repeats.

## Pool check subagent

One-shot, read-only allowlist of the two list tools (`list_questions`,
`list_pools`), on the fast local model with thinking off (`gamma:off` on
Dave's fleet); the model is set per install in the copied agent file. Given candidates + tag, it returns per candidate
new / overlaps `<id>` with the stem quoted / related. It reports, never
drops. T/F negations count as overlap. The prompt is
[pi/pool_checker.md](../pi/pool_checker.md); it inherits `WWMCP_PROFILE`, so
it reads the same wwApi as its parent.
