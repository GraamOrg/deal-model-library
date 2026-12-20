# GNMA 2024-046: a run file the engine refuses

This is not a tied model, and it is not filed under `deals/`. It is the run of GNMA 2024-046 as
harmony's agency pipeline builds it (branch `claude/agency-code-readers-switch`, b54103722). It
was posted to engine `rusted26/graam-flows:2026.12.20-160bfc0`, and it is kept for whoever fixes
the engine side.

- `run.json`: a graam-flows run file of one scenario. It holds the collateral request (the engine
  answered 200) and the waterfall request, both as harmony posted them.
- `engine_response.json`: the engine's refusal of the waterfall request (HTTP 400).

The engine refuses the deal with "ComposableStructure requires INTEREST step in waterfall".
GNMA 2024-003, 2024-131 and 2025-042 fail the same way.

Suspected cause: group 1 holds only interest-only classes. It also gets the zero-balance residual
classes R12 and RR, because an unnamed class defaults to the main group. Group 1 then counts as
funded, but its balance is 0, so the interest rules break and no interest is payable.
