import json
import re
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime

from jidoka.errors import UsageError
from jidoka.telemetry.base import canonical_repo_key, ms
from jidoka.telemetry.db import DB
from jidoka.telemetry.github_enrich import (
    backfill_ci_wait_links,
    ingest_github_jobs_data,
    ingest_github_prs_data,
)

REPO_SLUG_RE = re.compile(r'^[^/\s]+/[^/\s]+$')
DAY_MS = 86_400_000

PR_GRAPHQL_QUERY = '''
query($owner: String!, $name: String!, $first: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: $first, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        headRefName
        headRefOid
        createdAt
        updatedAt
        mergedAt
        isDraft
        additions
        deletions
        changedFiles
        files(first: 100) {
          nodes { path additions deletions }
        }
        reviews(first: 100) {
          nodes {
            author { login }
            state
            submittedAt
          }
        }
        timelineItems(itemTypes: [READY_FOR_REVIEW_EVENT], last: 1) {
          nodes {
            ... on ReadyForReviewEvent { createdAt }
          }
        }
      }
    }
  }
}
'''.strip()


class GitHubSyncError(RuntimeError):
    """Recoverable error raised when `gh` is unavailable, unauthenticated, or rate-limited."""


GhRunner = Callable[[list[str]], str]


def run_gh(args: list[str], *, timeout: int = 60) -> str:
    try:
        proc = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as e:
        raise GitHubSyncError('gh CLI not found on PATH') from e
    except subprocess.TimeoutExpired as e:
        raise GitHubSyncError(f'gh {" ".join(args[:3])} timed out after {timeout}s') from e
    except OSError as e:
        raise GitHubSyncError(f'gh invocation failed: {e}') from e
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or '').strip().splitlines()
        detail = msg[-1] if msg else f'exit {proc.returncode}'
        raise GitHubSyncError(f'gh {" ".join(args[:3])} failed: {detail}')
    return proc.stdout


def _split_repo(repo: str) -> tuple[str, str, str]:
    cleaned = repo.strip().strip('/')
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    if not REPO_SLUG_RE.match(cleaned):
        raise UsageError(f'invalid GitHub repository {repo!r}: expected "owner/repo"')
    owner, name = cleaned.split('/', 1)
    return cleaned, owner, name


def _parse_json(raw: str, label: str) -> object:
    try:
        return json.loads(raw)
    except ValueError as e:
        raise GitHubSyncError(f'{label}: invalid JSON from gh: {e}') from e


def _normalize_graphql_pr(repo: str, node: dict) -> dict:
    files_conn = node.get('files') if isinstance(node.get('files'), dict) else {}
    raw_files = files_conn.get('nodes') if isinstance(files_conn.get('nodes'), list) else []
    files = [
        {
            'path': f.get('path'),
            'additions': f.get('additions'),
            'deletions': f.get('deletions'),
        }
        for f in raw_files
        if isinstance(f, dict) and f.get('path')
    ]
    reviews_conn = node.get('reviews') if isinstance(node.get('reviews'), dict) else {}
    raw_reviews = reviews_conn.get('nodes') if isinstance(reviews_conn.get('nodes'), list) else []
    reviews = [r for r in raw_reviews if isinstance(r, dict)]

    ready_at = None
    tl_conn = node.get('timelineItems') if isinstance(node.get('timelineItems'), dict) else {}
    tl_nodes = tl_conn.get('nodes') if isinstance(tl_conn.get('nodes'), list) else []
    for item in reversed(tl_nodes):
        if isinstance(item, dict) and item.get('createdAt'):
            ready_at = item['createdAt']
            break

    return {
        'number': node.get('number'),
        'repo': repo,
        'headRefName': node.get('headRefName'),
        'headRefOid': node.get('headRefOid'),
        'createdAt': node.get('createdAt'),
        'mergedAt': node.get('mergedAt'),
        'readyForReviewAt': ready_at,
        'isDraft': node.get('isDraft'),
        'additions': node.get('additions'),
        'deletions': node.get('deletions'),
        'changedFiles': node.get('changedFiles'),
        'files': files,
        'reviews': reviews,
    }


def sync_github_prs(
    db: DB,
    repo: str,
    *,
    lookback_days: int = 30,
    now_ms: int | None = None,
    max_pages: int = 20,
    runner: GhRunner = run_gh,
) -> dict:
    """Incrementally fetch PRs, files, and reviews via batched `gh api graphql`."""
    slug, owner, name = _split_repo(repo)
    repo_key = canonical_repo_key(slug)
    now = int(time.time() * 1000) if now_ms is None else now_ms

    wm_key = f'github_prs_watermark:{repo_key}'
    ref_backfill_key = f'github_prs_ref_backfill:{repo_key}'
    raw_wm = db.get_meta(wm_key)
    prev_wm = int(raw_wm) if raw_wm and raw_wm.isdigit() else None
    needs_ref_backfill = prev_wm is not None and db.get_meta(ref_backfill_key) != '1'
    if prev_wm is not None and not needs_ref_backfill:
        cutoff_ms: int | None = max(0, prev_wm - 60_000)
    elif lookback_days > 0:
        cutoff_ms = max(0, now - lookback_days * DAY_MS)
    else:
        cutoff_ms = None

    records: list[dict] = []
    max_updated_ms = prev_wm or 0
    cursor: str | None = None
    pages = 0

    while pages < max_pages:
        args = [
            'api', 'graphql',
            '-f', f'query={PR_GRAPHQL_QUERY}',
            '-f', f'owner={owner}',
            '-f', f'name={name}',
            '-F', 'first=50',
        ]
        if cursor:
            args += ['-f', f'after={cursor}']
        payload = _parse_json(runner(args), f'graphql PRs {slug}')
        pages += 1
        if not isinstance(payload, dict):
            raise GitHubSyncError(f'graphql PRs {slug}: unexpected response type')
        if payload.get('errors'):
            first = payload['errors'][0]
            msg = first.get('message') if isinstance(first, dict) else str(first)
            raise GitHubSyncError(f'graphql PRs {slug}: {msg}')
        repo_obj = (payload.get('data') or {}).get('repository')
        if not isinstance(repo_obj, dict):
            raise GitHubSyncError(f'graphql PRs {slug}: repository not found or inaccessible')
        pr_conn = repo_obj.get('pullRequests') or {}
        nodes = pr_conn.get('nodes') or []
        reached_cutoff = False
        for node in nodes:
            if not isinstance(node, dict) or node.get('number') is None:
                continue
            updated_ms = ms(node.get('updatedAt'))
            if updated_ms is not None and updated_ms > max_updated_ms:
                max_updated_ms = updated_ms
            if cutoff_ms is not None and updated_ms is not None and updated_ms < cutoff_ms:
                reached_cutoff = True
                break
            records.append(_normalize_graphql_pr(slug, node))
        page_info = pr_conn.get('pageInfo') or {}
        if reached_cutoff or not page_info.get('hasNextPage') or not page_info.get('endCursor'):
            break
        cursor = str(page_info['endCursor'])

    summary = (
        ingest_github_prs_data(db, records, default_repo=slug, source=f'github:{slug}:prs')
        if records
        else {
            'source': f'github:{slug}:prs',
            'work_items': 0,
            'verdicts': 0,
            'review_waits': 0,
            'merged_duplicates': 0,
            'upgraded_bare_repos': 0,
        }
    )

    db.begin()
    try:
        if max_updated_ms > 0:
            db.set_meta(wm_key, str(max_updated_ms))
        db.set_meta(ref_backfill_key, '1')
        db.set_meta(f'last_sync:github_prs:{repo_key}', str(now))
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {**summary, 'repo': slug, 'pages': pages, 'fetched_prs': len(records)}


def sync_github_jobs(
    db: DB,
    repo: str,
    *,
    lookback_days: int = 30,
    overlap_days: int = 7,
    now_ms: int | None = None,
    max_runs: int = 200,
    runner: GhRunner = run_gh,
) -> dict:
    """Incrementally fetch completed GitHub Actions jobs (`?filter=all`) with a rerun overlap window."""
    slug, owner, name = _split_repo(repo)
    repo_key = canonical_repo_key(slug)
    now = int(time.time() * 1000) if now_ms is None else now_ms

    wm_key = f'github_jobs_watermark:{repo_key}'
    raw_wm = db.get_meta(wm_key)
    prev_wm = int(raw_wm) if raw_wm and raw_wm.isdigit() else None
    if prev_wm is not None:
        since_ms: int | None = max(0, prev_wm - overlap_days * DAY_MS)
    elif lookback_days > 0:
        since_ms = max(0, now - lookback_days * DAY_MS)
    else:
        since_ms = None

    since_filter = ''
    if since_ms is not None:
        since_date = datetime.fromtimestamp(since_ms / 1000, UTC).strftime('%Y-%m-%d')
        since_filter = f'&created=%3E%3D{since_date}'

    runs: list[dict] = []
    page = 1
    while len(runs) < max_runs:
        endpoint = f'repos/{owner}/{name}/actions/runs?status=completed&per_page=100&page={page}{since_filter}'
        payload = _parse_json(runner(['api', endpoint]), f'actions runs {slug}')
        if not isinstance(payload, dict):
            raise GitHubSyncError(f'actions runs {slug}: unexpected response type')
        batch = payload.get('workflow_runs')
        if not isinstance(batch, list) or not batch:
            break
        runs.extend(r for r in batch if isinstance(r, dict))
        if len(batch) < 100:
            break
        page += 1
    runs = runs[:max_runs]

    envelopes: list[dict] = []
    fetched_attempts: list[tuple[str, int]] = []
    cached_run_refs: list[tuple[str, int | None, str | None, str | None, int | None]] = []
    max_created_ms = prev_wm or 0
    runs_skipped_cached = 0

    for run in runs:
        run_id_raw = run.get('id')
        if run_id_raw is None:
            continue
        run_id = str(run_id_raw)
        created_ms = ms(run.get('created_at'))
        if created_ms is not None and created_ms > max_created_ms:
            max_created_ms = created_ms
        attempt = int(run.get('run_attempt') or 1)
        pr_num = None
        prs_field = run.get('pull_requests')
        if isinstance(prs_field, list) and prs_field and isinstance(prs_field[0], dict):
            pr_num = prs_field[0].get('number')
        head_branch = run.get('head_branch')
        head_sha = run.get('head_sha')

        attempt_key = f'gh_run_attempt:{repo_key}:{run_id}'
        cached = db.get_meta(attempt_key)
        if cached and cached.isdigit() and int(cached) >= attempt:
            runs_skipped_cached += 1
            cached_run_refs.append((run_id, pr_num, head_sha, head_branch, created_ms))
            continue

        all_jobs: list[dict] = []
        jpage = 1
        while True:
            jendpoint = f'repos/{owner}/{name}/actions/runs/{run_id}/jobs?filter=all&per_page=100&page={jpage}'
            jpayload = _parse_json(runner(['api', jendpoint]), f'actions jobs {slug}#{run_id}')
            if not isinstance(jpayload, dict):
                raise GitHubSyncError(f'actions jobs {slug}#{run_id}: unexpected response type')
            jbatch = jpayload.get('jobs')
            if not isinstance(jbatch, list) or not jbatch:
                break
            all_jobs.extend(j for j in jbatch if isinstance(j, dict))
            if len(jbatch) < 100:
                break
            jpage += 1

        envelopes.append({
            'repo': slug,
            'pr_number': pr_num,
            'head_branch': head_branch,
            'head_sha': head_sha,
            'workflow_run': {
                'id': run_id_raw,
                'created_at': run.get('created_at'),
                'run_attempt': attempt,
                'head_branch': head_branch,
                'head_sha': head_sha,
            },
            'jobs': all_jobs,
        })
        fetched_attempts.append((attempt_key, attempt))

    summary = (
        ingest_github_jobs_data(db, envelopes, default_repo=slug, source=f'github:{slug}:jobs')
        if envelopes
        else {
            'source': f'github:{slug}:jobs',
            'jobs_processed': 0,
            'rerun_count': 0,
            'dispatch_wait_ms': 0,
            'execution_ms': 0,
            'rerun_delay_ms': 0,
            'flake_wasted_ms': 0,
            'wait_intervals': 0,
            'ignored_workflow_run_created_at': 0,
            'attempts': [],
        }
    )

    backfilled_links = 0
    db.begin()
    try:
        for run_id, pr_num, head_sha, head_branch, created_ms in cached_run_refs:
            backfilled_links += backfill_ci_wait_links(
                db,
                slug,
                run_id,
                pr_num=pr_num,
                head_sha=head_sha,
                head_branch=head_branch,
                ts_ms=created_ms,
            )
        for attempt_key, attempt in fetched_attempts:
            db.set_meta(attempt_key, str(attempt))
        if max_created_ms > 0:
            db.set_meta(wm_key, str(max_created_ms))
        db.set_meta(f'last_sync:github_jobs:{repo_key}', str(now))
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        **summary,
        'repo': slug,
        'runs_checked': len(runs),
        'runs_fetched': len(envelopes),
        'runs_skipped_cached': runs_skipped_cached,
        'backfilled_links': backfilled_links,
    }


def sync_github_repo(
    db: DB,
    repo: str,
    *,
    lookback_days: int = 30,
    overlap_days: int = 7,
    max_runs: int = 200,
    now_ms: int | None = None,
    runner: GhRunner = run_gh,
) -> dict:
    prs = sync_github_prs(db, repo, lookback_days=lookback_days, now_ms=now_ms, runner=runner)
    jobs = sync_github_jobs(
        db,
        repo,
        lookback_days=lookback_days,
        overlap_days=overlap_days,
        max_runs=max_runs,
        now_ms=now_ms,
        runner=runner,
    )
    return {'repo': prs['repo'], 'prs': prs, 'jobs': jobs}
