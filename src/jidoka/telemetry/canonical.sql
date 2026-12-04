-- Canonical IE projections. IE metrics read these, never provider-specific columns.
-- Base tables below are filled by enrichment (git/GitHub, ledger); ingest never writes them.

CREATE TABLE IF NOT EXISTS work_item (
  id          INTEGER PRIMARY KEY,
  repo        TEXT NOT NULL,
  repo_key    TEXT,
  pr_number   INTEGER NOT NULL,
  diff_class  TEXT NOT NULL DEFAULT 'unknown' CHECK (diff_class IN ('db', 'logic', 'mechanical', 'unknown')),
  files       INTEGER,
  additions   INTEGER,
  deletions   INTEGER,
  merged_at   INTEGER,
  head_branch TEXT,
  head_sha    TEXT,
  UNIQUE (repo, pr_number)
);

CREATE TABLE IF NOT EXISTS work_item_file (
  work_item_id INTEGER NOT NULL REFERENCES work_item(id),
  path         TEXT NOT NULL,
  PRIMARY KEY (work_item_id, path)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS work_item_commit (
  repo_key        TEXT NOT NULL,
  sha             TEXT NOT NULL,
  work_item_id    INTEGER NOT NULL REFERENCES work_item(id),
  subject         TEXT,
  committed_at_ms INTEGER NOT NULL,
  PRIMARY KEY (repo_key, sha)
) WITHOUT ROWID;

-- Canonical wait buckets and overlap rules:
--   * ci       : GitHub Actions job dispatch/execution/rerun_delay (`gh-job:...`)
--   * review   : GitHub PR review wait (`gh-pr:...`; starts at readyForReviewAt when present, else createdAt)
--   * approval : T3 permission/command approval gates (`t3-approval:...`, excluding human `user_input` prompts).
--                Nested inside v_canonical_turn_interval; subtract rather than summing with turn wall time.
--   * dispatch : T3 agent run queue/startup latency (`t3-run:...`, requested_at -> startedAt).
--   * lock / unknown : reserved for explicit lock instrumentation or unclassified waits.
CREATE TABLE IF NOT EXISTS wait_interval (
  id           INTEGER PRIMARY KEY,
  external_id  TEXT NOT NULL UNIQUE,          -- enrichment-owned key, so re-runs upsert instead of duplicating
  session_id   INTEGER REFERENCES session(id),
  work_item_id INTEGER REFERENCES work_item(id),
  start_ms     INTEGER NOT NULL,
  end_ms       INTEGER NOT NULL CHECK (end_ms >= start_ms),
  bucket       TEXT NOT NULL CHECK (bucket IN ('ci', 'review', 'approval', 'dispatch', 'lock', 'unknown'))
);

CREATE TABLE IF NOT EXISTS verdict (
  id             INTEGER PRIMARY KEY,
  work_item_id   INTEGER NOT NULL REFERENCES work_item(id),
  reviewer_model TEXT NOT NULL,
  round          INTEGER NOT NULL,
  verdict        TEXT NOT NULL CHECK (verdict IN ('PASS', 'FAIL', 'NO_VERDICT')),
  p_level        TEXT,
  UNIQUE (work_item_id, reviewer_model, round)
);

CREATE TABLE IF NOT EXISTS defect_escape (
  id                 INTEGER PRIMARY KEY,
  work_item_id       INTEGER NOT NULL REFERENCES work_item(id),
  detected_at        INTEGER NOT NULL,
  severity           TEXT,
  source             TEXT NOT NULL CHECK (source IN ('integration', 'hotfix', 'incident', 'post_merge_fix')),
  discovery_delay_ms INTEGER,
  UNIQUE (work_item_id, source, detected_at)
);

CREATE TABLE IF NOT EXISTS boundary_event (
  id            INTEGER PRIMARY KEY,
  external_id   TEXT NOT NULL UNIQUE,
  ts_ms         INTEGER NOT NULL,
  controller    TEXT NOT NULL,
  event         TEXT NOT NULL,
  resource_kind TEXT NOT NULL,
  resource_id   TEXT NOT NULL,
  session_id    INTEGER REFERENCES session(id),
  work_item_id  INTEGER REFERENCES work_item(id),
  workdir       TEXT,
  branch        TEXT,
  pr_number     INTEGER,
  head_sha      TEXT,
  wait_ms       INTEGER,
  outcome       TEXT,
  reason        TEXT
);

CREATE INDEX IF NOT EXISTS ix_wi_repo_branch      ON work_item(repo_key, head_branch);
CREATE INDEX IF NOT EXISTS ix_wi_repo_sha         ON work_item(repo_key, head_sha);
CREATE INDEX IF NOT EXISTS ix_wic_work_item       ON work_item_commit(work_item_id);
CREATE INDEX IF NOT EXISTS ix_wait_session        ON wait_interval(session_id, start_ms);
CREATE INDEX IF NOT EXISTS ix_wait_item           ON wait_interval(work_item_id);
CREATE INDEX IF NOT EXISTS ix_verdict_item        ON verdict(work_item_id);
CREATE INDEX IF NOT EXISTS ix_escape_item         ON defect_escape(work_item_id);
CREATE INDEX IF NOT EXISTS ix_boundary_ts         ON boundary_event(ts_ms);
CREATE INDEX IF NOT EXISTS ix_boundary_controller ON boundary_event(controller, event);
CREATE INDEX IF NOT EXISTS ix_boundary_session    ON boundary_event(session_id);
CREATE INDEX IF NOT EXISTS ix_boundary_item       ON boundary_event(work_item_id);

DROP VIEW IF EXISTS v_canonical_run;
CREATE VIEW v_canonical_run AS
WITH RECURSIVE tree(session_id, root_session_id, depth) AS (
  SELECT id, id, 0 FROM session WHERE parent_session_id IS NULL
  UNION ALL
  SELECT s.id, t.root_session_id, t.depth + 1
  FROM session s JOIN tree t ON s.parent_session_id = t.session_id
),
primary_model AS (
  SELECT session_id, model_id,
         row_number() OVER (PARTITION BY session_id ORDER BY count(*) DESC, model_id) AS rn
  FROM model_response WHERE model_id IS NOT NULL
  GROUP BY session_id, model_id
)
SELECT s.id AS session_id, t.root_session_id, t.depth, src.name AS source, s.external_id,
       s.relation, s.parent_session_id, s.t3_thread_id, m.provider, m.name AS model,
       w.path AS workdir, r.name AS repo, s.git_branch, s.is_bot, s.started_at, s.ended_at,
       s.spawned_by_tool_call_id, st.name AS spawn_tool,
       CASE WHEN st.name = 'delegate_task' AND json_valid(sb.text) THEN json_extract(sb.text, '$.role')
            ELSE s.agent_type END AS spawn_role
FROM session s
JOIN source src ON src.id = s.source_id
LEFT JOIN tree t ON t.session_id = s.id
LEFT JOIN tool_call sc ON sc.id = s.spawned_by_tool_call_id
LEFT JOIN tool st ON st.id = sc.tool_id
LEFT JOIN blob sb ON sb.id = sc.input_blob_id
LEFT JOIN primary_model pm ON pm.session_id = s.id AND pm.rn = 1
LEFT JOIN model m ON m.id = pm.model_id
LEFT JOIN workdir w ON w.id = s.workdir_id
LEFT JOIN repo r ON r.id = w.repo_id;

-- Wall time comes from turn bounds only. Antigravity tool_call.duration_ms overlaps across
-- parallel planner calls, so summing it inflates wall time.
DROP VIEW IF EXISTS v_canonical_turn_interval;
CREATE VIEW v_canonical_turn_interval AS
SELECT turn_id, session_id, start_ms,
       coalesce(ended_at, last_response_ms) AS end_ms,
       CASE WHEN ended_at IS NOT NULL THEN 'explicit'
            WHEN last_response_ms IS NOT NULL THEN 'inferred_response' END AS end_source,
       status, trigger,
       CASE WHEN coalesce(trigger, 'human') IN ('human', 'sdk') THEN 1 ELSE 0 END AS is_human
FROM (
  SELECT t.id AS turn_id, t.session_id, t.started_at AS start_ms, t.ended_at, t.status, t.trigger,
         (SELECT max(r.created_at) FROM model_response r WHERE r.turn_id = t.id) AS last_response_ms
  FROM turn t
);

DROP VIEW IF EXISTS v_canonical_model_response;
CREATE VIEW v_canonical_model_response AS
SELECT r.id AS response_id, r.session_id, r.turn_id, src.name AS source, m.provider, m.name AS model,
       r.created_at,
       r.input_tokens AS uncached_in,
       r.cache_read_tokens AS cache_read,
       CASE WHEN r.cache_write_tokens IS NOT NULL
            THEN max(r.cache_write_tokens - coalesce(r.cache_write_1h_tokens, 0), 0) END AS cw5m,
       CASE WHEN r.cache_write_1h_tokens IS NOT NULL THEN r.cache_write_1h_tokens
            WHEN r.cache_write_tokens IS NOT NULL THEN 0 END AS cw1h,
       r.output_tokens AS out,
       r.reasoning_tokens AS reasoning,
       CAST(NULL AS REAL) AS native_cost_usd,
       r.is_api_error
FROM model_response r
JOIN session s ON s.id = r.session_id
JOIN source src ON src.id = s.source_id
LEFT JOIN model m ON m.id = r.model_id;

DROP VIEW IF EXISTS v_canonical_session_coverage;
CREATE VIEW v_canonical_session_coverage AS
SELECT r.session_id, r.root_session_id, r.source,
       (SELECT count(*) FROM pr_link p WHERE p.session_id = r.session_id) AS pr_link_count,
       (SELECT count(*) FROM file_edit fe JOIN action a ON a.id = fe.action_id
        WHERE a.session_id = r.session_id) AS file_edit_count,
       (SELECT count(*) FROM compaction c WHERE c.session_id = r.session_id) AS compaction_count
FROM v_canonical_run r;

DROP VIEW IF EXISTS v_canonical_work_item;
CREATE VIEW v_canonical_work_item AS
SELECT id, repo, coalesce(repo_key, lower(trim(repo, '/'))) AS repo_key,
       pr_number,
       CASE WHEN pr_number > 0 THEN 'pr' ELSE 'commit' END AS item_kind,
       diff_class, files, additions, deletions, merged_at,
       head_branch, head_sha
FROM work_item;

DROP VIEW IF EXISTS v_canonical_session_work_item;
CREATE VIEW v_canonical_session_work_item AS
SELECT DISTINCT session_id, work_item_id FROM (
  SELECT p.session_id, w.id AS work_item_id
  FROM pr_link p
  JOIN work_item w ON w.pr_number = p.number
   AND (
     lower(coalesce(w.repo_key, w.repo)) = lower(p.repo)
     OR lower(coalesce(w.repo_key, w.repo)) LIKE '%/' || lower(p.repo)
     OR lower(p.repo) LIKE '%/' || lower(coalesce(w.repo_key, w.repo))
   )
  UNION
  SELECT wi.session_id, wi.work_item_id
  FROM wait_interval wi
  WHERE wi.session_id IS NOT NULL AND wi.work_item_id IS NOT NULL
);

CREATE TABLE IF NOT EXISTS quota_snapshot (
  id             INTEGER PRIMARY KEY,
  captured_at_ms INTEGER NOT NULL,
  source         TEXT NOT NULL CHECK (source IN ('claude', 'codex', 'agy')),
  scope          TEXT NOT NULL DEFAULT 'all',
  window_id      TEXT NOT NULL,
  kind           TEXT NOT NULL CHECK (kind IN ('session', 'weekly', 'monthly', 'other')),
  window_mins    INTEGER,
  used_pct       REAL NOT NULL CHECK (used_pct >= 0 AND used_pct <= 100),
  remaining_pct  REAL NOT NULL CHECK (remaining_pct >= 0 AND remaining_pct <= 100),
  resets_at_ms   INTEGER,
  plan_type      TEXT,
  reset_credits  INTEGER,
  UNIQUE (captured_at_ms, source, scope, window_id)
);

CREATE INDEX IF NOT EXISTS ix_quota_latest
  ON quota_snapshot(source, scope, window_id, captured_at_ms DESC);

DROP VIEW IF EXISTS v_canonical_quota_latest;
CREATE VIEW v_canonical_quota_latest AS
SELECT id, captured_at_ms, source, scope, window_id, kind, window_mins,
       used_pct, remaining_pct, resets_at_ms, plan_type, reset_credits
FROM (
  SELECT q.*,
         row_number() OVER (
           PARTITION BY q.source, q.scope, q.window_id
           ORDER BY q.captured_at_ms DESC, q.id DESC
         ) AS rn
  FROM quota_snapshot q
)
WHERE rn = 1;

-- Agent-executed PR review/comment actions across CLI (gh pr comment/review, gh api) and MCP tools.
-- Used to separate agent-authored comments posted under the human GitHub token from true human reviews
-- (remaining unmatched comments give an upper bound on human review volume).
DROP VIEW IF EXISTS v_canonical_pr_agent_actions;
CREATE VIEW v_canonical_pr_agent_actions AS
SELECT 'command_exec' AS channel,
       a.session_id,
       a.id AS action_id,
       a.tool_call_id,
       a.started_at AS ts_ms,
       r.name AS repo,
       CASE
         WHEN ce.command LIKE '%gh pr review%' THEN 'gh_pr_review'
         WHEN ce.command LIKE '%gh pr comment%' THEN 'gh_pr_comment'
         ELSE 'gh_api_pr_comment'
       END AS action_kind,
       ce.command AS payload
FROM command_exec ce
JOIN action a ON a.id = ce.action_id
JOIN session s ON s.id = a.session_id
LEFT JOIN workdir w ON w.id = s.workdir_id
LEFT JOIN repo r ON r.id = w.repo_id
WHERE ce.command LIKE '%gh pr comment%'
   OR ce.command LIKE '%gh pr review%'
   OR (ce.command LIKE '%gh api%' AND ce.command LIKE '%/pulls/%'
       AND (ce.command LIKE '%/comments%' OR ce.command LIKE '%/reviews%'))
UNION ALL
SELECT 'mcp_tool' AS channel,
       tc.session_id,
       NULL AS action_id,
       tc.id AS tool_call_id,
       tc.started_at AS ts_ms,
       r.name AS repo,
       t.name AS action_kind,
       b.text AS payload
FROM tool_call tc
JOIN tool t ON t.id = tc.tool_id
JOIN session s ON s.id = tc.session_id
LEFT JOIN workdir w ON w.id = s.workdir_id
LEFT JOIN repo r ON r.id = w.repo_id
LEFT JOIN blob b ON b.id = tc.input_blob_id
WHERE t.name IN ('pull_request_review', 'pull_request_respond', 'pull_request_comment', 'pr_review', 'pr_comment')
   OR lower(t.name) LIKE '%pull_request_review%'
   OR lower(t.name) LIKE '%pull_request_respond%';
