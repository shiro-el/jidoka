from pathlib import Path

from support.db import query
from support.telemetry import (
    AGY_CONV,
    CLAUDE_A,
    T0,
    agy_path,
    agy_records,
    claude_a_records,
    claude_path,
    claude_prompt,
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
