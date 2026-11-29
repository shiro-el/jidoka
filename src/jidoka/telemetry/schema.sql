-- Normalized schema for Claude Code + Codex + Antigravity session logs.
-- Conventions:
--   * Every timestamp is INTEGER epoch milliseconds, UTC. Views add local-time columns.
--   * external_id is the id the tool itself wrote (uuid, msg_..., toolu_..., call_...).
--     It is globally unique per entity type, so a record copied into another session
--     by resume/fork/subagent is stored once, owned by the session ingested first
--     (files are ingested in order of their first timestamp). message_copy keeps
--     the membership of copies, so every session's full transcript can be rebuilt.
--   * Tokens: input_tokens is UNCACHED input in both sources (Codex input minus cached).
--     output_tokens includes reasoning/thinking tokens in both sources.
--   * Every normalized row keeps event_id, a pointer to the source line. The line itself
--     is stored zlib-compressed in raw.event_raw (separate file raw.db), so nothing is lost
--     even after the tools prune their own logs.

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS source (
  id   INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE                 -- 'claude' | 'codex' | 'agy'
);
INSERT OR IGNORE INTO source(id, name) VALUES (1, 'claude'), (2, 'codex'), (3, 'agy');

CREATE TABLE IF NOT EXISTS ingest_file (
  id          INTEGER PRIMARY KEY,
  source_id   INTEGER NOT NULL REFERENCES source(id),
  path        TEXT NOT NULL UNIQUE,
  size        INTEGER,
  mtime_ns    INTEGER,
  byte_offset INTEGER NOT NULL DEFAULT 0,   -- resume point for incremental ingest
  line_count  INTEGER NOT NULL DEFAULT 0,
  bad_lines   INTEGER NOT NULL DEFAULT 0,
  format      TEXT,                         -- codex: which record kinds this file uses
  ingested_at INTEGER
);

-- ---------- dimensions ----------
CREATE TABLE IF NOT EXISTS repo (
  id         INTEGER PRIMARY KEY,
  key        TEXT NOT NULL UNIQUE,          -- remote url, else top-level path
  name       TEXT NOT NULL,
  remote_url TEXT
);

CREATE TABLE IF NOT EXISTS workdir (
  id           INTEGER PRIMARY KEY,
  path         TEXT NOT NULL UNIQUE,
  repo_id      INTEGER REFERENCES repo(id),
  repo_checked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS model (
  id       INTEGER PRIMARY KEY,
  provider TEXT NOT NULL,                   -- 'anthropic' | 'openai' | 'google'
  name     TEXT NOT NULL,
  UNIQUE (provider, name)
);

CREATE TABLE IF NOT EXISTS tool (
  id        INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES source(id),
  namespace TEXT NOT NULL DEFAULT '',       -- MCP server for Claude mcp__srv__tool, Codex namespace
  name      TEXT NOT NULL,
  is_mcp    INTEGER NOT NULL DEFAULT 0,
  UNIQUE (source_id, namespace, name)
);

-- Deduplicated text. Prompts, outputs, instructions all live here once.
CREATE TABLE IF NOT EXISTS blob (
  id     INTEGER PRIMARY KEY,
  sha1   BLOB NOT NULL UNIQUE,
  length INTEGER NOT NULL,
  text   TEXT NOT NULL
);

-- ---------- facts ----------
CREATE TABLE IF NOT EXISTS session (
  id                     INTEGER PRIMARY KEY,
  source_id              INTEGER NOT NULL REFERENCES source(id),
  external_id            TEXT NOT NULL,
  file_id                INTEGER NOT NULL UNIQUE REFERENCES ingest_file(id),
  relation               TEXT CHECK (relation IN ('subagent', 'fork', 'resume')),
  parent_external_id     TEXT,
  parent_session_id      INTEGER REFERENCES session(id),
  spawned_by_tool_call_id INTEGER REFERENCES tool_call(id),
  agent_name             TEXT,
  agent_type             TEXT,
  ai_title               TEXT,
  custom_title           TEXT,
  workdir_id             INTEGER REFERENCES workdir(id),
  git_branch             TEXT,
  git_remote             TEXT,
  cli_version            TEXT,
  entrypoint             TEXT,              -- claude: cli/sdk-cli/...; codex: cli/vscode/exec/subagent; agy: cli/t3-acp
  t3_thread_id           TEXT,              -- T3 Code thread id from ~/.t3/userdata/statev2.sqlite
  history_start_ordinal  INTEGER,           -- codex: ordinals below this were copied from parent
  started_at             INTEGER,
  ended_at               INTEGER,
  is_bot                 INTEGER NOT NULL DEFAULT 0,  -- first prompt starts with [vault-keeper]
  total_cost_usd         REAL,              -- claude cost-state (latest)
  lines_added            INTEGER,
  lines_removed          INTEGER,
  UNIQUE (source_id, external_id)
);

CREATE TABLE IF NOT EXISTS event (            -- one row per source line
  id         INTEGER PRIMARY KEY,
  session_id INTEGER NOT NULL REFERENCES session(id),
  file_id    INTEGER NOT NULL REFERENCES ingest_file(id),
  line_no    INTEGER NOT NULL,
  ts         INTEGER,
  type       TEXT,
  subtype    TEXT,
  inherited  INTEGER NOT NULL DEFAULT 0,      -- 1 = copy of parent history, not normalized
  UNIQUE (file_id, line_no)
);

CREATE TABLE IF NOT EXISTS turn (             -- one user-initiated unit of work
  id              INTEGER PRIMARY KEY,
  session_id      INTEGER NOT NULL REFERENCES session(id),
  external_id     TEXT NOT NULL UNIQUE,       -- claude promptId, codex turn_id
  trigger         TEXT,                       -- human | task-notification | peer | parent_agent | ...
  started_at      INTEGER,
  ended_at        INTEGER,
  duration_ms     INTEGER,
  ttft_ms         INTEGER,
  status          TEXT,                       -- completed | aborted | error
  model_id        INTEGER REFERENCES model(id),   -- codex turn model
  effort          TEXT,
  permission_mode TEXT
);

CREATE TABLE IF NOT EXISTS model_response (   -- one API response = one usage record
  id                    INTEGER PRIMARY KEY,
  session_id            INTEGER NOT NULL REFERENCES session(id),
  turn_id               INTEGER REFERENCES turn(id),
  event_id              INTEGER REFERENCES event(id),
  external_id           TEXT NOT NULL UNIQUE,  -- claude msg_..., codex resp_...
  request_id            TEXT,
  model_id              INTEGER REFERENCES model(id),
  created_at            INTEGER,
  stop_reason           TEXT,
  effort                TEXT,
  input_tokens          INTEGER,              -- uncached
  cache_read_tokens     INTEGER,
  cache_write_tokens    INTEGER,
  cache_write_1h_tokens INTEGER,
  output_tokens         INTEGER,              -- includes reasoning
  reasoning_tokens      INTEGER,
  service_tier          TEXT,
  is_api_error          INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS message (          -- one transcript entry
  id                 INTEGER PRIMARY KEY,
  session_id         INTEGER NOT NULL REFERENCES session(id),
  turn_id            INTEGER REFERENCES turn(id),
  response_id        INTEGER REFERENCES model_response(id),
  event_id           INTEGER NOT NULL REFERENCES event(id),
  external_id        TEXT NOT NULL UNIQUE,
  parent_external_id TEXT,                     -- claude conversation tree
  created_at         INTEGER,
  role               TEXT NOT NULL,            -- user | assistant | developer | system | attachment
  kind               TEXT NOT NULL,            -- prompt | response | reasoning | tool_result | meta |
                                               -- notification | agent_message | compact_summary |
                                               -- instructions | system | attachment
  subtype            TEXT,                     -- attachment type, system subtype, codex phase, ...
  origin             TEXT,                     -- claude origin.kind / promptSource
  is_sidechain       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS message_copy (     -- message also present in another session's file
  session_id INTEGER NOT NULL REFERENCES session(id),
  message_id INTEGER NOT NULL REFERENCES message(id),
  event_id   INTEGER NOT NULL REFERENCES event(id),
  PRIMARY KEY (session_id, message_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS content_block (
  id           INTEGER PRIMARY KEY,
  message_id   INTEGER NOT NULL REFERENCES message(id),
  idx          INTEGER NOT NULL,
  type         TEXT NOT NULL,                  -- text | thinking | reasoning | tool_use | tool_result | image | ...
  blob_id      INTEGER REFERENCES blob(id),
  tool_call_id INTEGER REFERENCES tool_call(id),
  UNIQUE (message_id, idx)
);

CREATE TABLE IF NOT EXISTS tool_call (        -- model-level invocation
  id                  INTEGER PRIMARY KEY,
  session_id          INTEGER NOT NULL REFERENCES session(id),
  turn_id             INTEGER REFERENCES turn(id),
  response_id         INTEGER REFERENCES model_response(id),
  message_id          INTEGER REFERENCES message(id),
  event_id            INTEGER NOT NULL REFERENCES event(id),
  external_id         TEXT NOT NULL UNIQUE,
  tool_id             INTEGER NOT NULL REFERENCES tool(id),
  input_blob_id       INTEGER REFERENCES blob(id),
  started_at          INTEGER,
  ended_at            INTEGER,
  duration_ms         INTEGER,
  result_message_id   INTEGER REFERENCES message(id),
  result_event_id     INTEGER REFERENCES event(id),
  output_blob_id      INTEGER REFERENCES blob(id),
  is_error            INTEGER,
  permission_decision TEXT,                    -- claude: accept | reject ...
  permission_source   TEXT,
  denial_kind         TEXT,
  spawned_external_id TEXT                     -- subagent session started by this call
);

CREATE TABLE IF NOT EXISTS action (           -- side effect actually executed
  id           INTEGER PRIMARY KEY,
  session_id   INTEGER NOT NULL REFERENCES session(id),
  turn_id      INTEGER REFERENCES turn(id),
  tool_call_id INTEGER REFERENCES tool_call(id), -- codex: inferred from event order
  event_id     INTEGER NOT NULL REFERENCES event(id),
  external_id  TEXT NOT NULL UNIQUE,
  kind         TEXT NOT NULL,                  -- command | file_change | mcp | web | image_view
  name         TEXT,                           -- mcp server.tool, web action, ...
  status       TEXT,
  is_error     INTEGER,
  started_at   INTEGER,
  ended_at     INTEGER,
  duration_ms  INTEGER
);

CREATE TABLE IF NOT EXISTS command_exec (
  action_id      INTEGER PRIMARY KEY REFERENCES action(id),
  command        TEXT,
  cwd            TEXT,
  exit_code      INTEGER,                      -- codex only
  interrupted    INTEGER,
  timed_out      INTEGER,
  background     INTEGER,
  stdout_blob_id INTEGER REFERENCES blob(id),
  stderr_blob_id INTEGER REFERENCES blob(id)
);

CREATE TABLE IF NOT EXISTS file_edit (
  id            INTEGER PRIMARY KEY,
  action_id     INTEGER NOT NULL REFERENCES action(id),
  path          TEXT NOT NULL,
  change_type   TEXT,                          -- create | update | delete | move
  lines_added   INTEGER,
  lines_removed INTEGER
);

CREATE TABLE IF NOT EXISTS compaction (
  id          INTEGER PRIMARY KEY,
  session_id  INTEGER NOT NULL REFERENCES session(id),
  event_id    INTEGER NOT NULL UNIQUE REFERENCES event(id),
  ts          INTEGER,
  trigger     TEXT,                            -- auto | manual
  pre_tokens  INTEGER,
  post_tokens INTEGER,
  duration_ms INTEGER
);

CREATE TABLE IF NOT EXISTS hook_run (
  id          INTEGER PRIMARY KEY,
  session_id  INTEGER NOT NULL REFERENCES session(id),
  event_id    INTEGER NOT NULL REFERENCES event(id),
  ts          INTEGER,
  hook_event  TEXT,
  command     TEXT,
  duration_ms INTEGER
);

CREATE TABLE IF NOT EXISTS pr_link (
  session_id INTEGER NOT NULL REFERENCES session(id),
  repo       TEXT NOT NULL,
  number     INTEGER NOT NULL,
  url        TEXT,
  ts         INTEGER,
  PRIMARY KEY (session_id, repo, number)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS raw.event_raw (
  event_id INTEGER PRIMARY KEY,                -- = main.event.id
  data     BLOB NOT NULL                       -- zlib(original line bytes)
);

-- Full-text index over conversational text (prompts, responses, reasoning), trigram so
-- Korean substrings match. External content = blob table.
CREATE VIRTUAL TABLE IF NOT EXISTS fts_text USING fts5(
  text, content='blob', content_rowid='id', tokenize='trigram'
);
CREATE TABLE IF NOT EXISTS fts_indexed (blob_id INTEGER PRIMARY KEY);

-- ---------- indexes ----------
CREATE INDEX IF NOT EXISTS ix_event_session   ON event(session_id, id);
CREATE INDEX IF NOT EXISTS ix_event_type      ON event(type, subtype);
CREATE INDEX IF NOT EXISTS ix_session_parent  ON session(parent_session_id);
CREATE INDEX IF NOT EXISTS ix_session_t3      ON session(t3_thread_id);
CREATE INDEX IF NOT EXISTS ix_session_started ON session(started_at);
CREATE INDEX IF NOT EXISTS ix_turn_session    ON turn(session_id, started_at);
CREATE INDEX IF NOT EXISTS ix_resp_session    ON model_response(session_id, event_id);
CREATE INDEX IF NOT EXISTS ix_resp_turn       ON model_response(turn_id);
CREATE INDEX IF NOT EXISTS ix_msg_session     ON message(session_id, event_id);
CREATE INDEX IF NOT EXISTS ix_msg_turn        ON message(turn_id);
CREATE INDEX IF NOT EXISTS ix_msg_kind        ON message(kind, role);
CREATE INDEX IF NOT EXISTS ix_block_blob      ON content_block(blob_id);
CREATE INDEX IF NOT EXISTS ix_block_call      ON content_block(tool_call_id);
CREATE INDEX IF NOT EXISTS ix_call_session    ON tool_call(session_id, event_id);
CREATE INDEX IF NOT EXISTS ix_call_turn       ON tool_call(turn_id);
CREATE INDEX IF NOT EXISTS ix_call_tool       ON tool_call(tool_id);
CREATE INDEX IF NOT EXISTS ix_action_session  ON action(session_id, event_id);
CREATE INDEX IF NOT EXISTS ix_action_call     ON action(tool_call_id);
CREATE INDEX IF NOT EXISTS ix_file_edit_path  ON file_edit(path);
CREATE INDEX IF NOT EXISTS ix_copy_message    ON message_copy(message_id);

-- ---------- views ----------
DROP VIEW IF EXISTS v_session;
CREATE VIEW v_session AS
SELECT s.id, src.name AS source, s.external_id, s.relation, s.parent_session_id,
       coalesce(s.custom_title, s.ai_title) AS title, s.agent_name,
       r.name AS repo, w.path AS workdir, s.git_branch, s.entrypoint, s.t3_thread_id, s.cli_version,
       datetime(s.started_at / 1000, 'unixepoch', 'localtime') AS started_local,
       s.started_at, s.ended_at,
       round((s.ended_at - s.started_at) / 60000.0, 1) AS wall_minutes,
       s.is_bot, s.total_cost_usd
FROM session s
JOIN source src ON src.id = s.source_id
LEFT JOIN workdir w ON w.id = s.workdir_id
LEFT JOIN repo r ON r.id = w.repo_id;

DROP VIEW IF EXISTS v_prompt;
CREATE VIEW v_prompt AS                       -- user prompts (human or delegating agent)
SELECT m.id AS message_id, m.session_id, m.turn_id, src.name AS source, m.origin,
       m.created_at, datetime(m.created_at / 1000, 'unixepoch', 'localtime') AS created_local,
       group_concat(b.text, char(10)) AS text
FROM message m
JOIN session s ON s.id = m.session_id
JOIN source src ON src.id = s.source_id
JOIN content_block cb ON cb.message_id = m.id AND cb.type = 'text'
JOIN blob b ON b.id = cb.blob_id
WHERE m.kind = 'prompt'
GROUP BY m.id;

DROP VIEW IF EXISTS v_tool_call;
CREATE VIEW v_tool_call AS
SELECT tc.id, tc.session_id, tc.turn_id, src.name AS source, t.namespace, t.name AS tool,
       t.is_mcp, tc.started_at, tc.duration_ms, tc.is_error, tc.permission_decision
FROM tool_call tc
JOIN tool t ON t.id = tc.tool_id
JOIN source src ON src.id = t.source_id;

DROP VIEW IF EXISTS v_usage;
CREATE VIEW v_usage AS
SELECT r.id, r.session_id, r.turn_id, src.name AS source, m.provider, m.name AS model,
       date(r.created_at / 1000, 'unixepoch', 'localtime') AS day,
       r.input_tokens, r.cache_read_tokens, r.cache_write_tokens, r.output_tokens,
       r.reasoning_tokens, r.is_api_error
FROM model_response r
JOIN session s ON s.id = r.session_id
JOIN source src ON src.id = s.source_id
LEFT JOIN model m ON m.id = r.model_id;
