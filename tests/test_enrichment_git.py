import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from support.db import query
from support.repo import git

BASE_TS = int(datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC).timestamp())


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


def _revert(repo: Path, sha: str, ts_sec: int) -> str:
    env = {
        **os.environ,
        'GIT_AUTHOR_DATE': f'{ts_sec} +0000',
        'GIT_COMMITTER_DATE': f'{ts_sec} +0000',
    }
    subprocess.run(
        ['git', '-C', str(repo), 'revert', '--no-edit', sha],
        env=env, capture_output=True, text=True, check=True,
    )
    return git(repo, 'rev-parse', 'HEAD').strip()


def test_git_enrichment_classifies_from_diff_and_tracks_reverts_and_hotfixes(cli, tmp_path):
    """Catches branch/title-based diff classification, wrong discovery_delay_ms, and non-idempotent re-runs."""
    repo = tmp_path / 'sample-app'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'dev@example.invalid')
    git(repo, 'config', 'user.name', 'dev')

    (repo / 'billing.py').write_text('def compute_tax(amount):\n    return amount * 0.1\n')
    _commit(repo, 'chore: bootstrap billing (#1)', BASE_TS)

    git(repo, 'checkout', '-qb', 'chore/mechanical-rename')
    (repo / 'migrations').mkdir()
    (repo / 'migrations' / '001_users.sql').write_text('CREATE TABLE users (id INTEGER PRIMARY KEY);\n')
    _commit(repo, 'chore: mechanical rename only (#2)', BASE_TS + 600)

    git(repo, 'checkout', '-qb', 'wave-db-migration')
    (repo / 'billing.py').write_text(
        'def compute_tax(amount):\n    if amount < 0:\n        raise ValueError("neg")\n    return amount * 0.2\n'
    )
    logic_sha = _commit(repo, 'db: schema migration wave 1 (#3)', BASE_TS + 1200)

    git(repo, 'checkout', '-qb', 'feat/db-schema-rewrite')
    (repo / 'billing.py').write_text(
        'def calculate_tax(amount):\n    if amount < 0:\n        raise ValueError("neg")\n    return amount * 0.2\n'
    )
    (repo / 'caller.py').write_text('from billing import calculate_tax\n')
    _commit(repo, 'feat: db migration rewrite (#4)', BASE_TS + 1800)

    (repo / 'billing.py').write_text(
        'def compute_tax(amount):\n    if amount < 0:\n        raise ValueError("neg")\n    return amount * 0.2\n'
    )
    (repo / 'caller.py').write_text('from billing import compute_tax\n')
    _commit(repo, 'feat: revert rename (#5)', BASE_TS + 2400)

    git(repo, 'mv', 'caller.py', 'billing_caller.py')
    _commit(repo, 'feat: db migration file move (#6)', BASE_TS + 3000)

    _revert(repo, logic_sha, BASE_TS + 4800)

    (repo / 'billing.py').write_text(
        'def compute_tax(amount):\n    if amount <= 0:\n        return 0\n    return amount * 0.15\n'
    )
    _commit(repo, 'hotfix: fix regression from #3 (#7)', BASE_TS + 8400)

    res = cli.ok('ingest', '--git', repo).json
    assert res['logs_ingested'] is False
    assert res['session_count_in_db'] == 0
    git_summary = res['enrichment']['git'][0]
    assert git_summary['repo'] == 'sample-app'
    assert git_summary['commits_inspected'] == 8

    db = Path(cli.ok('path').json['sessions'])
    classes = dict(query(db, 'SELECT pr_number, diff_class FROM work_item WHERE repo = ?', ('sample-app',)))
    assert classes[2] == 'db'
    assert classes[3] == 'logic'
    assert classes[5] == 'mechanical'
    assert classes[6] == 'mechanical'

    escapes = query(
        db,
        '''SELECT w.pr_number, e.source, e.discovery_delay_ms
           FROM defect_escape e JOIN work_item w ON w.id = e.work_item_id
           WHERE w.repo = 'sample-app'
           ORDER BY e.detected_at''',
    )
    assert escapes == [
        (3, 'hotfix', 3_600_000),
        (3, 'hotfix', 7_200_000),
    ]

    before_items = query(db, 'SELECT count(*) FROM work_item')[0][0]
    before_escapes = query(db, 'SELECT count(*) FROM defect_escape')[0][0]
    cli.ok('ingest', '--git', repo)
    assert query(db, 'SELECT count(*) FROM work_item')[0][0] == before_items
    assert query(db, 'SELECT count(*) FROM defect_escape')[0][0] == before_escapes


def test_git_enrichment_rejects_non_repo_path(cli, tmp_path):
    """Catches invalid --git paths leaking tracebacks instead of exiting 2."""
    plain = tmp_path / 'not-a-repo'
    plain.mkdir()
    r = cli.run('ingest', '--git', plain)
    assert r.code == 2
    assert 'Traceback' not in r.stderr


def test_git_enrichment_classifies_expression_swap_as_logic_not_mechanical(cli, tmp_path):
    """Catches `return max(values)` -> `return min(values)` being misclassified as a mechanical rename."""
    repo = tmp_path / 'swap-app'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'dev@example.invalid')
    git(repo, 'config', 'user.name', 'dev')

    (repo / 'stats.py').write_text('def pick(values):\n    return max(values)\n')
    _commit(repo, 'feat: initial picker (#1)', BASE_TS)

    (repo / 'stats.py').write_text('def pick(values):\n    return min(values)\n')
    _commit(repo, 'fix: switch aggregation (#2)', BASE_TS + 600)

    cli.ok('ingest', '--git', repo)
    db = Path(cli.ok('path').json['sessions'])
    classes = dict(query(db, "SELECT pr_number, diff_class FROM work_item WHERE repo = 'swap-app'"))
    assert classes[2] == 'logic'


def test_deduplicate_work_items_merges_bare_and_qualified_prs_without_fk_conflicts(tmp_path):
    """Catches parent/child UNIQUE violations when merging duplicate bare-name and owner/repo work_items."""
    from jidoka.telemetry.base import deduplicate_work_items
    from jidoka.telemetry.db import DB

    db = DB(str(tmp_path / 'dedup.db'), str(tmp_path / 'raw.db'))
    c = db.c
    c.execute(
        "INSERT INTO work_item(id, repo, pr_number, diff_class, files, merged_at) "
        "VALUES (1, 'app', 42, 'db', 3, 1000)"
    )
    c.execute(
        "INSERT INTO work_item(id, repo, pr_number, diff_class, files, merged_at) "
        "VALUES (2, 'Acme/app', 42, 'unknown', 5, 2000)"
    )
    # Overlapping verdict + defect_escape + wait_interval + work_item_file across both parents.
    c.execute("INSERT INTO verdict(work_item_id, reviewer_model, round, verdict) VALUES (1, 'rev-a', 1, 'FAIL')")
    c.execute("INSERT INTO verdict(work_item_id, reviewer_model, round, verdict) VALUES (2, 'rev-a', 1, 'FAIL')")
    c.execute("INSERT INTO verdict(work_item_id, reviewer_model, round, verdict) VALUES (1, 'rev-b', 1, 'PASS')")
    c.execute(
        "INSERT INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms) "
        "VALUES (1, 5000, 'high', 'hotfix', 100)"
    )
    c.execute(
        "INSERT INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms) "
        "VALUES (2, 5000, 'high', 'hotfix', 100)"
    )
    c.execute(
        "INSERT INTO wait_interval(external_id, work_item_id, start_ms, end_ms, bucket) "
        "VALUES ('w1', 1, 100, 200, 'ci')"
    )
    c.execute("INSERT INTO work_item_file(work_item_id, path) VALUES (1, 'migrations/001.sql')")
    c.commit()

    res = deduplicate_work_items(c)
    c.commit()
    assert res['merged_duplicates'] == 1
    rows = c.execute('SELECT id, repo, repo_key, diff_class, files, merged_at FROM work_item').fetchall()
    assert rows == [(2, 'Acme/app', 'acme/app', 'db', 5, 2000)]
    assert c.execute('SELECT count(*) FROM verdict WHERE work_item_id = 2').fetchone()[0] == 2
    assert c.execute('SELECT count(*) FROM defect_escape WHERE work_item_id = 2').fetchone()[0] == 1
    assert c.execute('SELECT work_item_id FROM wait_interval WHERE external_id = ?', ('w1',)).fetchone()[0] == 2
    assert c.execute('SELECT path FROM work_item_file WHERE work_item_id = 2').fetchall() == [('migrations/001.sql',)]
    assert c.execute('PRAGMA foreign_key_check').fetchall() == []
    # Idempotent on re-run.
    assert deduplicate_work_items(c)['merged_duplicates'] == 0
    c.close()


def test_incremental_git_preserves_historical_escape_targets_and_dedupes_worktrees(cli, tmp_path):
    """Catches incremental git missing pre-cursor escape targets, rescanning worktrees twice, or ignoring --no-git."""
    from support.telemetry import CLAUDE_A, T0, claude_path, claude_prompt, claude_reply, write_jsonl

    repo = tmp_path / 'inc-app'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'dev@example.invalid')
    git(repo, 'config', 'user.name', 'dev')

    (repo / 'app.py').write_text('def calc(x):\n    return x + 1\n')
    sha1 = _commit(repo, 'feat: initial calc (#10)', BASE_TS)

    # Create a second git worktree pointing to the same repo.
    wt = tmp_path / 'inc-app-wt'
    git(repo, 'worktree', 'add', '-q', '-b', 'wt-branch', str(wt))

    # Write sessions pointing to both main repo and worktree.
    p_main = claude_prompt('u1', None, 'p1', T0, 'main work')
    p_main['cwd'] = str(repo)
    p_wt = claude_prompt('u2', None, 'p2', T0 + 2000, 'wt work')
    p_wt['cwd'] = str(wt)
    write_jsonl(claude_path(cli.home, CLAUDE_A), [
        {**p_main, 'sessionId': CLAUDE_A},
        {**claude_reply('a1', 'u1', 'm1', T0 + 1000, [{'type': 'text', 'text': 'ok'}],
                        {'input_tokens': 1, 'output_tokens': 1}), 'sessionId': CLAUDE_A},
    ])
    other_sid = 'aaaaaaaa-0000-4000-8000-000000000099'
    write_jsonl(claude_path(cli.home, other_sid), [
        {**p_wt, 'sessionId': other_sid},
        {**claude_reply('a2', 'u2', 'm2', T0 + 3000, [{'type': 'text', 'text': 'ok'}],
                        {'input_tokens': 1, 'output_tokens': 1}), 'sessionId': other_sid},
    ])

    # --no-git skips auto-git completely.
    r_nogit = cli.ok('ingest', '--no-git').json
    assert 'enrichment' not in r_nogit

    # Default ingest discovers the repo once (deduping worktree) and ingests commit 1.
    r1 = cli.ok('ingest').json
    git_res1 = r1['enrichment']['git']
    assert len(git_res1) == 1
    assert git_res1[0]['commits_inspected'] == 1

    # Add a hotfix referencing pre-cursor commit sha1, then run incremental ingest.
    (repo / 'app.py').write_text('def calc(x):\n    return max(0, x + 1)\n')
    _commit(repo, f'hotfix: fix regression introduced in {sha1[:8]} (#11)', BASE_TS + 3600)

    r2 = cli.ok('ingest').json
    git_res2 = r2['enrichment']['git']
    assert len(git_res2) == 1
    assert git_res2[0]['incremental'] is True
    assert git_res2[0]['commits_inspected'] == 1
    assert git_res2[0]['defect_escapes'] == 1

    db = Path(cli.ok('path').json['sessions'])
    escapes = query(
        db,
        '''SELECT w.pr_number, e.discovery_delay_ms
           FROM defect_escape e JOIN work_item w ON w.id = e.work_item_id''',
    )
    assert escapes == [(10, 3_600_000)]

    # Re-running with no new commits is an O(1) up-to-date short-circuit.
    r3 = cli.ok('ingest').json
    assert r3['enrichment']['git'][0]['up_to_date'] is True
    assert r3['enrichment']['git'][0]['commits_inspected'] == 0


def test_git_enrichment_survives_non_utf8_diff(cli, tmp_path):
    """Catches a Latin-1 source file in history crashing ingest with UnicodeDecodeError."""
    repo = tmp_path / 'latin1-app'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'dev@example.invalid')
    git(repo, 'config', 'user.name', 'dev')
    (repo / 'legacy.c').write_bytes('/* caf\xe9 */\nint x = 1;\n'.encode('latin-1'))
    _commit(repo, 'feat: legacy source (#1)', BASE_TS)

    cli.ok('ingest', '--git', repo)
    db = Path(cli.ok('path').json['sessions'])
    assert query(db, "SELECT pr_number FROM work_item WHERE repo = 'latin1-app'") == [(1,)]
