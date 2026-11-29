import sqlite3
from pathlib import Path

from support.db import query
from support.telemetry import AGY_CONV, CLAUDE_A, T0, build_corpus


def ingested(cli) -> Path:
    build_corpus(cli.home)
    cli.ok('ingest')
    return Path(cli.ok('path').json['sessions'])


def test_turn_end_is_reconstructed_from_last_response(cli):
    """Catches NULL turn.ended_at turning into zero-length or missing intervals."""
    db = ingested(cli)
    rows = query(db, '''SELECT t.external_id, i.start_ms, i.end_ms, i.end_source
                        FROM v_canonical_turn_interval i JOIN turn t ON t.id = i.turn_id
                        WHERE t.external_id IN ('a-p1', 'a-p2') ORDER BY t.external_id''')
    assert rows == [('a-p1', T0, T0 + 9000, 'explicit'), ('a-p2', T0 + 20_000, T0 + 25_000, 'inferred_response')]


def test_cache_write_splits_into_5m_and_1h(cli):
    """Catches 1h cache writes being priced at the 5m rate, or missing cache data reported as zero."""
    db = ingested(cli)
    rows = dict(query(db, '''SELECT r.external_id, c.cw5m || '/' || c.cw1h FROM v_canonical_model_response c
                             JOIN model_response r ON r.id = c.response_id'''))
    assert rows['msg_a1'] == '700/300'
    assert rows['msg_a2'] == '500/0'
    assert query(db, '''SELECT cw5m, cw1h FROM v_canonical_model_response c JOIN model_response r
                        ON r.id = c.response_id WHERE r.external_id = 'resp_p1' ''') == [(None, None)]


def test_antigravity_wall_time_ignores_overlapping_tool_durations(cli):
    """Catches wall time derived by summing parallel Antigravity tool calls (30 s) instead of the turn (13 s)."""
    db = ingested(cli)
    [(wall, tool_sum)] = query(db, '''
        SELECT i.end_ms - i.start_ms, (SELECT sum(duration_ms) FROM tool_call tc WHERE tc.turn_id = i.turn_id)
        FROM v_canonical_turn_interval i JOIN session s ON s.id = i.session_id WHERE s.external_id = ?''',
        (AGY_CONV,))
    assert (wall, tool_sum) == (13_000, 30_000)


def test_run_view_groups_copies_under_one_root(cli):
    """Catches a resumed session being counted as an independent run."""
    db = ingested(cli)
    roots = query(db, '''SELECT DISTINCT root.external_id FROM v_canonical_run r
                         JOIN session root ON root.id = r.root_session_id
                         WHERE r.source = 'claude' ''')
    assert roots == [(CLAUDE_A,)]


def test_known_1h_cache_write_survives_missing_total(cli):
    """Catches a known 1h cache write being hidden because the total cache write was not logged."""
    db = ingested(cli)
    c = sqlite3.connect(db)
    c.execute('''INSERT INTO model_response(session_id, external_id, cache_write_tokens, cache_write_1h_tokens)
                 VALUES (1, 'msg_only_1h', NULL, 300)''')
    c.commit()
    c.close()
    assert query(db, '''SELECT cw5m, cw1h FROM v_canonical_model_response c JOIN model_response r
                        ON r.id = c.response_id WHERE r.external_id = 'msg_only_1h' ''') == [(None, 300)]
