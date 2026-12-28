-- agent.db schema. The agent service owns this DB; the engine never reads it.
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sessions (
  id              TEXT PRIMARY KEY,
  human_actor_id  TEXT NOT NULL,
  llm_actor_id    TEXT NOT NULL,
  tenant_id       TEXT NOT NULL,
  portfolio_ids   TEXT NOT NULL DEFAULT '[]',  -- JSON list of portfolio ids the session is scoped to
  model           TEXT NOT NULL,
  created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chat_messages (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id    TEXT NOT NULL REFERENCES sessions(id),
  role          TEXT NOT NULL CHECK(role IN ('user','assistant','tool_use','tool_result','system')),
  content_json  TEXT NOT NULL,
  ts            TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_chat_session_ts ON chat_messages(session_id, ts);

CREATE TABLE IF NOT EXISTS agent_traces (
  id                     INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id             TEXT NOT NULL REFERENCES sessions(id),
  turn_number            INTEGER NOT NULL,
  kind                   TEXT NOT NULL,        -- agent_turn | mcp_tool_call | mcp_resource_read
  tool_name              TEXT,
  latency_ms             REAL NOT NULL,
  cache_read_tokens      INTEGER,
  cache_creation_tokens  INTEGER,
  input_tokens           INTEGER,
  output_tokens          INTEGER,
  ts                     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_traces_session_turn ON agent_traces(session_id, turn_number);
CREATE INDEX IF NOT EXISTS idx_traces_kind ON agent_traces(kind);

CREATE TABLE IF NOT EXISTS pending_approvals (
  id                       TEXT PRIMARY KEY,
  session_id               TEXT NOT NULL REFERENCES sessions(id),
  tool                     TEXT NOT NULL,
  portfolio_id             TEXT,
  reason                   TEXT NOT NULL,
  envelope_json            TEXT NOT NULL,
  tool_args_json           TEXT NOT NULL,       -- replayed verbatim when the human approves
  requires_two_approvers   INTEGER NOT NULL DEFAULT 0,
  first_approver_id        TEXT,                -- set after first human approval (T3 dual-HITL)
  first_approval_rationale TEXT,
  first_approval_at        TEXT,
  state                    TEXT NOT NULL DEFAULT 'PENDING'
                           CHECK(state IN ('PENDING','AWAIT_SECOND','RESOLVED','EXPIRED')),
  resolved_action          TEXT,                 -- 'approved' | 'rejected'
  rationale                TEXT,
  created_at               TEXT NOT NULL DEFAULT (datetime('now')),
  resolved_at              TEXT,
  result_json              TEXT                  -- the rerun tool result, once approved
);
CREATE INDEX IF NOT EXISTS idx_pending_session ON pending_approvals(session_id, state);
