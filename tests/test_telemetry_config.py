from pathlib import Path

from support.db import query
from support.telemetry import (
    AGY_CONV,
    CLAUDE_A,
    SECOND,
    T0,
    agy_path,
    agy_records,
    claude_a_records,
    claude_path,
    claude_prompt,
    claude_reply,
    iso,
    with_session,
    write_jsonl,
    write_t3_state,
)

BOT = 'ffffffff-0000-4000-8000-000000000007'


def bot_flags(cli) -> dict:
    db = Path(cli.ok('path').json['sessions'])
    return dict(query(db, 'SELECT external_id, is_bot FROM session'))


def write_bot_sessions(cli):
    write_jsonl(claude_path(cli.home, CLAUDE_A), claude_a_records())
    write_jsonl(claude_path(cli.home, BOT), [claude_prompt('bot-u1', None, 'bot-p1', T0 + 5000,
                                                           '[vault-keeper] nightly digest')])
    child = claude_path(cli.home, BOT).with_suffix('') / 'subagents' / 'agent-x1.jsonl'
    write_jsonl(child, [claude_prompt('bot-c1', None, 'bot-c1', T0 + 6000, 'child work', isSidechain=True)])


def test_bot_tagging_follows_operator_markers(cli):
    """Catches a hardcoded bot marker returning, or a changed marker leaving stale is_bot tags."""
    write_bot_sessions(cli)
    cli.ok('ingest')
    assert set(bot_flags(cli).values()) == {0}

    cli.write_config('[telemetry]\nbot_markers = ["[vault-keeper]"]\n')
    cli.ok('ingest')
    assert bot_flags(cli) == {CLAUDE_A: 0, BOT: 1, 'agent-x1': 1}

    cli.write_config('[telemetry]\nbot_markers = ["[other-bot]"]\n')
    cli.ok('ingest')
    assert set(bot_flags(cli).values()) == {0}

    cli.write_config('')
    cli.ok('ingest', '--bot-marker', '[vault-keeper]')
    assert bot_flags(cli)[BOT] == 1


def test_unconfigured_markers_keep_existing_tags(cli):
    """Catches an empty config wiping bot tags an operator already has, unless they ask to recompute."""
    write_bot_sessions(cli)
    cli.ok('ingest', '--bot-marker', '[vault-keeper]')
    cli.ok('ingest')
    assert bot_flags(cli)[BOT] == 1
    cli.ok('ingest', '--recompute-bots')
    assert set(bot_flags(cli).values()) == {0}


def test_t3_state_db_comes_from_config(cli, tmp_path):
    """Catches the T3 state DB being opened from a hardcoded home path instead of operator config."""
    write_jsonl(claude_path(cli.home, CLAUDE_A), claude_a_records())
    write_jsonl(agy_path(cli.home, AGY_CONV), agy_records())
    threads = [
        {'thread': 'thread-parent', 'provider': 'claudeAgent', 'native': CLAUDE_A},
        {'thread': 'thread-child', 'provider': 'antigravity', 'native': AGY_CONV, 'parent': 'thread-parent'},
    ]
    write_t3_state(cli.home / '.t3' / 'userdata' / 'statev2.sqlite', threads)
    state = write_t3_state(tmp_path / 'elsewhere' / 'statev2.sqlite', threads)
    db_query = '''SELECT r.t3_thread_id, r.relation, root.external_id FROM v_canonical_run r
                  JOIN session root ON root.id = r.root_session_id WHERE r.external_id = ?'''

    cli.ok('ingest')
    db = Path(cli.ok('path').json['sessions'])
    assert query(db, db_query, (AGY_CONV,)) == [(None, None, AGY_CONV)]

    cli.write_config(f'[telemetry]\nt3_state_db = "{state}"\n')
    cli.ok('ingest')
    assert query(db, db_query, (AGY_CONV,)) == [('thread-child', 'subagent', CLAUDE_A)]


def test_t3_delegated_child_links_to_its_delegate_task_call(cli, tmp_path):
    """Catches T3-delegated children losing the spawning delegate_task call and its role."""
    import json

    out = 'Created At: x\n' + json.dumps({'taskId': 't1', 'childThreadId': 'thread-child'})
    parent = with_session([
        claude_prompt('d-u1', None, 'd-p1', T0, 'delegate it'),
        claude_reply('d-a1', 'd-u1', 'msg_d1', T0 + SECOND,
                     [{'type': 'tool_use', 'id': 'toolu_d1', 'name': 'mcp__t3-code__delegate_task',
                       'input': {'role': 'review', 'task': 'review the diff'}}],
                     {'input_tokens': 1, 'output_tokens': 1}),
        {'type': 'user', 'uuid': 'd-u2', 'parentUuid': 'd-a1', 'timestamp': iso(T0 + 2 * SECOND),
         'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_d1',
                                                  'content': out}]}},
    ], CLAUDE_A)
    write_jsonl(claude_path(cli.home, CLAUDE_A), parent)
    write_jsonl(agy_path(cli.home, AGY_CONV), agy_records())
    state = write_t3_state(tmp_path / 'statev2.sqlite', [
        {'thread': 'thread-parent', 'provider': 'claudeAgent', 'native': CLAUDE_A},
        {'thread': 'thread-child', 'provider': 'antigravity', 'native': AGY_CONV, 'parent': 'thread-parent'},
    ])
    cli.write_config(f'[telemetry]\nt3_state_db = "{state}"\n')
    cli.ok('ingest')
    db = Path(cli.ok('path').json['sessions'])
    assert query(db, '''SELECT spawn_tool, spawn_role FROM v_canonical_run WHERE external_id = ?''',
                 (AGY_CONV,)) == [('delegate_task', 'review')]


def test_t3_extract_waits_isolates_missing_tables_and_filters_user_input_and_unresolved(cli, tmp_path):
    """Catches missing T3 wait tables breaking refresh_meta, user_input polluting approval, or NULL resolved_at."""
    import json
    import sqlite3

    write_jsonl(claude_path(cli.home, CLAUDE_A), claude_a_records())
    threads = [{'thread': 'thread-a', 'provider': 'claudeAgent', 'native': CLAUDE_A}]
    state = write_t3_state(tmp_path / 't3-waits.sqlite', threads)

    # First: state DB has NO wait tables at all -> refresh_meta still links thread cleanly.
    cli.write_config(f'[telemetry]\nt3_state_db = "{state}"\n')
    r0 = cli.ok('ingest').json
    assert r0['t3_waits'] == {'approval_waits': 0, 'dispatch_waits': 0}
    db = Path(cli.ok('path').json['sessions'])
    assert query(db, 'SELECT t3_thread_id FROM session WHERE external_id = ?', (CLAUDE_A,)) == [('thread-a',)]

    # Second: add runtime_requests (command + user_input + unresolved) and runs.
    c = sqlite3.connect(state)
    c.executescript('''
        CREATE TABLE orchestration_v2_projection_runtime_requests (
            runtime_request_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            node_id TEXT NOT NULL,
            provider_turn_id TEXT,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            payload_json TEXT NOT NULL
        );
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            provider TEXT NOT NULL,
            provider_thread_id TEXT,
            status TEXT NOT NULL,
            requested_at TEXT NOT NULL,
            completed_at TEXT,
            payload_json TEXT NOT NULL
        );
    ''')
    c.executemany(
        'INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?)',
        [
            ('req-cmd', 'thread-a', 'n1', 'command', 'resolved',
             '2026-11-01T00:00:02Z', '2026-11-01T00:00:07Z', '{}'),
            ('req-ui', 'thread-a', 'n2', 'user_input', 'resolved',
             '2026-11-01T00:00:03Z', '2026-11-01T00:00:30Z', '{}'),
            ('req-open', 'thread-a', 'n3', 'command', 'pending',
             '2026-11-01T00:00:04Z', None, '{}'),
        ],
    )
    c.execute(
        'INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, 1, ?, NULL, ?, ?, ?, ?)',
        (
            'run-1', 'thread-a', 'claudeAgent', 'completed',
            '2026-11-01T00:00:00.000Z', '2026-11-01T00:00:09.000Z',
            json.dumps({'startedAt': '2026-11-01T00:00:00.250Z'}),
        ),
    )
    c.commit()
    c.close()

    r1 = cli.ok('ingest').json
    assert r1['t3_waits'] == {'approval_waits': 1, 'dispatch_waits': 1}
    rows = query(
        db,
        '''SELECT w.external_id, w.bucket, w.end_ms - w.start_ms, s.external_id
           FROM wait_interval w LEFT JOIN session s ON s.id = w.session_id
           ORDER BY w.external_id''',
    )
    assert rows == [
        ('t3-approval:req-cmd', 'approval', 5000, CLAUDE_A),
        ('t3-run:run-1', 'dispatch', 250, CLAUDE_A),
    ]
    # Idempotent re-run does not duplicate wait rows.
    cli.ok('ingest')
    assert query(db, 'SELECT count(*) FROM wait_interval') == [(2,)]
