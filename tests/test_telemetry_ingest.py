from pathlib import Path

from support.db import counts, query
from support.telemetry import (
    CLAUDE_A,
    CLAUDE_B,
    CODEX_CHILD,
    CODEX_OLD,
    CODEX_PARENT,
    T0,
    build_corpus,
    claude_a_records,
    claude_b_records,
    claude_path,
    claude_prompt,
    claude_reply,
    codex_parent_records,
    codex_path,
    with_session,
    write_jsonl,
)


def sessions_db(cli) -> Path:
    return Path(cli.ok('path').json['sessions'])


def test_ingest_dedupes_copies_and_is_idempotent(cli):
    """Catches resumed/subagent copies double-counting usage, and re-runs re-inserting rows."""
    build_corpus(cli.home)
    first = cli.ok('ingest').json
    assert first['files'] == 6
    db = sessions_db(cli)
    before = counts(db)
    assert before['raw.event_raw'] == before['event'] == first['lines']

    responses = dict(query(db, '''SELECT s.external_id, count(r.id) FROM session s
                                  LEFT JOIN model_response r ON r.session_id = s.id GROUP BY s.id'''))
    assert responses[CLAUDE_A] == 4
    assert responses[CLAUDE_B] == 1
    assert responses[CODEX_CHILD] == 1
    assert responses[CODEX_OLD] == 1
    assert query(db, "SELECT count(*) FROM model_response WHERE external_id = 'msg_a1'") == [(1,)]

    rel = {ext: (relation, parent) for ext, relation, parent in query(
        db, 'SELECT s.external_id, s.relation, p.external_id FROM session s '
            'LEFT JOIN session p ON p.id = s.parent_session_id')}
    assert rel[CLAUDE_B] == ('resume', CLAUDE_A)
    assert rel[CODEX_CHILD] == ('subagent', CODEX_PARENT)

    again = cli.ok('ingest').json
    assert again['files'] == 0
    assert counts(db) == before


def test_codex_input_tokens_are_uncached_in_both_formats(cli):
    """Catches Codex cached input being counted twice, as input and as cache_read."""
    build_corpus(cli.home)
    cli.ok('ingest')
    rows = query(sessions_db(cli), '''SELECT s.external_id, r.input_tokens, r.cache_read_tokens FROM model_response r
                                      JOIN session s ON s.id = r.session_id WHERE s.source_id = 2''')
    assert sorted(rows) == sorted([(CODEX_PARENT, 600, 400), (CODEX_CHILD, 200, 100), (CODEX_OLD, 60, 20)])
    old_exec = query(sessions_db(cli), "SELECT command, exit_code FROM command_exec WHERE command = 'echo hi'")
    assert old_exec == [('echo hi', 0)]


def test_incremental_ingest_reads_only_appended_lines(cli):
    """Catches incremental runs re-reading whole files or losing lines appended after the last run."""
    build_corpus(cli.home)
    cli.ok('ingest')
    db = sessions_db(cli)
    before = counts(db)
    t = T0 + 40_000
    write_jsonl(claude_path(cli.home, CLAUDE_A), [
        claude_prompt('a-u9', 'a-a5', 'a-p9', t, 'appended prompt'),
        claude_reply('a-a9', 'a-u9', 'msg_a9', t + 1000, [{'type': 'text', 'text': 'ok'}],
                     {'input_tokens': 1, 'output_tokens': 1}),
    ], mode='a')
    r = cli.ok('ingest').json
    assert (r['files'], r['lines']) == (1, 2)
    after = counts(db)
    assert after['model_response'] == before['model_response'] + 1
    assert after['turn'] == before['turn'] + 1
    assert after['raw.event_raw'] == before['raw.event_raw'] + 2
    assert cli.ok('ingest').json['files'] == 0
    assert counts(db) == after


def test_codex_format_upgrade_across_chunks_does_not_double_count(cli):
    """Catches a format locked on a partial first chunk counting token_count and token_usage_record twice."""
    records = codex_parent_records()
    head, tail = records[:2], records[2:]
    total = {'total_token_usage': {'total_tokens': 1050},
             'last_token_usage': {'input_tokens': 1000, 'cached_input_tokens': 400, 'output_tokens': 50}}
    legacy = [{**records[3], 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': total}},
              {**records[3], 'type': 'response_item',
               'payload': {'type': 'function_call_output', 'call_id': 'call_p-t1',
                           'output': 'Process exited with code 0\nOutput:\na'}}]
    path = codex_path(cli.home, CODEX_PARENT)
    write_jsonl(path, [*head, *tail[:3], *legacy])
    cli.ok('ingest')
    write_jsonl(path, tail[3:], mode='a')
    cli.ok('ingest')
    db = sessions_db(cli)
    assert query(db, 'SELECT count(*), sum(input_tokens), sum(output_tokens) FROM model_response') == [(1, 600, 50)]
    assert query(db, "SELECT count(*) FROM action WHERE kind = 'command'") == [(1,)]


def test_resume_detection_ignores_filename_order(cli):
    """Catches a resumed file whose UUID sorts first being treated as the original session."""
    early = '00000000-0000-4000-8000-000000000009'
    write_jsonl(claude_path(cli.home, CLAUDE_A), claude_a_records())
    write_jsonl(claude_path(cli.home, early), claude_b_records(early))
    cli.ok('ingest')
    rows = query(sessions_db(cli), '''SELECT s.external_id, s.relation, p.external_id FROM session s
                                      LEFT JOIN session p ON p.id = s.parent_session_id ORDER BY s.external_id''')
    assert rows == [(early, 'resume', CLAUDE_A), (CLAUDE_A, None, None)]


def test_reingest_leaves_schema_untouched(cli):
    """Catches every ingest dropping and recreating views, which races concurrent readers."""
    build_corpus(cli.home)
    cli.ok('ingest')
    db = sessions_db(cli)
    cookie = query(db, 'PRAGMA schema_version')
    cli.ok('ingest')
    assert query(db, 'PRAGMA schema_version') == cookie


def test_codex_mixed_legacy_and_modern_turns_preserve_prior_usage(cli):
    """Catches a later turn's token_usage_record or prompt text wiping an earlier turn's token_count usage."""
    records = codex_parent_records()
    old_total = {'total_token_usage': {'total_tokens': 80},
                 'last_token_usage': {'input_tokens': 100, 'cached_input_tokens': 40, 'output_tokens': 20}}
    t1_old = [
        records[0],
        {'timestamp': records[1]['timestamp'], 'type': 'turn_context',
         'payload': {'turn_id': 't-legacy', 'model': 'gpt-5'}},
        {'timestamp': records[1]['timestamp'], 'type': 'event_msg',
         'payload': {'type': 'token_count', 'info': old_total}},
    ]
    path = codex_path(cli.home, CODEX_PARENT)
    write_jsonl(path, t1_old)
    cli.ok('ingest')

    # Appending prompt text mentioning "token_usage_record" must never wipe earlier usage.
    write_jsonl(path, [{
        'timestamp': records[2]['timestamp'], 'type': 'response_item',
        'payload': {'id': 'm-mention', 'type': 'message', 'role': 'user',
                    'content': [{'type': 'input_text', 'text': 'inspect "token_usage_record" schema'}]},
    }], mode='a')
    cli.ok('ingest')
    db = sessions_db(cli)
    assert query(db, 'SELECT count(*), sum(input_tokens), sum(output_tokens) FROM model_response') == [(1, 60, 20)]

    # Appending a modern turn with token_usage_record preserves turn 1 and adds turn 2 once.
    write_jsonl(path, records[1:], mode='a')
    cli.ok('ingest')
    assert query(db, 'SELECT count(*), sum(input_tokens), sum(output_tokens) FROM model_response') == [(2, 660, 70)]


def test_ingest_with_fresh_raw_db_initializes_raw_table(cli, tmp_path):
    """Catches skipping raw.event_raw creation when sessions.db is already at current schema_sha1."""
    build_corpus(cli.home)
    cli.ok('ingest')
    t = T0 + 50_000
    write_jsonl(claude_path(cli.home, CLAUDE_A), [
        claude_prompt('a-u10', 'a-a5', 'a-p10', t, 'new line into fresh raw db'),
    ], mode='a')
    fresh_raw = tmp_path / 'fresh-raw.db'
    r = cli.ok('ingest', '--raw', fresh_raw).json
    assert r['lines'] == 1
    assert fresh_raw.exists()


def test_ingest_if_idle_skips_when_locked_and_path_reports_last_sync(cli):
    """Catches overlapping scheduled ingests failing with SQLite lock errors and path omitting freshness metadata."""
    import fcntl

    build_corpus(cli.home)
    cli.ok('ingest')
    path_info = cli.ok('path').json
    assert isinstance(path_info['last_sync'].get('logs'), int)

    lock_file = Path(path_info['sessions']).parent / '.ingest.lock'
    with lock_file.open('a+') as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            skipped = cli.ok('ingest', '--if-idle').json
            assert skipped['skipped'] == 'locked'
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_automated_prompts_do_not_contaminate_human_triggers(cli):
    """Catches T3 notifications, PR watches, hive-chat <hc> messages, and CLI worker briefs being tagged as human."""
    sid = '11111111-1111-4000-8000-000000000042'
    prompts = [
        # Automated: system_notification
        ('u1', 'p1', '[T3 Code: scheduled task "Nightly check" fired at 03:00]', 'system_notification'),
        ('u2', 'p2', '[T3 Code: this message came through T3 Code worktree handoff]', 'system_notification'),
        ('u3', 'p3', 'Context handoff (from prior thread)\nSummary here', 'system_notification'),
        ('u4', 'p4', 'Pull request #1810 was merged into develop, so T3 Code stopped watching it.', 'system_notification'),
        ('u5', 'p5', 'PR #1811 (https://github.com/Sopodam/sopodam-web/pull/1811) conflicts with its base branch.', 'system_notification'),
        ('u6', 'p6', '<task-notification><task-id>abc</task-id></task-notification>', 'system_notification'),
        # Automated: peer (<hc> raw and wrapped in <pasted_content>)
        ('u7', 'p7', '<hc from="t14ff coordinator">verdict clean at abc123</hc>', 'peer'),
        ('u8', 'p8', '<pasted_content id="09bc">\n<hc from="t13yw sov-coordinator">Coordinator: base fixed.</hc>\n</pasted_content>', 'peer'),
        # Automated: parent_agent (CLI-spawned worker briefs)
        ('u9', 'p9', '/home/shiro/pstack/skills/poteto-mode/worker.md — Read your brief and execute.', 'parent_agent'),
        ('u10', 'p10', 'Read your slice.\nWrite your result to a file whose last nonempty line is DONE.', 'parent_agent'),
        # Genuine human prompts that MUST remain human
        ('u11', 'p11', '진행상황 어떻게 되나요?', 'human'),
        ('u12', 'p12', '<command-message>pstack:interrogate</command-message>\n<command-name>/pstack:interrogate</command-name>\n<command-args>~/.claude/state/pstack/store/x</command-args>', 'human'),
        ('u13', 'p13', '[Request interrupted by user]', 'human'),
        ('u14', 'p14', '<pasted_content id="af42">\n지금 흐름 (유료 주문) 확인해봐요\n</pasted_content>', 'human'),
    ]
    records = []
    parent_uuid = None
    for idx, (uid, pid, text, _expected) in enumerate(prompts):
        t = T0 + idx * 10_000
        records.append(claude_prompt(uid, parent_uuid, pid, t, text))
        aid = f'a{idx + 1}'
        records.append(claude_reply(aid, uid, f'msg_{idx + 1}', t + 1000, [{'type': 'text', 'text': 'ok'}],
                                    {'input_tokens': 1, 'output_tokens': 1}))
        parent_uuid = aid
    write_jsonl(claude_path(cli.home, sid), with_session(records, sid))
    cli.ok('ingest')

    db = sessions_db(cli)
    got = dict(query(db, '''SELECT m.external_id, coalesce(t.trigger, 'human')
                            FROM turn t JOIN message m ON m.turn_id = t.id AND m.kind = 'prompt'
                            ORDER BY m.event_id'''))
    for uid, _pid, _text, expected in prompts:
        assert got[uid] == expected, f'{uid}: expected trigger={expected!r}, got {got[uid]!r}'
