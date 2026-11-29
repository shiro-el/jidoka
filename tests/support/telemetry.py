import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

T0 = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp() * 1000)
CLAUDE_A = 'aaaaaaaa-0000-4000-8000-000000000001'
CLAUDE_B = 'bbbbbbbb-0000-4000-8000-000000000002'
CODEX_PARENT = 'cccccccc-0000-4000-8000-000000000003'
CODEX_CHILD = 'cccccccc-0000-4000-8000-000000000004'
CODEX_OLD = 'dddddddd-0000-4000-8000-000000000005'
AGY_CONV = 'eeeeeeee-0000-4000-8000-000000000006'
SECOND = 1000


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat().replace('+00:00', 'Z')


def write_jsonl(path: Path, records: list[dict], mode: str = 'w') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode) as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    return path


def claude_path(home: Path, session: str, project: str = '-work-app') -> Path:
    return home / '.claude' / 'projects' / project / f'{session}.jsonl'


def claude_prompt(uuid, parent, prompt_id, ts, text, **extra):
    return {'type': 'user', 'uuid': uuid, 'parentUuid': parent, 'promptId': prompt_id, 'cwd': '/work/app',
            'timestamp': iso(ts), 'message': {'role': 'user', 'content': text}, **extra}


def claude_reply(uuid, parent, msg_id, ts, content, usage):
    return {'type': 'assistant', 'uuid': uuid, 'parentUuid': parent, 'timestamp': iso(ts),
            'message': {'id': msg_id, 'model': 'claude-test', 'role': 'assistant', 'content': content,
                        'usage': usage}}


def with_session(records: list[dict], session: str) -> list[dict]:
    return [{**r, 'sessionId': session} for r in records]


def claude_a_records() -> list[dict]:
    """Two turns: the first closes with turn_duration, the second has no explicit end."""
    return with_session(_claude_a_records(), CLAUDE_A)


def _claude_a_records() -> list[dict]:
    t = T0
    cw_split = {'input_tokens': 10, 'cache_read_input_tokens': 5, 'cache_creation_input_tokens': 1000,
                'cache_creation': {'ephemeral_1h_input_tokens': 300, 'ephemeral_5m_input_tokens': 700}}
    return [
        claude_prompt('a-u1', None, 'a-p1', t, '한국어 정규화 테스트 프롬프트'),
        claude_reply('a-a1', 'a-u1', 'msg_a1', t + 1 * SECOND, [{'type': 'text', 'text': '확인합니다'}],
                     {**cw_split, 'output_tokens': 3}),
        claude_reply('a-a2', 'a-a1', 'msg_a1', t + 2 * SECOND,
                     [{'type': 'tool_use', 'id': 'toolu_a1', 'name': 'Bash', 'input': {'command': 'ls'}}],
                     {**cw_split, 'output_tokens': 20}),
        {'type': 'user', 'uuid': 'a-u2', 'parentUuid': 'a-a2', 'timestamp': iso(t + 4 * SECOND),
         'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_a1',
                                                  'content': '도구출력전용 결과'}]},
         'toolUseResult': {'stdout': '도구출력전용 결과', 'stderr': ''}},
        claude_reply('a-a3', 'a-u2', 'msg_a2', t + 5 * SECOND, [{'type': 'text', 'text': '끝'}],
                     {'input_tokens': 4, 'cache_read_input_tokens': 100, 'cache_creation_input_tokens': 500,
                      'output_tokens': 2}),
        {'type': 'system', 'subtype': 'turn_duration', 'uuid': 'a-s1', 'parentUuid': 'a-a3',
         'durationMs': 9 * SECOND, 'timestamp': iso(t + 9 * SECOND)},
        claude_prompt('a-u3', 'a-s1', 'a-p2', t + 20 * SECOND, 'second turn'),
        claude_reply('a-a4', 'a-u3', 'msg_a3', t + 22 * SECOND, [{'type': 'text', 'text': 'x'}],
                     {'input_tokens': 1, 'output_tokens': 1}),
        claude_reply('a-a5', 'a-a4', 'msg_a4', t + 25 * SECOND, [{'type': 'text', 'text': 'y'}],
                     {'input_tokens': 1, 'output_tokens': 1}),
    ]


def claude_b_records(session: str = CLAUDE_B) -> list[dict]:
    """A resumed session: carries a copy of every record of A (still tagged with A's sessionId), then its own turn."""
    t = T0 + 60 * SECOND
    return claude_a_records() + with_session([
        claude_prompt('b-u1', 'a-a5', 'b-p1', t, 'resumed prompt'),
        claude_reply('b-a1', 'b-u1', 'msg_b1', t + SECOND, [{'type': 'text', 'text': 'z'}],
                     {'input_tokens': 2, 'output_tokens': 2}),
    ], session)


def codex_path(home: Path, session: str, *, archived: bool = False) -> Path:
    root = home / '.codex' / ('archived_sessions' if archived else 'sessions/2026/11/01')
    return root / f'rollout-2026-11-01T00-00-00-{session}.jsonl'


def codex_records(base: int, rows: list[tuple[str, dict]]) -> list[dict]:
    return [{'timestamp': iso(base + i * SECOND), 'type': t, 'payload': p, 'ordinal': i}
            for i, (t, p) in enumerate(rows)]


def codex_meta(session, base, **extra):
    return ('session_meta', {'id': session, 'cwd': '/work/app', 'cli_version': '1', 'source': 'cli',
                             'timestamp': iso(base), **extra})


def codex_turn(turn_id, base, prompt, response_id, inp, cached, *, item=True):
    md = {'turn_id': turn_id, 'content_item_kinds': ['user.text']}
    rows = [
        ('turn_context', {'turn_id': turn_id, 'model': 'gpt-test', 'effort': 'high',
                          'approval_policy': 'never', 'sandbox_policy': {'type': 'workspace-write'}}),
        ('event_msg', {'type': 'task_started', 'turn_id': turn_id, 'started_at': base}),
        ('response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': prompt}],
                           'internal_chat_message_metadata_passthrough': md}),
    ]
    if item:
        rows += [
            ('response_item', {'type': 'function_call', 'name': 'exec_command', 'arguments': '{"cmd": "ls"}',
                               'call_id': f'call_{turn_id}', 'internal_chat_message_metadata_passthrough': md}),
            ('event_msg', {'type': 'item_completed', 'turn_id': turn_id,
                           'item': {'id': f'item_{turn_id}', 'type': 'CommandExecution',
                                    'command': ['bash', '-lc', 'ls'], 'exit_code': 0, 'aggregated_output': 'a',
                                    'status': 'completed'},
                           'started_at_ms': base + 1 * SECOND, 'completed_at_ms': base + 2 * SECOND}),
            ('response_item', {'type': 'function_call_output', 'call_id': f'call_{turn_id}', 'output': 'a'}),
        ]
    rows += [
        ('token_usage_record', {'turn_id': turn_id, 'response_id': response_id,
                                'usage': {'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': 50,
                                          'reasoning_output_tokens': 10}}),
        ('event_msg', {'type': 'task_complete', 'turn_id': turn_id, 'completed_at': base + 5 * SECOND,
                       'duration_ms': 5 * SECOND}),
    ]
    return rows


def codex_parent_records() -> list[dict]:
    base = T0 + 3600 * SECOND
    return codex_records(base, [codex_meta(CODEX_PARENT, base),
                                *codex_turn('p-t1', base, 'codex 부모 프롬프트', 'resp_p1', 1000, 400)])


def codex_child_records() -> list[dict]:
    """Subagent whose first two ordinals are copies of the parent's history."""
    base = T0 + 3660 * SECOND
    parent_rows = codex_turn('p-t1', base, 'codex 부모 프롬프트', 'resp_p1', 1000, 400, item=False)
    return codex_records(base, [
        codex_meta(CODEX_CHILD, base, parent_thread_id=CODEX_PARENT, subagent_history_start_ordinal=3),
        parent_rows[2], parent_rows[3],
        *codex_turn('s-t1', base, 'child prompt', 'resp_s1', 300, 100, item=False),
    ])


def codex_old_records() -> list[dict]:
    """Pre-token_usage_record format: usage from token_count, actions from exec output and patch_apply_end."""
    base = T0 - 30 * 86400 * SECOND
    total = {'total_token_usage': {'total_tokens': 100},
             'last_token_usage': {'input_tokens': 80, 'cached_input_tokens': 20, 'output_tokens': 20}}
    return codex_records(base, [
        codex_meta(CODEX_OLD, base),
        ('turn_context', {'turn_id': 'o-t1', 'model': 'gpt-test', 'approval_policy': 'never',
                          'sandbox_policy': {'type': 'read-only'}}),
        ('response_item', {'type': 'message', 'role': 'user',
                           'content': [{'type': 'input_text', 'text': 'old codex prompt'}]}),
        ('response_item', {'type': 'function_call', 'name': 'exec_command',
                           'arguments': '{"cmd": "echo hi", "workdir": "/work/app"}', 'call_id': 'call_o1'}),
        ('response_item', {'type': 'function_call_output', 'call_id': 'call_o1',
                           'output': 'Process exited with code 0\nOutput:\nhi'}),
        ('event_msg', {'type': 'token_count', 'info': total}),
        ('event_msg', {'type': 'token_count', 'info': total}),
        ('event_msg', {'type': 'patch_apply_end', 'call_id': 'call_o2', 'turn_id': 'o-t1', 'success': True,
                       'changes': {'/work/app/a.py': {'type': 'update', 'unified_diff': '@@\n+a\n-b\n'}}}),
        ('event_msg', {'type': 'task_complete', 'turn_id': 'o-t1', 'completed_at': base + 9 * SECOND,
                       'duration_ms': 9 * SECOND}),
    ])


def agy_path(home: Path, conv: str) -> Path:
    return (home / '.gemini' / 'antigravity-cli' / 'brain' / conv / '.system_generated' / 'logs'
            / 'transcript_full.jsonl')


def agy_records(base: int = T0 + 7200 * SECOND) -> list[dict]:
    """One turn whose three parallel tool calls overlap: 9+10+11 s of call time inside 13 s of wall time."""
    calls = [{'name': 'run_command', 'args': {'CommandLine': f'"sleep {i}"'}} for i in range(3)]
    return [
        {'type': 'USER_INPUT', 'step_index': 0, 'source': 'USER_EXPLICIT',
         'content': '<USER_REQUEST>agy 병렬 작업</USER_REQUEST>', 'created_at': iso(base)},
        {'type': 'PLANNER_RESPONSE', 'step_index': 1, 'model': 'gemini-test', 'tool_calls': calls,
         'input_tokens': 100, 'cache_read_tokens': 20, 'output_tokens': 10, 'created_at': iso(base + SECOND)},
        *[{'type': 'GENERIC', 'step_index': 2 + i, 'status': 'DONE', 'content': 'Command exited with code 0.',
           'created_at': iso(base + (10 + i) * SECOND)} for i in range(3)],
        {'type': 'PLANNER_RESPONSE', 'step_index': 5, 'model': 'gemini-test', 'content': 'done', 'tool_calls': [],
         'input_tokens': 50, 'output_tokens': 5, 'created_at': iso(base + 13 * SECOND)},
    ]


def build_corpus(home: Path) -> None:
    write_jsonl(claude_path(home, CLAUDE_A), claude_a_records())
    write_jsonl(claude_path(home, CLAUDE_B), claude_b_records())
    write_jsonl(codex_path(home, CODEX_PARENT), codex_parent_records())
    write_jsonl(codex_path(home, CODEX_CHILD), codex_child_records())
    write_jsonl(codex_path(home, CODEX_OLD, archived=True), codex_old_records())
    write_jsonl(agy_path(home, AGY_CONV), agy_records())


def write_t3_state(path: Path, threads: list[dict]) -> Path:
    """Minimal T3 Code statev2.sqlite: one project and threads mapped to native provider sessions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript('''
        CREATE TABLE projection_projects (project_id TEXT, workspace_root TEXT);
        CREATE TABLE orchestration_v2_projection_threads (thread_id TEXT, project_id TEXT, title TEXT,
                                                          payload_json TEXT);
        CREATE TABLE orchestration_v2_projection_provider_threads (provider TEXT, thread_id TEXT,
                                                                   payload_json TEXT, updated_at INTEGER);
        INSERT INTO projection_projects VALUES ('proj', '/work/app');
    ''')
    for i, t in enumerate(threads):
        lineage = {'parentThreadId': t['parent'], 'relationshipToParent': 'subagent'} if t.get('parent') else {}
        c.execute('INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?)',
                  (t['thread'], 'proj', t['thread'], json.dumps({'lineage': lineage})))
        c.execute('INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, ?, ?, ?)',
                  (t['provider'], t['thread'], json.dumps({'nativeThreadRef': {'nativeId': t['native']}}), i))
    c.commit()
    c.close()
    return path
