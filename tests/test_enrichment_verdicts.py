"""Regression tests for session verdict enrichment, post_merge_fix SZZ & migration, and PR agent actions view."""

import os
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from support.db import query
from support.repo import git

from jidoka.telemetry.db import DB
from jidoka.telemetry.verdict_enrich import _extract_round, ingest_session_verdicts, parse_verdict_from_text

BASE_TS = int(datetime(2026, 11, 10, 12, 0, 0, tzinfo=UTC).timestamp())


def _commit(repo: Path, message: str, ts_sec: int) -> str:
    env = {
        **os.environ,
        'GIT_AUTHOR_DATE': f'{ts_sec} +0000',
        'GIT_COMMITTER_DATE': f'{ts_sec} +0000',
    }
    git(repo, 'add', '-A')
    subprocess.run(
        ['git', '-C', str(repo), 'commit', '-qm', message],
        env=env, capture_output=True, text=True, check=True,
    )
    return git(repo, 'rev-parse', 'HEAD').strip()


def test_post_merge_fix_szz_captures_unreferenced_fix_and_skips_mechanical_blame(cli, tmp_path):
    """Catches fix(...): commits without #PR refs being dropped from defect_escape or blamed on mechanical edits."""
    repo = tmp_path / 'sample-szz'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'dev@example.invalid')
    git(repo, 'config', 'user.name', 'dev')

    (repo / 'pricing.py').write_text('def discount(price):\n    return price - 10\n')
    _commit(repo, 'feat(pricing): add discount helper (#10)', BASE_TS)

    # Mechanical whitespace-only change should not steal SZZ blame
    (repo / 'pricing.py').write_text('def discount(price):\n    return  price - 10\n')
    _commit(repo, 'chore: format pricing (#11)', BASE_TS + 3600)

    # Real fix without explicit #10 reference
    (repo / 'pricing.py').write_text('def discount(price):\n    return max(0, price - 10)\n')
    _commit(repo, 'fix(pricing): clamp negative discount (#12)', BASE_TS + 7200)

    cli.ok('ingest', '--git', repo)
    db = Path(cli.ok('path').json['sessions'])
    escapes = query(
        db,
        '''SELECT w.pr_number, e.source, e.discovery_delay_ms
           FROM defect_escape e JOIN work_item w ON w.id = e.work_item_id
           WHERE w.repo = 'sample-szz' ''',
    )
    assert escapes == [(10, 'post_merge_fix', 7_200_000)]


def test_legacy_defect_escape_table_migrates_without_losing_rows(tmp_path):
    """Catches legacy sessions.db rejecting 'post_merge_fix' due to stale 3-value CHECK constraint."""
    db_file = tmp_path / 'sessions.db'
    raw_file = tmp_path / 'raw.db'
    # Create a DB with the legacy 3-value CHECK constraint and a pre-existing row
    c = sqlite3.connect(db_file)
    c.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)')
    c.execute("INSERT INTO meta VALUES ('schema_sha1', 'stale-legacy-digest')")
    c.execute('''
        CREATE TABLE work_item (
          id INTEGER PRIMARY KEY, repo TEXT NOT NULL, pr_number INTEGER NOT NULL,
          diff_class TEXT NOT NULL DEFAULT 'unknown', UNIQUE(repo, pr_number)
        )
    ''')
    c.execute("INSERT INTO work_item(id, repo, pr_number, diff_class) VALUES (1, 'acme/app', 1, 'logic')")
    c.execute('''
        CREATE TABLE defect_escape (
          id INTEGER PRIMARY KEY,
          work_item_id INTEGER NOT NULL REFERENCES work_item(id),
          detected_at INTEGER NOT NULL,
          severity TEXT,
          source TEXT NOT NULL CHECK (source IN ('integration', 'hotfix', 'incident')),
          discovery_delay_ms INTEGER,
          UNIQUE (work_item_id, source, detected_at)
        )
    ''')
    c.execute(
        "INSERT INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)"
        " VALUES (1, 1000, 'high', 'hotfix', 500)"
    )
    c.commit()
    c.close()

    # Opening via DB() must upgrade defect_escape while preserving existing rows
    db = DB(str(db_file), str(raw_file))
    try:
        db.x(
            "INSERT INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)"
            " VALUES (1, 2000, 'medium', 'post_merge_fix', 1500)"
        )
        rows = db.x(
            'SELECT source, discovery_delay_ms FROM defect_escape ORDER BY detected_at'
        ).fetchall()
    finally:
        db.c.close()
    assert rows == [('hotfix', 500), ('post_merge_fix', 1500)]


def test_session_verdicts_and_pr_agent_actions_view(tmp_path):
    """Catches AI review verdicts staying NO_VERDICT or agent gh/MCP PR actions missing from canonical view."""
    db_file = tmp_path / 'sessions.db'
    raw_file = tmp_path / 'raw.db'
    db = DB(str(db_file), str(raw_file))
    try:
        db.begin()
        src_codex = db.dim('source', name='codex')
        src_claude = db.dim('source', name='claude')
        repo_id = db.dim('repo', key='acme/app', name='acme/app', remote_url='https://github.com/acme/app')
        wd_id = db.ins('workdir', {'path': '/tmp/app', 'repo_id': repo_id})
        m_codex = db.model('openai', 'gpt-6.2-astra')
        m_claude = db.model('anthropic', 'claude-sonnet-5-5')
        db.x(
            "INSERT INTO work_item(id, repo, repo_key, pr_number, diff_class)"
            " VALUES (10, 'acme/app', 'acme/app', 42, 'db')"
        )

        # Review session 1 (Codex REQUEST_CHANGES P1 on PR #42 via pr_link)
        f1 = db.ins('ingest_file', {'source_id': src_codex, 'path': '/tmp/rev-1.jsonl'})
        s1 = db.ins('session', {
            'source_id': src_codex, 'external_id': 'rev-1', 'file_id': f1, 'workdir_id': wd_id,
            'ai_title': 'Cross-vendor review of PR #42', 'started_at': 1000,
        })
        ev1 = db.ins('event', {'session_id': s1, 'file_id': f1, 'line_no': 1, 'ts': 1000, 'type': 'message'})
        db.ins('model_response', {
            'session_id': s1, 'event_id': ev1, 'external_id': 'resp-1', 'model_id': m_codex, 'created_at': 1000,
        })
        db.ins('pr_link', {'session_id': s1, 'repo': 'acme/app', 'number': 42, 'ts': 1000})
        msg1 = db.ins('message', {
            'session_id': s1, 'event_id': ev1, 'external_id': 'msg-1', 'role': 'assistant', 'kind': 'response',
        })
        b1 = db.blob('VERDICT: REQUEST_CHANGES\n\n1. **P1** missing null check.')
        db.ins('content_block', {'message_id': msg1, 'idx': 0, 'type': 'text', 'blob_id': b1})

        # Review session 2 (Claude APPROVE Round 2 on PR #42 via title fallback)
        f2 = db.ins('ingest_file', {'source_id': src_claude, 'path': '/tmp/rev-2.jsonl'})
        s2 = db.ins('session', {
            'source_id': src_claude, 'external_id': 'rev-2', 'file_id': f2, 'workdir_id': wd_id,
            'ai_title': 'Round 2 review PR #42', 'started_at': 2000,
        })
        ev2 = db.ins('event', {'session_id': s2, 'file_id': f2, 'line_no': 1, 'ts': 2000, 'type': 'message'})
        db.ins('model_response', {
            'session_id': s2, 'event_id': ev2, 'external_id': 'resp-2', 'model_id': m_claude, 'created_at': 2000,
        })
        msg2 = db.ins('message', {
            'session_id': s2, 'event_id': ev2, 'external_id': 'msg-2', 'role': 'assistant', 'kind': 'response',
        })
        b2 = db.blob('**Verdict: `APPROVE`**\nNo P0 or P1 findings remain.')
        db.ins('content_block', {'message_id': msg2, 'idx': 0, 'type': 'text', 'blob_id': b2})

        # Agent-executed PR actions (CLI gh pr comment + MCP pull_request_review)
        act1 = db.ins('action', {
            'session_id': s1, 'event_id': ev1, 'external_id': 'act-gh-1',
            'kind': 'command', 'started_at': 1500,
        })
        db.ins('command_exec', {'action_id': act1, 'command': 'gh pr comment 42 --body "looks good"'})
        tool_mcp = db.tool(src_claude, 'pull_request_review', namespace='t3-code', is_mcp=1)
        b_in = db.blob('{"pr": 42, "event": "APPROVE"}')
        db.ins('tool_call', {
            'session_id': s2, 'event_id': ev2, 'external_id': 'tc-mcp-1',
            'tool_id': tool_mcp, 'input_blob_id': b_in, 'started_at': 2500,
        })
        db.x('COMMIT')

        res = ingest_session_verdicts(db)
        assert res['verdicts_upserted'] == 2
        assert res['by_verdict'] == {'PASS': 1, 'FAIL': 1, 'NO_VERDICT': 0}

        # Idempotent re-run
        res2 = ingest_session_verdicts(db)
        assert res2['verdicts_upserted'] == 2

        verdicts = db.x(
            'SELECT reviewer_model, round, verdict, p_level FROM verdict ORDER BY reviewer_model'
        ).fetchall()
        assert verdicts == [
            ('claude-sonnet-5-5', 2, 'PASS', None),
            ('gpt-6.2-astra', 1, 'FAIL', 'P1'),
        ]

        agent_actions = db.x(
            'SELECT channel, action_kind, repo FROM v_canonical_pr_agent_actions ORDER BY ts_ms'
        ).fetchall()
        assert agent_actions == [
            ('command_exec', 'gh_pr_comment', 'acme/app'),
            ('mcp_tool', 'pull_request_review', 'acme/app'),
        ]
    finally:
        db.c.close()


def test_verdict_enrich_rejects_audit_track_ids_as_rounds_and_prose_request_changes():
    """Catches audit track IDs (R3-a, R5, R6-R8 P2s) inflating review rounds and APPROVE headers mentioning REQUEST_CHANGES turning into FAIL."""
    # Real past false-positive titles from sopodam-web audit tracks
    assert _extract_round('R5 (Opus): Close R1 pre-release audit blind spots') is None
    assert _extract_round('R3-a (Opus): Exhaustive DB security, IDOR & 3VL invariant audit') is None
    assert _extract_round('R8 (Opus): Deep financial, pricing, discount & accounting math audit') is None
    assert _extract_round('Stage-3 Seat 2 (Opus medium): Epic B PR #2896 (R6-R8 P2s)') is None

    # Legitimate review-round titles must still extract exact round numbers
    assert _extract_round('Round 2 review PR #42') == 2
    assert _extract_round('Cross-Vendor Reviewer R3 (Claude Sonnet 5.5 high): PR #2974') == 3
    assert _extract_round('Stage-3 R2 (Opus high): Epic A PR #2909') == 2
    assert _extract_round('Verify PR #2361 R2 (Cell 2105 PR 2 fix)') == 2

    # Structured APPROVE header must win even when body prose mentions REQUEST_CHANGES
    assert parse_verdict_from_text(
        'verdict: APPROVE\n\nAll prior REQUEST_CHANGES blockers are resolved.'
    ) == ('PASS', None)
    assert parse_verdict_from_text(
        'Previous round returned REQUEST_CHANGES.\n**Verdict:** `APPROVE`\n'
    ) == ('PASS', None)
    assert parse_verdict_from_text(
        'verdict: REQUEST_CHANGES\n\n1. P1 null dereference.'
    ) == ('FAIL', 'P1')
