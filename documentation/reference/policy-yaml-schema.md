---
description: Reference for the config/policy.yaml schema.
---

# policy.yaml schema

```yaml
# ---- Global defaults --------------------------------------------------
materiality_usd: 1000000              # T2 routes to HITL above this
require_rationale_above_usd: 250000   # humans must record rationale above this
llm_blocked_tools: []                 # tools the LLM may never invoke

# ---- Per-portfolio overrides ----------------------------------------
portfolios:
  <tenant>:<portfolio>:
    materiality_usd: 250000           # overrides the global default
    require_rationale_above_usd: 50000
    llm_blocked_tools: [create_trade] # tool blocklist for this portfolio

# ---- Tool tiers (optional per-config registry) ----------------------
tool_tiers:
  place_order: T2                       # register a custom tool
  list_positions: T1                    # raising a built-in tier is allowed (lowering fails)

# ---- Time-window blackouts ------------------------------------------
blackouts:
  - name: FOMC 2027-01                  # required; quoted in the decision's rule text
    start: 2027-01-27T18:00:00Z         # required; timezone-aware ISO-8601 (naive is rejected)
    end: 2027-01-28T20:00:00Z           # required; must be after start
    tools: [create_trade]               # omitted or "*" / ["*"] means every tool
    portfolios: ["*"]                   # omitted or "*" / ["*"] means every portfolio
    effect: deny                        # deny | require_approval (required)

# ---- Verbatim clause text -------------------------------------------
clauses:
  <PolicyReason>:
    rule_text: "Sentence the auditor reads."
    rule_source: "policy.yaml#/clauses/<PolicyReason>"
```

`<PolicyReason>` is one of: `SOD_SAME_ACTOR`, `TENANT_SCOPE_VIOLATION`, `PORTFOLIO_ACCESS_DENIED`, `INSUFFICIENT_ROLE`, `MATERIALITY_OVER_THRESHOLD`, `LLM_BLOCKED_TOOL`, `DESTRUCTIVE_REQUIRES_HUMAN`, `DESTRUCTIVE_REQUIRES_DUAL_HITL`, `MISSING_RATIONALE`, `BLACKOUT`.

Missing reasons fall back to the built-in default text from `bondfoundry_policy.clauses.DEFAULT_CLAUSE_TEXT`.

## Blackout windows

A `blackouts:` entry blocks (or holds) actions while the gate's clock is inside the window. The window is `[start, end)` — **start inclusive, end exclusive**. Both endpoints must carry a timezone offset (`Z`, `+09:00`, ...); instants in different offsets compare correctly. A naive timestamp, `start >= end`, an unknown `effect`, an unknown key, an explicit empty selector (`tools: []` / `portfolios: []`) or a missing `name` fails at load time.

Semantics when a window applies:

- T0 reads are never blocked; the window is checked for T1 and above, **after** the tier checks.
- The blackout is merged with the tier-check outcome and only the stricter result survives: `Deny > RequireDualHumanApproval > RequireHumanApproval > Allow`. A tier-check `Deny` or `RequireDualHumanApproval` is never downgraded to a blackout's `require_approval`; an equal-severity blackout leaves the tier-check outcome and its clause in place.
- `deny` beats `require_approval` when several windows match; the first matching window in configuration order breaks ties of the same severity.
- A matched window emits `PolicyReason.BLACKOUT` with the window's name and timestamps in `rule_text`, and `rule_source: policy.yaml#/blackouts/<i>` pointing at that entry.
- The gate checks `evaluate(..., now=...)`; `now` must be timezone-aware. When `now` is omitted and a window is configured, the gate reads the current UTC time. Callers that need reproducible decisions (replay, tests) pass `now` explicitly.
- A dynamic `blackout_source` hook (windows from an external calendar service) is not part of this schema yet; it is planned as a follow-up.
