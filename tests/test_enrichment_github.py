import json
from pathlib import Path

from support.db import query


def test_github_jobs_rerun_trap_uses_job_timestamps_not_workflow_run(cli, tmp_path):
    """Catches stale workflow_run.created_at inflating attempt-2 dispatch wait instead of job-level timestamps."""
    jobs_fixture = {
        'repo': 'acme/demo',
        'pr_number': 42,
        'workflow_run': {
            'id': 9001,
            'created_at': '2026-11-01T10:00:00Z',
            'run_attempt': 2,
        },
        'total_count': 2,
        'jobs': [
            {
                'id': 101,
                'run_id': 9001,
                'run_attempt': 1,
                'name': 'pytest',
                'status': 'completed',
                'conclusion': 'failure',
                'created_at': '2026-11-01T10:00:00Z',
                'started_at': '2026-11-01T10:00:15Z',
                'completed_at': '2026-11-01T10:02:15Z',
            },
            {
                'id': 102,
                'run_id': 9001,
                'run_attempt': 2,
                'name': 'pytest',
                'status': 'completed',
                'conclusion': 'success',
                'created_at': '2026-11-01T10:12:00Z',
                'started_at': '2026-11-01T10:12:20Z',
                'completed_at': '2026-11-01T10:14:20Z',
            },
        ],
    }
    fixture_path = tmp_path / 'jobs.json'
    fixture_path.write_text(json.dumps(jobs_fixture))

    res = cli.ok('ingest', '--github-jobs', fixture_path).json
    summary = res['enrichment']['github_jobs'][0]
    assert summary['jobs_processed'] == 2
    assert summary['rerun_count'] == 1
    assert summary['dispatch_wait_ms'] == 35_000
    assert summary['execution_ms'] == 240_000
    assert summary['rerun_delay_ms'] == 585_000
    assert summary['flake_wasted_ms'] == 135_000
    assert summary['ignored_workflow_run_created_at'] == 1

    attempt_by_num = {a['attempt']: a for a in summary['attempts']}
    assert attempt_by_num[1]['dispatch_wait_ms'] == 15_000
    assert attempt_by_num[2]['dispatch_wait_ms'] == 20_000
    assert attempt_by_num[2]['rerun_delay_ms'] == 585_000

    db = Path(cli.ok('path').json['sessions'])
    rows = query(
        db,
        '''SELECT external_id, bucket, end_ms - start_ms
           FROM wait_interval ORDER BY external_id''',
    )
    assert rows == [
        ('gh-job:9001:pytest:101:attempt:1:dispatch', 'ci', 15_000),
        ('gh-job:9001:pytest:101:attempt:1:exec', 'ci', 120_000),
        ('gh-job:9001:pytest:102:attempt:2:dispatch', 'ci', 20_000),
        ('gh-job:9001:pytest:102:attempt:2:exec', 'ci', 120_000),
        ('gh-job:9001:pytest:102:attempt:2:rerun_delay', 'ci', 585_000),
    ]

    cli.ok('ingest', '--github-jobs', fixture_path)
    assert query(db, 'SELECT count(*) FROM wait_interval')[0][0] == 5


def test_github_prs_enrichment_populates_work_item_verdict_and_review_wait(cli, tmp_path):
    """Catches PR reviews conflating COMMENTED with PASS or classifying diffs from PR title."""
    prs_fixture = [
        {
            'number': 42,
            'repo': 'acme/demo',
            'title': 'chore: mechanical docs tweak',
            'createdAt': '2026-11-01T10:00:00Z',
            'mergedAt': '2026-11-01T11:00:00Z',
            'additions': 12,
            'deletions': 2,
            'files': [
                {'path': 'migrations/002_index.sql', 'additions': 12, 'deletions': 2,
                 'patch': '@@ -0,0 +1,2 @@\n+CREATE INDEX ix_a ON users(id);\n'},
            ],
            'reviews': [
                {'reviewer_model': 'gpt-review', 'state': 'COMMENTED', 'submittedAt': '2026-11-01T10:15:00Z'},
                {'reviewer_model': 'claude-review', 'state': 'CHANGES_REQUESTED',
                 'submittedAt': '2026-11-01T10:30:00Z'},
                {'reviewer_model': 'claude-review', 'state': 'APPROVED', 'submittedAt': '2026-11-01T10:45:00Z'},
            ],
        }
    ]
    prs_path = tmp_path / 'prs.json'
    prs_path.write_text(json.dumps(prs_fixture))

    res = cli.ok('ingest', '--github-prs', prs_path).json
    summary = res['enrichment']['github_prs'][0]
    assert summary['work_items'] == 1
    assert summary['verdicts'] == 3
    assert summary['review_waits'] == 3

    db = Path(cli.ok('path').json['sessions'])
    assert query(db, 'SELECT repo, pr_number, diff_class, files FROM work_item') == [('acme/demo', 42, 'db', 1)]
    assert query(
        db,
        'SELECT reviewer_model, round, verdict FROM verdict ORDER BY reviewer_model, round',
    ) == [
        ('claude-review', 1, 'FAIL'),
        ('claude-review', 2, 'PASS'),
        ('gpt-review', 1, 'NO_VERDICT'),
    ]
    assert query(db, "SELECT count(*), sum(end_ms - start_ms) FROM wait_interval WHERE bucket = 'review'") == [
        (3, 2_700_000)
    ]


def test_github_prs_preserves_owner_and_avoids_cross_owner_collision(cli, tmp_path):
    """Catches stripping owner from owner/repo causing acme/demo#1 and other/demo#1 to collide."""
    p1 = tmp_path / 'pr1.json'
    p1.write_text(json.dumps({
        'number': 1,
        'repo': 'acme/demo',
        'files': [{'path': 'migrations/001.sql', 'patch': '+CREATE TABLE a(id INT);'}],
        'reviews': [{'reviewer_model': 'rev', 'state': 'CHANGES_REQUESTED'}],
    }))
    p2 = tmp_path / 'pr2.json'
    p2.write_text(json.dumps({
        'number': 1,
        'repo': 'other/demo',
        'files': [{'path': 'app.py', 'patch': '+def f(x):\n+    return x + 1'}],
        'reviews': [{'reviewer_model': 'rev', 'state': 'APPROVED'}],
    }))
    cli.ok('ingest', '--github-prs', p1)
    cli.ok('ingest', '--github-prs', p2)
    db = Path(cli.ok('path').json['sessions'])
    rows = query(
        db,
        '''SELECT w.repo, w.pr_number, w.diff_class, v.verdict
           FROM work_item w JOIN verdict v ON v.work_item_id = w.id
           ORDER BY w.repo''',
    )
    assert rows == [
        ('acme/demo', 1, 'db', 'FAIL'),
        ('other/demo', 1, 'logic', 'PASS'),
    ]


def test_github_jobs_paginated_envelopes_and_sequential_calls_preserve_rerun_delay(cli, tmp_path):
    """Catches paginated job envelopes dropping cross-attempt rerun delay."""
    page1 = {
        'repo': 'acme/demo',
        'pr_number': 5,
        'workflow_run': {'id': 700, 'created_at': '2026-11-01T10:00:00Z', 'repository': None},
        'jobs': [{
            'id': 1, 'run_id': 700, 'run_attempt': 1, 'name': 'test', 'conclusion': 'failure',
            'created_at': '2026-11-01T10:00:00Z',
            'started_at': '2026-11-01T10:00:10Z',
            'completed_at': '2026-11-01T10:01:00Z',
        }],
    }
    page2 = {
        'repo': 'acme/demo',
        'pr_number': 5,
        'workflow_run': {'id': 700, 'created_at': '2026-11-01T10:00:00Z', 'repository': None},
        'jobs': [{
            'id': 2, 'run_id': 700, 'run_attempt': 2, 'name': 'test', 'conclusion': 'success',
            'created_at': '2026-11-01T10:02:20Z',
            'started_at': '2026-11-01T10:02:30Z',
            'completed_at': '2026-11-01T10:03:30Z',
        }],
    }
    paginated = tmp_path / 'paginated.json'
    paginated.write_text(json.dumps([page1, page2]))
    res = cli.ok('ingest', '--github-jobs', paginated).json['enrichment']['github_jobs'][0]
    assert res['rerun_count'] == 1
    assert res['rerun_delay_ms'] == 80_000

    p1_path = tmp_path / 'p1.json'
    p2_path = tmp_path / 'p2.json'
    page1_seq = {
        **page1,
        'workflow_run': {'id': 701, 'repository': None},
        'jobs': [{**page1['jobs'][0], 'id': 11, 'run_id': 701}],
    }
    page2_seq = {
        **page2,
        'workflow_run': {'id': 701, 'repository': None},
        'jobs': [{**page2['jobs'][0], 'id': 12, 'run_id': 701}],
    }
    p1_path.write_text(json.dumps(page1_seq))
    p2_path.write_text(json.dumps(page2_seq))
    cli.ok('ingest', '--github-jobs', p1_path)
    seq_res = cli.ok('ingest', '--github-jobs', p2_path).json['enrichment']['github_jobs'][0]
    assert seq_res['rerun_count'] == 1
    assert seq_res['rerun_delay_ms'] == 80_000


def test_github_enrichment_rejects_malformed_types_with_exit_2_no_traceback(cli, tmp_path):
    """Catches malformed PR/job JSON types leaking ValueError/AttributeError as exit 1 tracebacks."""
    bad_pr = tmp_path / 'bad_pr.json'
    bad_pr.write_text(json.dumps({'number': 'oops'}))
    r1 = cli.run('ingest', '--github-prs', bad_pr)
    assert r1.code == 2
    assert 'Traceback' not in r1.stderr

    bad_job = tmp_path / 'bad_job.json'
    bad_job.write_text(json.dumps({'workflow_run': {'id': 1, 'repository': None}, 'jobs': [{'id': 'oops'}]}))
    r2 = cli.run('ingest', '--github-jobs', bad_job)
    assert r2.code == 2
    assert 'Traceback' not in r2.stderr
