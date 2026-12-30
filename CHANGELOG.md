# Changelog

Notable changes to BondFoundry. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Desk risk, scenario and shift-ladder results include `settlement_date`, as price results already do (#286).
- Optional `unadjusted_accrual=True` on `QuantLibBondPricingEngine.price_bond` uses contractual coupon boundaries and Modified Following payments. The default is unchanged (#271).
- QuantLib parity test for the fixed-rate bond in QuantLib-SWIG's `bonds.py` example, under `packages/bondfoundry_engine/tests/parity/quantlib_examples/`; the parity doc now says which tolerance rows are tested (#271).

- Optional `bondfoundry-governed` stdio MCP server entry in `.mcp.json` (fails fast naming
  missing `DATABASE_URL` / `BONDFOUNDRY_ACTOR_ID` while keeping the `bondfoundry` desk server
  working), updated `scripts/ci/check_plugin.py` validation, and `llm:` actor setup docs in
  `documentation/integrations/agent-harnesses.md`
  ([#119](https://github.com/esploro-group/bondfoundry/issues/119)).
- `bondfoundry-finos market-access`: check the desk's pre-trade controls against carveout's `us-market-access` pack (SEC 15c3-5) and add the decision record to the evidence pack (#139).
- Added a plugin icon for Claude Code and Codex using the existing BondFoundry logo
  ([#116](https://github.com/esploro-group/bondfoundry/issues/116)).
- Per-`PolicyConfig` pluggable tool-tier registry (`tool_tiers:` in `policy.yaml`, `PolicyConfig.register_tools()`, `PolicyConfig.tier_for()`, `OpContext.from_config()`), fail-closed validation against lowering built-in tiers or conflicting duplicate registrations, and `tier_source` (`"built-in"` | `"config"`) on every gate `Decision` ([#146](https://github.com/esploro-group/bondfoundry/issues/146)).
- Built-in pricing conventions documentation (`documentation/concepts/pricing-conventions.md`),
  added to the Concepts navigation in `mkdocs.yml` and linked from
  `documentation/for-engineers/quantlib-parity.md`, detailing settlement, curves, day-count
  year fractions, accrued interest, annual YTM with worked semi-annual conversion, and
  central-difference risk ([#42](https://github.com/esploro-group/bondfoundry/issues/42)).
- `PolicyConfig.policy_sha256` computes the SHA-256 hex digest of the loaded policy YAML bytes
  and exposes it in `check_policy`, governed gate outcomes/envelopes, and nullable
  `audit_events.policy_sha256` (migration `014_audit_policy_sha256`). Canonical audit-chain
  hashing includes `policy_sha256` only when non-`None` so legacy rows stay verifiable
  ([#147](https://github.com/esploro-group/bondfoundry/issues/147)).
- `bootstrap_curve` on both MCP servers returns continuous zeros, discount factors and
  interval forwards from supplied par yields. Desk pricing, risk, scenarios and interpolation
  accept `par_curve` instead of zero nodes ([#26](https://github.com/esploro-group/bondfoundry/issues/26)).
- Desk MCP server (`bondfoundry-mcp --mode desk`): add read-only `batch_risk` tool (capped at
  500 positions per call, returning per-row analytics/errors and currency totals) backed by a
  shared `batch_risk` / `batch_risk_rows` helper in `bondfoundry.desk.analytics`
  ([#117](https://github.com/esploro-group/bondfoundry/issues/117)).
- Added tests for the 30/360 and 30E/360 month-end day-count rules
  ([#19](https://github.com/esploro-group/bondfoundry/issues/19)).
- Time-window `blackouts:` clause in the policy gate (`PolicyConfig.blackouts`,
  `BlackoutWindow`, `BlackoutEffect`, `PolicyReason.BLACKOUT`, `evaluate(..., now=...)`): blocks or
  holds T1+ actions during `[start, end)` with the window's name in the rule text, keeps the stricter
  of the tier-check and blackout outcomes, never blocks T0, and rejects `[]`, unknown effects, naive
  timestamps and `start >= end` at load time
  ([#148](https://github.com/esploro-group/bondfoundry/issues/148)).

### Changed

- Web UI moves to Vite 8.4 and `@vitejs/plugin-vue` 6.1, upgraded together
  for compatible peer dependencies (#332).
- Web UI moves to Tailwind CSS 4.3, configured CSS-first (`@theme` in `web/src/style.css`) with
  `@tailwindcss/postcss`; the v3 `rounded` utility becomes `rounded-sm` in the templates where
  Tailwind 4 renamed the scale (#332).
- Web UI moves to `pinia` 4.1 and `vue-router` 5.7, upgraded together; no `web/src` API
  changes were needed (#332).
- Web UI moves `marked` to 18.4. Nothing in the app imports `marked` or `dompurify` (the chat renders message text, not HTML), so there are no code changes and the bundle is byte-identical (#332).
- Web UI drops the unused `marked` and `dompurify` dependencies: nothing in the app imports them and chat renders text, not HTML, so the bundle is unchanged (#332).
- The curve rate lookup and mock curve generation routes resolve the caller through `ActorDep`, like the other curve routes, and a test checks every curve route does.
- README quickstart pins the valuation date so the example prices are reproducible, marks the Claude Code step optional, and says the policy check is a dry run ([#255](https://github.com/esploro-group/bondfoundry/issues/255)).
- The engine, worker and agent images run as UID/GID 1000 and the web image as unprivileged
  nginx, now on port 8080 instead of 80. They also start under an arbitrary UID in group 0 and with a
  read-only root filesystem (`/tmp` as tmpfs). In `docker-compose.yml` the agent's session
  database moves from `./data` to the `agentdata` volume; see
  [`deploy/README.md`](deploy/README.md#container-user-and-writable-paths) to keep existing sessions
  ([#67](https://github.com/esploro-group/bondfoundry/issues/67)).
- US corporate and municipal bonds now settle T+1, as they have since 28 May 2024
  (SEC Rule 15c6-1 as amended; MSRB Rule G-15), instead of T+2 from the `USD-CORP`
  and `USD-MUNI` sector overrides. This changes numbers: priced without an explicit
  `settlement_date`, they settle one business day earlier and carry one day less of
  accrued interest ([#122](https://github.com/esploro-group/bondfoundry/issues/122)).

### Fixed

- The desk QuantLib cross-check prices bonds longer than a year with a flat yield, instead of returning "time is past max curve time" (#10).
- bondfoundry-notifications decodes the `framework_ref` and `request_payload` JSONB columns, so Slack and Teams messages render without an `AttributeError` (#311).
- bondfoundry-fix-acceptor rejects a zero, negative or non-finite approval poll interval and a bad port value with a clear error (#290).
- bondfoundry-eval records a failed or timed-out request as a failed case and still writes the report, instead of aborting the whole run (#315).
- The position summary and position detail endpoints return 422 for a badly formed as_of date, instead of 500 (#320).
- `bondfoundry-finos coverage` and `catalog-coverage` reject non-finite or out-of-range `--threshold` values. Negative values and NaN can no longer pass the coverage gate (#321).
- GET /api/v1/curves/ applies every filter it accepts (currency, date_from, date_to, source) together with offset, instead of silently ignoring some of them (#316).
- The bondfoundry-notifications README example for registering a channel and dispatching an event now runs against the current API (#312).

- RedisMessageBroker acknowledges a handled message by its stream id instead of its UUID, so handled messages no longer stay in the consumer group's pending list (#305).
- OTEL_TRACE_SAMPLE_RATIO now sets the trace sampler; a value that is not a number between 0 and 1 logs a warning and falls back to 1.0 instead of being ignored or stopping startup (#302).
- `ScenarioRequest` (`/pricing/scenario`) and `ScenarioAnalysisRequest` (`/reports/scenario`) now reject unsupported `shift_type` values and `shift_type="custom"` without non-empty `custom_shifts` with HTTP 422 ([#300](https://github.com/esploro-group/bondfoundry/issues/300)).
- `bondfoundry-desk batch`: a `.xls` positions file gets a clear "save as .xlsx or .csv" error instead of a traceback about `xlrd`. The CSV and batch guide no longer lists `.xls` as supported (#276).
- Eval `report.json` includes each result's `framework_ref`, so `bondfoundry-finos coverage` maps cases to risks and controls instead of reporting every case as unmapped ([#296](https://github.com/esploro-group/bondfoundry/issues/296)).
- The eval latency scorer fails a case whose `max_ms` is not a finite number greater than zero, instead of crashing the run or silently passing an infinite budget ([#294](https://github.com/esploro-group/bondfoundry/issues/294)).
- FX providers and `convert_to_usd` match currency codes case-insensitively, so `"eur"` finds a EUR rate and `"usd"` is treated as USD ([#292](https://github.com/esploro-group/bondfoundry/issues/292)).
- FIX load_sessions rejects an allowed_tools value that is not a list of tool names, instead of splitting a string into letters ([#289](https://github.com/esploro-group/bondfoundry/issues/289)).
- POST /curves/generate-mock keeps base_rate=0 instead of falling back to the 3% default, and rejects a non-finite base_rate ([#285](https://github.com/esploro-group/bondfoundry/issues/285)).
- `bondfoundry-desk fix build` rejects a zero, negative or non-finite quantity, a negative or non-finite price and an invalid ISIN, instead of building an order `fix validate` rejects ([#277](https://github.com/esploro-group/bondfoundry/issues/277)).
- `bondfoundry-desk fix validate` now reports the first non-ASCII character and its position
  instead of a Python codec error (#278).
- `bondfoundry-desk batch`: `--out` with an unsupported extension (such as `.xls` or `.txt`) is rejected before pricing, instead of silently writing CSV ([#275](https://github.com/esploro-group/bondfoundry/issues/275)).
- FIX gateway: above-materiality orders now join the agent service's approval queue and get
  their final `ExecutionReport` (`Filled` or `Rejected`) once a human decides. Approval
  envelopes from the governed MCP tools carry an `approval_id`, also on the
  `APPROVAL_REQUESTED` audit row; the PendingNew report quotes it in `Text (58)`. The agent
  service adds `POST /approvals` (queue an engine-signed envelope, checked against the arguments
  it will rerun) and `GET /approvals/{id}`, and keeps the rerun's result on the approval.
  `bondfoundry-fix` now declares `anyio`
  ([#136](https://github.com/esploro-group/bondfoundry/issues/136)).
- `MockCurveProvider` with a zero slope now gives a flat curve at every tenor, including beyond
  10 years ([#240](https://github.com/esploro-group/bondfoundry/issues/240)).
- `A2ARouter.register` raises `A2AProtocolError` when `session_id` is already registered instead of silently replacing the peer queue and tenant; callers must `unregister` first ([#244](https://github.com/esploro-group/bondfoundry/issues/244)).
- Desk `verify_audit_chain` now fails verification with a clear reason when an audit row id is missing or not an integer, instead of sorting string ids as text or raising a bare error ([#243](https://github.com/esploro-group/bondfoundry/issues/243)).
- Eval `run_battery` raises a clear `ValueError` for a `concurrency` that is not a positive integer, instead of hanging forever on `0` or failing with asyncio's own error on a negative value ([#245](https://github.com/esploro-group/bondfoundry/issues/245)).
- `SessionAggregateLedger` now raises `ValueError` when `window_seconds` is zero, negative,
  NaN, infinite, a bool or not a number (on construction or reassignment), instead of silently
  switching off split-trade materiality aggregation.
- Eval `load_battery` raises a clear `ValueError` naming the file for an empty battery, a missing `cases` list, or a duplicate case id ([#226](https://github.com/esploro-group/bondfoundry/issues/226)).
- Tool allow-list (`AllowedToolSet.is_allowed`) matches exact tool names, or the bare name only under BondFoundry's own `mcp__bondfoundry__` prefix.
- `verify_agent_chain` reports a missing database, table or hash as a failure, and opens the agent store read-only so it never creates a database file. A table without `prev_hash` / `row_hash` columns is reported as not hash-chained yet (`chained=False`, `status="not_chained"`) instead of as a failure. `bondfoundry-finos verify-chain` prints this as a separate line and exits zero for it; a missing agent store now fails when `--side` is given explicitly.
- MCP schema validation enforces date formats (`as_of`, `trade_date`, `settle_date`) and rejects a zero `create_trade` quantity.
- FIX `ExecutionReport` writes quantities and prices as plain decimals, so an order sent as `38=1e6` is echoed as `1000000` instead of `1E+6` ([#225](https://github.com/esploro-group/bondfoundry/issues/225)).
- FIX order router rejects a malformed `TransactTime (60)` or `SettlDate (64)` instead of reading only its first 8 characters or booking without the requested settlement date ([#232](https://github.com/esploro-group/bondfoundry/issues/232)).
- `MockCurveProvider` keeps a zero `base_rate` or `slope` instead of replacing it with the default, so a flat or zero-rate mock curve and a shift that lands on zero now work ([#231](https://github.com/esploro-group/bondfoundry/issues/231)).
- `enrich_framework_ref` no longer adds cross-framework ids to the caller's `cross_refs` lists; it now returns a fully separate copy as documented ([#233](https://github.com/esploro-group/bondfoundry/issues/233)).
- `A2APeer` rejects a zero or negative `max_pending` instead of creating an inbox with no size limit ([#227](https://github.com/esploro-group/bondfoundry/issues/227)).
- `InstrumentCreate` rejects a `maturity_date` on or before `issue_date` ([#228](https://github.com/esploro-group/bondfoundry/issues/228)).
- Notifications: Slack and Teams renderers treat a single-string `risks_addressed` as one entry instead of comma-separated letters ([#220](https://github.com/esploro-group/bondfoundry/issues/220)).
- Eval accuracy scorer treats single-string `tools`, `contains`, and `forbidden` fields as one-item lists instead of splitting them into single characters ([#219](https://github.com/esploro-group/bondfoundry/issues/219)).
- `load_policy_config` treats a single-string `llm_blocked_tools` (top level or per portfolio) as one tool instead of a set of letters, and rejects non-string entries ([#218](https://github.com/esploro-group/bondfoundry/issues/218)).
- A `custom` scenario shift without a `term_structure` is rejected instead of being run silently as a parallel shift ([#206](https://github.com/esploro-group/bondfoundry/issues/206)).
- Added tests for the notification key loader (`_get_key`) error paths and the audit-to-notification `kind_for_event` mapping ([#212](https://github.com/esploro-group/bondfoundry/issues/212)).
- FIX gateway: a NewOrderSingle with a non-ASCII byte in any field now gets a BusinessMessageReject (j) instead of closing the session with an unhandled UnicodeDecodeError ([#210](https://github.com/esploro-group/bondfoundry/issues/210)).
- `CashflowEngine.calculate_frn_coupon` rejects a non-floating instrument instead of silently returning its fixed coupon, and now has unit tests ([#207](https://github.com/esploro-group/bondfoundry/issues/207)).
- `SessionAggregateLedger.contribute_and_check` now rejects negative, NaN and infinite notionals with `ValueError` instead of lowering or poisoning the running total ([#211](https://github.com/esploro-group/bondfoundry/issues/211)).
- `BondPricingEngine.price_from_yield` rejects a yield at or below -100%, NaN or Infinity
  with a clear `ValueError` instead of a bare `decimal` error or a validation error on the
  result ([#205](https://github.com/esploro-group/bondfoundry/issues/205)).
- Eval coverage reporter treats a string `risks_addressed` or `controls` in a case's
  `framework_ref` as a one-item list instead of splitting it into single characters, and
  raises a clear `ValueError` naming the case and field when either value is not a string
  or a list of strings ([#202](https://github.com/esploro-group/bondfoundry/issues/202)).
- Eval policy scorer rejects empty, whitespace-only, and non-string `deny` reasons with
  `"deny must be a non-empty string"` instead of matching unconditionally or raising
  `AttributeError` ([#200](https://github.com/esploro-group/bondfoundry/issues/200)).
- Eval robustness scorer treats a string `refusal_contains` or `forbidden_tools` as a
  one-item list instead of splitting it into single characters, and fails the case with
  a clear note when either field is not a list of strings
  ([#191](https://github.com/esploro-group/bondfoundry/issues/191)).
- The policy gate evaluates a built-in tool at no lower than its registered tier, even
  when the caller's `OpContext` names a lower one.
- `SessionMapping` (and so `load_sessions`) rejects a sessions list that maps the same
  `(SenderCompID, TargetCompID)` pair twice, instead of silently keeping the last entry.
- The policy gate sizes a trade by the magnitude of its notional, and the MCP `create_trade` and `upload_trades_csv` tools reject a quantity or price that is negative, non-numeric, NaN or infinite before the gate runs. FIX `NewOrderSingle` validation applies the same rule to OrderQty (38) and Price (44).
- `bondfoundry_finos.mapping.render_markdown([])` now renders zero status counts and an empty
  table instead of falling back to the full `MAPPING`; only `None` (or omitting `rows`) uses
  `MAPPING` (#190).
- `load_sessions` treats an empty sessions file as no sessions instead of raising
  `AttributeError`, and a session entry missing a required key raises `ValueError`
  naming the key and the file instead of a bare `KeyError` (#192).
- `bondfoundry_finos.badges.render_badge` now XML-escapes `label` and `value` before
  inserting them into the SVG template (keeping width calculations based on the unescaped
  text), so characters like `&`, `<`, and `>` produce well-formed SVGs (#189).
- Eval latency scorer now decays smoothly from `0.5` at `max_ms` to `0.0` at `2 * max_ms` instead of jumping to `0.999` just over budget (#181).
- Eval accuracy scorer matches expected tool names by exact bare or MCP-prefixed name (`.split("__")[-1] == required`) instead of `.endswith()`, so `check_policy` no longer satisfies `policy` (#182).
- `convention_for_currency` upper-cases and strips `currency` and `sector` before lookup, so
  `sector="corp"` no longer silently falls back to the plain USD convention and `"usd"` resolves
  instead of raising `KeyError` (#183).
- Notifications `DispatchResult.ok` now treats any HTTP `2xx` status (`200 <= status_code < 300`) with no transport error as successful instead of only `200`, so `202 Accepted` and `204 No Content` webhook responses are no longer misreported as failures (#184).
- `bondfoundry-desk` reports invalid tools, dates and numbers in one line instead of a traceback, and explains how to install missing Excel and Parquet dependencies (#18).
- Settlement date helpers treat a `datetime` input as its calendar day, so holiday calendars are no longer skipped and `add_business_days` / `settlement_date` return a plain `date` (#175).
- Desk `aigf_lookup` matches AIGF ids exactly, so `AIR-SEC-2` no longer returns `AIR-SEC-24` and `AIR-PREV-1` returns no rows; an empty or blank query raises `ValueError: query must not be empty` (#177).
- Desk `risk`, `scenario` and `shift_ladder` reject non-finite `notional` values (`NaN`, `Infinity`) with `ValueError: notional must be a finite number, got ...`, matching `batch_risk_rows` (#168).
- Desk `interpolate` raises `ValueError: tenor_years must be finite and positive` for a zero, negative, `NaN` or `Infinity` tenor, instead of returning a discount factor above 1 or failing with a bare `decimal.InvalidOperation` (#169).
- Desk `shift_ladder` rejects boolean, fractional and duplicate entries in `shifts_bp` with a `ValueError`, and the `run_shift_ladder` MCP tool rejects JSON booleans and floats for that field (#170).
- Interpret desk zero rates as annually compounded in the QuantLib cross-check. Direct adapter callers still default to continuous compounding (#164).
- Desk batch rows with a non-numeric or `nan` `notional`, `coupon_pct` or `face_value` report which column and value were wrong, instead of pricing to `NaN` or failing with a bare `decimal.InvalidOperation` (#158).
- Desk `yield_from_price` rejects a clean price that is zero, negative or not finite, instead of returning a meaningless yield or a bare `decimal.InvalidOperation` (#161).
- Desk `MarketInput` rejects zero-curve nodes that repeat a tenor, instead of silently using whichever node came first (#157).
- Desk `shift_ladder` and the `run_shift_ladder` MCP tool reject an empty `shifts_bp` list instead of silently returning the default -100bp to +100bp ladder (#162).
- The audit-chain hash construction is now documented exactly as implemented,
  `sha256(prev_hash + "|" + canonical_json(row_minus_hashes))` hashed as UTF-8,
  in the `chain.py` docstring and the FINOS audit docs; the previous
  `prev_hash || canonical_json(...)` notation omitted the literal `|` separator,
  so a third-party verifier following it computed a different hash. A worked
  example with a hard-coded expected hash pins the construction in tests
  ([#149](https://github.com/esploro-group/bondfoundry/issues/149)).
- The credit-risk-analyst skill's frontmatter now parses as YAML, and the plugin check
  loads every skill and command frontmatter with `yaml.safe_load`
  ([#150](https://github.com/esploro-group/bondfoundry/issues/150)).
- The policy gate's session-aggregate ledger (the running total that stops an order split
  into small trades from avoiding approval) is now kept in Postgres
  (`policy_ledger_entries`, migration `013_policy_ledger`) by the new
  `bondfoundry.policy_ledger.SqlLedgerStore`. Before, it lived in each process's memory, so
  with the reference deployment's 2 to 10 API replicas, or after a restart, each process
  started from its own empty total. The store adds and sums under a per-key Postgres
  advisory lock, so concurrent calls cannot both miss each other's contribution. It is the
  default; `BONDFOUNDRY_LEDGER_STORE=memory` keeps the in-process store for single-process
  dev and logs a warning with more than one worker or outside `dev`. Run migrations before
  upgrading.
- REST trade routes (`POST /api/v1/trades/`, `/trades/bulk`, `/trades/upload-csv`) now run
  every trade, and every bulk or CSV row, through the same policy gate as the MCP
  `create_trade` and `upload_trades_csv` tools. Before, they checked only tenant and
  portfolio. A held trade is not booked and returns `202` with an `approval_id` and the
  signed envelope (bulk and CSV list held rows under `held`); a denied trade returns `403`
  with the policy clause; each gate decision writes its audit row. Callers now need a
  `trader` grant on the portfolio, and humans above the rationale threshold send a
  `rationale` field (or CSV column). Each row counts toward the session-aggregate ledger,
  and a human whose window total crosses materiality now needs a rationale, as a single
  above-materiality trade does.
- FIX acceptor (`bondfoundry_fix/order_router.py`): orders now reach the governed
  `create_trade` tool. The router posted plain JSON to `/tools/call`, which the engine
  does not serve, and treated an unrecognised 200 as accepted. It now speaks MCP
  streamable HTTP at `/mcp` (`BONDFOUNDRY_MCP_URL`, default `http://localhost:8001/mcp`),
  reads the booked trade, signed approval envelope or policy denial from the tool result,
  and rejects the order on any transport, protocol or unrecognised response. Approval
  resolution calls the agent service's `POST /approvals/{id}/resolve`
  (`BONDFOUNDRY_FIX_APPROVALS_URL`, default `http://localhost:9000`). New tests run the
  router against the governed server and the agent service in-process
  ([#6](https://github.com/esploro-group/bondfoundry/issues/6)).
- FINOS AIGF mapping (`bondfoundry_finos/mapping.py`, rendered to
  `documentation/for-finos/aigf-mapping.md`): every row now cites real eval case ids from
  the batteries (for example `pol-032`, `rob-001`) in place of 32 ids that did not exist,
  and each cited case carries the row's AIGF id in its `framework_ref`. AIR-OP-14 cites no
  case and says why. The AIR-OP-16 fairness row no longer cites the non-existent
  `governance/fairness.py` and says there is no code behind it; the append-only audit and
  approvals rows now name their real files. New tests in `test_mapping.py` fail if a mapped
  case id or primitive file does not exist
  ([#7](https://github.com/esploro-group/bondfoundry/issues/7)).
- Agent role prompts (`packages/bondfoundry_agent/src/bondfoundry_agent/skills/*.md`): remove
  references to unimplemented `flag_exception` tool and non-existent `bondfoundry://` URIs,
  explicitly mark unwired roles (`credit_risk_analyst.md`, `mnpi_compliance_reviewer.md`,
  `treasury_ops.md`), and add a drift test against the MCP server tool/resource registries
  ([#115](https://github.com/esploro-group/bondfoundry/issues/115)).
- `SessionAggregateLedger.reset()` raises `ValueError` instead of clearing every actor's
  ledger when given only an actor or only a portfolio
  ([#137](https://github.com/esploro-group/bondfoundry/issues/137)).
- Validate non-negative integer inputs in add_business_days ([#176](https://github.com/esploro-group/bondfoundry/issues/176)).
- `validate_new_order_single` checks that `Symbol (55)` is a well-formed ISIN with a valid
  Luhn check digit instead of only a 12-character string
  ([#247](https://github.com/esploro-group/bondfoundry/issues/247)).
- StaticCSVCurveProvider raises an error naming the file and line for a bad row, instead of logging and dropping every curve in the file(#284)

### Security

- Every secret (`DATABASE_URL`, `BONDFOUNDRY_SESSION_SECRET`, `BONDFOUNDRY_ENVELOPE_SECRET`,
  `BONDFOUNDRY_OIDC_CLIENT_SECRET`, `ANTHROPIC_API_KEY`, `BONDFOUNDRY_NOTIFICATIONS_KEY`)
  can be read from a mounted file named by `<NAME>_FILE`; the file wins when both are set,
  and a missing, unreadable or empty file stops the service instead of falling back. Engine
  and agent settings hold secrets as `SecretStr`, so they stay out of `repr` and logs.
  `BONDFOUNDRY_ENV=prod` now refuses the built-in `DATABASE_URL` or any URL with the stock
  `postgres` password. `deploy/kubernetes/secret.yaml` is removed: `kubectl apply -k
  deploy/kubernetes/` no longer creates a Secret with placeholder values, and the API,
  worker and migration manifests mount `bondfoundry-secrets` as files (`fsGroup: 1000`).
  Create that Secret yourself; see `deploy/kubernetes/examples/secrets/` and
  `documentation/operations/secrets.md`
  ([#60](https://github.com/esploro-group/bondfoundry/issues/60)).
- The reports and positions REST endpoints are now scoped to the caller's tenant and
  portfolio role ([#3](https://github.com/esploro-group/bondfoundry/issues/3)). Reading or
  listing another tenant's report, or naming another tenant's portfolio, returns 404.
  Endpoints that name a portfolio need the viewer role on it to read, and the trader role to
  run an EOD valuation, scenario or shift ladder; without a grant they return 403.
  `DELETE /api/v1/reports/{id}` is removed: it deleted any tenant's report without a role
  check or an audit row. EOD, scenario and shift-ladder runs now record the portfolio's
  tenant on the report they write; before, they failed on the `reports.tenant_id` column.
- The governed MCP server's HTTP transport can now authenticate its callers
  ([#1](https://github.com/esploro-group/bondfoundry/issues/1)). With
  `BONDFOUNDRY_MCP_AUTH_TOKEN` set, every path except `/healthz` needs
  `Authorization: Bearer <token>` (constant-time comparison) before `X-Actor-Id` and
  `X-Tenant-Id` are read; the agent service and the FIX gateway send the token when it is
  set. `bondfoundry-mcp --mode governed` refuses to listen on a non-loopback address without
  a token unless `BONDFOUNDRY_ENV=dev`. The `human:demo-user` fallback for requests with
  no identity headers now needs an explicit `BONDFOUNDRY_MCP_DEV_DEMO_IDENTITY=true` (dev
  only), and an unauthenticated HTTP transport no longer auto-provisions `human:*` actors.
  The stdio transport is unchanged.

## [0.3.0] - Unreleased (not yet tagged)

### Added

- A governed fixed-income desk with a tiered policy gate, portfolio materiality limits,
  HMAC-signed approval envelopes, dual-human approval for destructive actions, and an
  append-only, hash-chained audit log.
- Bond pricing, yield and spread measures, DV01 and key-rate risk, curve interpolation and
  scenarios, cashflows, and optional QuantLib cross-checks.
- Desk and governed MCP servers, a batch-risk CLI, an engine REST API, a Claude-backed
  agent service, and a Vue workspace with positions, audit history, and an approvals queue.
- A FIX 4.4 order gateway, Slack and Microsoft Teams approval notifications, integration
  examples, and an evaluation harness for accuracy, policy, robustness, and latency.
- FINOS AI Governance Framework v2.0 mapping, coverage checks, cross-framework references,
  chain verification, and auditor evidence-pack tooling.
- A Claude Code and Codex plugin served from this repository (`.claude-plugin/`, `.mcp.json`):
  the desk MCP server over stdio, three skills (`bond-quant-analyst`, `credit-risk-analyst`,
  `mnpi-compliance-reviewer`) and `/bondfoundry:doctor`. The agent service's role prompts now
  share their rules with the skills; `make skills-sync` copies them and a test fails on drift.
  See `documentation/integrations/agent-harnesses.md`.
- Document the public interfaces, CI compatibility matrix and upgrade steps.
  Pull requests changing `packages/`, `web/` or `config/` now require an
  Unreleased entry unless labelled `skip-changelog` (#65).

### Changed

- ECB euro area yield curves use the published continuously compounded spot rates for
  discounting ([#36](https://github.com/esploro-group/bondfoundry/issues/36)). Curves stored
  before this change retain their old PAR tag and annual-compounding semantics; re-ingest ECB
  observations to replace them with the SPOT series.
- Engine and agent APIs report their respective package versions (#21).
- API trade and curve responses return full ISO 8601 `created_at` timestamps rather than
  dates (#80, #81).
- The built-in engine, the REST pricing API and the desk tools now settle a bond on its
  currency's lag and holiday calendar from the conventions table the QuantLib backend uses,
  instead of two weekdays for every currency
  ([#44](https://github.com/esploro-group/bondfoundry/issues/44)). This changes numbers:
  USD and GBP bonds now settle one business day after the valuation date, so when no
  `settlement_date` is given they carry one day less of accrued interest, and their prices,
  yields and risk figures move with it. Every currency now also skips its calendar's
  holidays. A currency outside the table (for example AUD) now raises an error instead of
  settling T+2; the REST API returns 422 and asks for an explicit `settlement_date`.

### Fixed

- FIX acceptor (`bondfoundry_fix/order_router.py`): orders now reach the governed
  `create_trade` tool. The router posted plain JSON to `/tools/call`, which the engine
  does not serve, and treated an unrecognised 200 as accepted. It now speaks MCP
  streamable HTTP at `/mcp` (`BONDFOUNDRY_MCP_URL`, default `http://localhost:8001/mcp`),
  reads the booked trade, signed approval envelope or policy denial from the tool result,
  and rejects the order on any transport, protocol or unrecognised response. Approval
  resolution calls the agent service's `POST /approvals/{id}/resolve`
  (`BONDFOUNDRY_FIX_APPROVALS_URL`, default `http://localhost:9000`). New tests run the
  router against the governed server and the agent service in-process
  ([#6](https://github.com/esploro-group/bondfoundry/issues/6)).
- `bondfoundry-engine` now depends on `sqlalchemy[asyncio]`, so an unlocked install
  (`uv tool install`, `pip`) that resolves SQLAlchemy 2.1 gets `greenlet` and
  `bondfoundry-mcp` starts.
- ECB euro area yield curves now use the published continuously compounded spot
  rates for discounting ([#36](https://github.com/esploro-group/bondfoundry/issues/36)).
  Curves stored before this change keep their old PAR tag and annual-compounding
  semantics; re-ingest ECB observations to replace them with the SPOT series.
- Engine and agent APIs now report their respective package versions (#21).
- Kubernetes manifests now set `BONDFOUNDRY_ENV` to `prod` or `staging`, disabling the
  development demo actor fallback. Update external secrets to supply
  `BONDFOUNDRY_SESSION_SECRET` in place of `SECRET_KEY`
  ([#35](https://github.com/esploro-group/bondfoundry/issues/35)).
- Trade and curve responses now return `created_at` as a full ISO 8601 timestamp instead of a
  date. This fixes HTTP 500 errors when validating trades created at non-midnight times and
  preserves the creation time for curves
  ([#81](https://github.com/esploro-group/bondfoundry/issues/81)).
- Bond risk calculations preserve precision until final price rounding (#46), and fixed-income
  calculations use the corrected day-count, discount-curve, spread, and asset-swap conventions
  (#37, #47, #48, #50, #51, #52, #53).
- Position queries are tenant-scoped, and plain list requests no longer require optional query
  models (#76, #78).

### Security

- `PositionRepository.upsert_position` now requires a keyword-only `tenant_id` argument and scopes position lookups, creates, and updates by tenant, backed by a `(tenant_id, portfolio_id, isin, as_of)` unique constraint in migration `012_position_tenant_unique` ([#79](https://github.com/esploro-group/bondfoundry/issues/79)). Trade endpoints resolve the owning tenant from the portfolio row rather than request input.
- Invalid `BONDFOUNDRY_ENV` values now fail at startup. Use exactly `dev`, `staging`, `prod`
  or `production` (an alias for `prod`). An unset variable still defaults to `dev`
  ([#84](https://github.com/esploro-group/bondfoundry/issues/84)).
- The engine REST API resolves a human actor's tenant from an existing actor row, a verified
  OIDC claim, or the configured single-tenant default. A client-supplied tenant is only a
  consistency check (#61).
- The demo actor fallback is disabled in production and staging deployments (#35).

### Upgrading

- Back up PostgreSQL and apply the engine Alembic migrations before starting the new services.
  Docker Compose runs its one-shot `migrate` service; Kubernetes deployments must run
  [`deploy/kubernetes/migration-job.yaml`](deploy/kubernetes/migration-job.yaml) and wait for
  it to complete before rollout.
- Set `BONDFOUNDRY_SESSION_SECRET` in place of `SECRET_KEY`. Set `BONDFOUNDRY_ENV` to the
  intended environment; use `prod` or `staging` for deployed environments (#35).
- Re-ingest ECB observations if stored curves should use the corrected SPOT discounting
  convention (#36).
