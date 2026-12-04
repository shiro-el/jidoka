import json
from pathlib import Path

from support.db import query
from support.telemetry import CLAUDE_A, T0, build_corpus

from jidoka.telemetry.db import DB
from jidoka.telemetry.github_sync import sync_github_jobs, sync_github_prs


def test_merged_pr_ci_run_links_via_head_branch_and_head_sha_when_pull_requests_empty(cli, tmp_path):
    """Catches GitHub clearing workflow_run.pull_requests=[] on merged PRs, leaving CI waits unlinked."""
    build_corpus(cli.home)
    cli.ok('ingest')
    db_file = Path(cli.ok('path').json['sessions'])

    # Seed a feature-branch session matching the merged PR branch and repo.
    db = DB(str(db_file), str(db_file.parent / 'raw.db'))
    try:
        db.begin()
        rid = db.dim('repo', key='acme/demo', name='demo', remote_url='https://github.com/acme/demo.git')
        wid = db.dim('workdir', path='/tmp/acme-demo-wt')
        db.x('UPDATE workdir SET repo_id = ?, repo_checked = 1 WHERE id = ?', (rid, wid))
        db.x(
            "UPDATE session SET git_branch = 'feat/merged-slice', workdir_id = ? WHERE external_id = ?",
            (wid, CLAUDE_A),
        )
        claude_sid = int(db.one('SELECT id FROM session WHERE external_id = ?', (CLAUDE_A,)))
        db.x('COMMIT')
    finally:
        db.c.close()

    prs_path = tmp_path / 'prs.json'
    prs_path.write_text(json.dumps([
        {
            'number': 101,
            'repo': 'acme/demo',
            'headRefName': 'feat/merged-slice',
            'headRefOid': 'deadbeef101',
            'createdAt': '2026-11-01T09:50:00Z',
            'mergedAt': '2026-11-01T10:10:00Z',
            'files': [{'path': 'src/app.py', 'additions': 12, 'deletions': 2}],
        },
        {
            'number': 102,
            'repo': 'acme/demo',
            'headRefName': 'feat/by-sha',
            'headRefOid': 'cafebabe102',
            'createdAt': '2026-11-01T09:55:00Z',
            'mergedAt': '2026-11-01T10:15:00Z',
            'files': [{'path': 'src/other.py', 'additions': 5, 'deletions': 1}],
        },
    ]))
    cli.ok('ingest', '--github-prs', prs_path)

    jobs_path = tmp_path / 'jobs.json'
    jobs_path.write_text(json.dumps([
        # Merged PR run: pull_requests is [], head_sha differs (squash/earlier commit), matched via head_branch.
        {
            'repo': 'acme/demo',
            'workflow_run': {
                'id': 7001,
                'head_branch': 'feat/merged-slice',
                'head_sha': 'earliercommit001',
                'pull_requests': [],
                'run_attempt': 1,
            },
            'jobs': [{
                'id': 8001,
                'run_id': 7001,
                'run_attempt': 1,
                'name': 'merge gate',
                'created_at': '2026-11-01T00:05:00Z',
                'started_at': '2026-11-01T00:05:05Z',
                'completed_at': '2026-11-01T00:07:05Z',
            }],
        },
        # Matched via exact head_sha even on a shared branch name.
        {
            'repo': 'acme/demo',
            'workflow_run': {
                'id': 7002,
                'head_branch': 'develop',
                'head_sha': 'cafebabe102',
                'pull_requests': [],
                'run_attempt': 1,
            },
            'jobs': [{
                'id': 8002,
                'run_id': 7002,
                'run_attempt': 1,
                'name': 'merge gate',
                'created_at': '2026-11-01T10:05:00Z',
                'started_at': '2026-11-01T10:05:04Z',
                'completed_at': '2026-11-01T10:06:04Z',
            }],
        },
        # Shared branch with unknown SHA must NOT falsely attach to any PR.
        {
            'repo': 'acme/demo',
            'workflow_run': {
                'id': 7003,
                'head_branch': 'develop',
                'head_sha': 'unmatched999',
                'pull_requests': [],
                'run_attempt': 1,
            },
            'jobs': [{
                'id': 8003,
                'run_id': 7003,
                'run_attempt': 1,
                'name': 'nightly',
                'created_at': '2026-11-01T10:08:00Z',
                'started_at': '2026-11-01T10:08:02Z',
                'completed_at': '2026-11-01T10:09:02Z',
            }],
        },
    ]))
    cli.ok('ingest', '--github-jobs', jobs_path)

    rows = query(
        db_file,
        '''SELECT wi.external_id, w.pr_number, wi.session_id
           FROM wait_interval wi
           LEFT JOIN work_item w ON w.id = wi.work_item_id
           WHERE wi.bucket = 'ci' AND wi.external_id LIKE '%:exec'
           ORDER BY wi.external_id''',
    )
    assert rows == [
        ('gh-job:7001:merge_gate:8001:attempt:1:exec', 101, claude_sid),
        ('gh-job:7002:merge_gate:8002:attempt:1:exec', 102, None),
        ('gh-job:7003:nightly:8003:attempt:1:exec', None, None),
    ]
    wi_refs = query(
        db_file,
        'SELECT pr_number, head_branch, head_sha FROM v_canonical_work_item ORDER BY pr_number',
    )
    assert wi_refs == [
        (101, 'feat/merged-slice', 'deadbeef101'),
        (102, 'feat/by-sha', 'cafebabe102'),
    ]


def test_cached_ci_run_backfills_missing_links_on_resync(cli):
    """Catches cached CI runs staying permanently unlinked when PR refs arrive in a later sync."""
    build_corpus(cli.home)
    cli.ok('ingest')
    db_file = Path(cli.ok('path').json['sessions'])
    db = DB(str(db_file), str(db_file.parent / 'raw.db'))
    now_ms = T0 + 3_600_000

    def run_jobs_runner(args: list[str]) -> str:
        endpoint = args[1]
        if '/actions/runs?' in endpoint:
            return json.dumps({
                'workflow_runs': [{
                    'id': 9100,
                    'created_at': '2026-11-01T00:05:00Z',
                    'run_attempt': 1,
                    'head_branch': 'feat/late-pr',
                    'head_sha': 'abc123late',
                    'pull_requests': [],
                }],
            })
        if '/actions/runs/9100/jobs' in endpoint:
            return json.dumps({
                'jobs': [{
                    'id': 9101,
                    'run_id': 9100,
                    'run_attempt': 1,
                    'name': 'diff gate',
                    'created_at': '2026-11-01T00:05:00Z',
                    'started_at': '2026-11-01T00:05:05Z',
                    'completed_at': '2026-11-01T00:06:05Z',
                }],
            })
        raise AssertionError(f'unexpected gh call: {args}')

    def pr_runner(args: list[str]) -> str:
        assert args[:2] == ['api', 'graphql']
        return json.dumps({
            'data': {
                'repository': {
                    'pullRequests': {
                        'pageInfo': {'hasNextPage': False, 'endCursor': None},
                        'nodes': [{
                            'number': 205,
                            'headRefName': 'feat/late-pr',
                            'headRefOid': 'abc123late',
                            'createdAt': '2026-11-01T00:04:00Z',
                            'updatedAt': '2026-11-01T00:10:00Z',
                            'mergedAt': '2026-11-01T00:10:00Z',
                            'isDraft': False,
                            'additions': 10,
                            'deletions': 2,
                            'changedFiles': 1,
                            'files': {'nodes': [{'path': 'src/x.py', 'additions': 10, 'deletions': 2}]},
                            'reviews': {'nodes': []},
                            'timelineItems': {'nodes': []},
                        }],
                    },
                },
            },
        })

    try:
        # 1. Jobs arrive first before PR metadata exists -> cached with NULL work_item_id.
        res1 = sync_github_jobs(
            db, 'acme/demo', lookback_days=30, overlap_days=7, now_ms=now_ms, runner=run_jobs_runner,
        )
        assert res1['runs_fetched'] == 1
        assert db.one("SELECT work_item_id FROM wait_interval WHERE external_id LIKE 'gh-job:9100:%:exec'") is None

        # 2. PRs arrive later, then jobs re-sync hits cache -> must backfill work_item_id without re-fetching jobs.
        sync_github_prs(db, 'acme/demo', lookback_days=30, now_ms=now_ms, runner=pr_runner)
        res2 = sync_github_jobs(
            db, 'acme/demo', lookback_days=30, overlap_days=7, now_ms=now_ms, runner=run_jobs_runner,
        )
        assert res2['runs_fetched'] == 0
        assert res2['runs_skipped_cached'] == 1
        assert res2['backfilled_links'] == 2
        linked_pr = db.one(
            '''SELECT w.pr_number FROM wait_interval wi
               JOIN work_item w ON w.id = wi.work_item_id
               WHERE wi.external_id LIKE 'gh-job:9100:%:exec' ''',
        )
        assert linked_pr == 205
    finally:
        db.c.close()


def test_boundary_events_ingest_populates_boundary_event_and_lock_wait_idempotently(cli, tmp_path):
    """Catches duplicate lock waits on re-ingest or positive wait_ms not linking into wait_interval(bucket='lock')."""
    build_corpus(cli.home)
    cli.ok('ingest')
    db_file = Path(cli.ok('path').json['sessions'])

    session_workdir = query(
        db_file,
        'SELECT w.path FROM session s JOIN workdir w ON w.id = s.workdir_id WHERE s.id = 1',
    )[0][0]

    events_path = tmp_path / 'boundary.jsonl'
    events_path.write_text('\n'.join([
        json.dumps({
            'ts_ms': T0 + 5_000,
            'controller': 'local-slot',
            'event': 'acquire',
            'resource_kind': 'db_slot',
            'resource_id': 'slot:44',
            'workdir': session_workdir,
            'repo': 'acme/demo',
            'pr_number': 77,
            'wait_ms': 4200,
            'outcome': 'ok',
            'reason': 'warm_hit',
        }),
        json.dumps({
            'ts_ms': T0 + 8_000,
            'controller': 'worktree-gc',
            'event': 'remove',
            'resource_kind': 'worktree',
            'resource_id': session_workdir,
            'workdir': session_workdir,
            'repo': 'acme/demo',
            'pr_number': 77,
            'wait_ms': 0,
            'outcome': 'error',
            'reason': 'pr_merged_no_active_pid',
        }),
    ]) + '\n')

    res = cli.ok('ingest', '--boundary-events', events_path).json
    summary = res['enrichment']['boundary_events'][0]
    assert summary['events_ingested'] == 2
    assert summary['lock_waits'] == 1
    assert summary['linked_sessions'] == 2
    assert summary['linked_work_items'] == 2

    # Idempotent re-ingest must not duplicate rows.
    cli.ok('ingest', '--boundary-events', events_path)
    assert query(db_file, 'SELECT count(*) FROM boundary_event') == [(2,)]
    lock_rows = query(
        db_file,
        '''SELECT wi.bucket, wd.path, w.pr_number, wi.end_ms - wi.start_ms
           FROM wait_interval wi
           JOIN session s ON s.id = wi.session_id
           JOIN workdir wd ON wd.id = s.workdir_id
           JOIN work_item w ON w.id = wi.work_item_id
           WHERE wi.bucket = 'lock' ''',
    )
    assert lock_rows == [('lock', session_workdir, 77, 4200)]

    # Fail-closed on negative wait_ms.
    bad_path = tmp_path / 'bad.jsonl'
    bad_path.write_text(json.dumps({
        'ts_ms': T0 + 1000,
        'controller': 'local-slot',
        'event': 'acquire',
        'resource_kind': 'db_slot',
        'resource_id': 'slot:44',
        'wait_ms': -5,
    }) + '\n')
    assert cli.run('ingest', '--boundary-events', bad_path).code == 2
