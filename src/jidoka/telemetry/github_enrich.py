import json
import re
from pathlib import Path

from jidoka.errors import StorageError, UsageError
from jidoka.telemetry.base import canonical_repo_key, deduplicate_work_items, ms
from jidoka.telemetry.db import DB
from jidoka.telemetry.git_enrich import classify_diff
from jidoka.telemetry.verdict_enrich import parse_verdict_from_text

GITHUB_URL_REPO_RE = re.compile(r'github\.com[:/]([^/]+/[^/]+?)(?:\.git)?(?:/|$)', re.IGNORECASE)
_SHARED_BRANCHES = frozenset({'main', 'master', 'develop', 'head'})

VERDICT_MAP = {
    'APPROVED': 'PASS',
    'APPROVE': 'PASS',
    'PASS': 'PASS',
    'CHANGES_REQUESTED': 'FAIL',
    'REQUEST_CHANGES': 'FAIL',
    'FAIL': 'FAIL',
}


def _load_json(path: Path) -> object:
    if not path.is_file():
        raise UsageError(f'{path}: file not found')
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except OSError as e:
        raise StorageError(f'cannot read {path}: {e}') from e
    except ValueError as e:
        raise UsageError(f'{path}: invalid JSON: {e}') from e


def _parse_int(value: object, field: str, source: str | Path) -> int:
    if isinstance(value, bool) or value is None:
        raise UsageError(f'{source}: {field} must be an integer, got {value!r}')
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        return int(value.strip())
    raise UsageError(f'{source}: {field} must be an integer, got {value!r}')


def _parse_optional_int(value: object, field: str, source: str | Path) -> int | None:
    if value is None:
        return None
    return _parse_int(value, field, source)


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _repo_from_url(url: object) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    m = GITHUB_URL_REPO_RE.search(url)
    return m.group(1) if m else None


def _normalize_repo(value: object, fallback: str | None) -> str:
    if isinstance(value, str):
        cleaned = value.strip().strip('/')
        if cleaned.endswith('.git'):
            cleaned = cleaned[:-4]
        if cleaned:
            return cleaned
    return fallback or 'unknown'


def _ensure_work_item(db: DB, repo: str, pr_number: int) -> int:
    repo_key = canonical_repo_key(repo)
    db.x(
        '''INSERT OR IGNORE INTO work_item(repo, repo_key, pr_number, diff_class)
           VALUES (?, ?, ?, 'unknown')''',
        (repo, repo_key, pr_number),
    )
    return db.one('SELECT id FROM work_item WHERE repo = ? AND pr_number = ?', (repo, pr_number))


def _clean_opt_str(value: object) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return None


def _repo_match_keys(repo: str) -> tuple[str, str]:
    rk = canonical_repo_key(repo)
    short = rk.rsplit('/', 1)[-1] if '/' in rk else rk
    return rk, short


def _resolve_session_for_pr(db: DB, repo: str, pr_number: int) -> int | None:
    rk, short = _repo_match_keys(repo)
    if '/' in rk:
        return db.one(
            '''SELECT session_id FROM pr_link
               WHERE number = ? AND (lower(repo) = ? OR lower(repo) = ?)
               ORDER BY CASE WHEN lower(repo) = ? THEN 0 ELSE 1 END, ts DESC LIMIT 1''',
            (pr_number, rk, short, rk),
        )
    return db.one(
        '''SELECT session_id FROM pr_link
           WHERE number = ? AND (lower(repo) = ? OR lower(repo) LIKE '%/' || ?)
           ORDER BY CASE WHEN lower(repo) = ? THEN 0 ELSE 1 END, ts DESC LIMIT 1''',
        (pr_number, rk, rk, rk),
    )


def _resolve_session_for_branch(db: DB, repo: str, branch: str | None, ts_ms: int | None) -> int | None:
    """Resolve the session most likely owning a non-shared branch around ts_ms."""
    cleaned = _clean_opt_str(branch)
    if not cleaned or cleaned.lower() in _SHARED_BRANCHES:
        return None
    rk, short = _repo_match_keys(repo)
    if rk == 'unknown':
        rows = db.x(
            '''SELECT s.id, s.started_at, s.ended_at
               FROM session s
               WHERE s.git_branch = ?
               ORDER BY coalesce(s.started_at, 0) DESC, s.id DESC''',
            (cleaned,),
        ).fetchall()
    else:
        rows = db.x(
            '''SELECT s.id, s.started_at, s.ended_at
               FROM session s
               LEFT JOIN workdir w ON w.id = s.workdir_id
               LEFT JOIN repo r ON r.id = w.repo_id
               WHERE s.git_branch = ?
                 AND (
                   lower(coalesce(r.name, '')) = ?
                   OR lower(coalesce(r.key, '')) LIKE '%' || ? || '%'
                   OR lower(coalesce(r.remote_url, '')) LIKE '%' || ? || '%'
                 )
               ORDER BY coalesce(s.started_at, 0) DESC, s.id DESC''',
            (cleaned, short, rk, rk),
        ).fetchall()
    if not rows:
        return None
    if ts_ms is None:
        return int(rows[0][0])

    best_overlap: tuple[int, int] | None = None
    best_near: tuple[int, int] | None = None
    for sid, started, ended in rows:
        if started is None:
            continue
        end_bound = (ended if ended is not None else started) + 3_600_000
        if started - 300_000 <= ts_ms <= end_bound:
            dist = abs(ts_ms - started)
            if best_overlap is None or dist < best_overlap[0]:
                best_overlap = (dist, int(sid))
        elif started <= ts_ms + 300_000 and ts_ms - started <= 86_400_000:
            dist = abs(ts_ms - started)
            if best_near is None or dist < best_near[0]:
                best_near = (dist, int(sid))
    if best_overlap is not None:
        return best_overlap[1]
    if best_near is not None:
        return best_near[1]
    return None


def _resolve_work_item_for_run(
    db: DB,
    repo: str,
    *,
    pr_num: int | None,
    head_sha: str | None,
    head_branch: str | None,
    ts_ms: int | None,
) -> tuple[int | None, int | None]:
    """Resolve (work_item_id, pr_number) via PR number -> head_sha -> non-shared head_branch."""
    if pr_num is not None:
        return _ensure_work_item(db, repo, pr_num), pr_num

    rk, short = _repo_match_keys(repo)
    sha = _clean_opt_str(head_sha)
    if sha:
        row = db.x(
            '''SELECT id, pr_number FROM work_item
               WHERE head_sha = ?
                 AND (lower(coalesce(repo_key, repo)) = ? OR lower(coalesce(repo_key, repo)) = ?)
               ORDER BY CASE WHEN pr_number > 0 THEN 0 ELSE 1 END, id DESC LIMIT 1''',
            (sha, rk, short),
        ).fetchone()
        if row is None:
            row = db.x(
                '''SELECT w.id, w.pr_number
                   FROM work_item_commit wic
                   JOIN work_item w ON w.id = wic.work_item_id
                   WHERE wic.sha = ?
                     AND (lower(wic.repo_key) = ? OR lower(wic.repo_key) = ?)
                   ORDER BY CASE WHEN w.pr_number > 0 THEN 0 ELSE 1 END, w.id DESC LIMIT 1''',
                (sha, rk, short),
            ).fetchone()
        if row is not None:
            wid, resolved_pr = int(row[0]), int(row[1])
            return wid, (resolved_pr if resolved_pr > 0 else None)

    branch = _clean_opt_str(head_branch)
    if branch and branch.lower() not in _SHARED_BRANCHES:
        candidates = db.x(
            '''SELECT id, pr_number, merged_at FROM work_item
               WHERE pr_number > 0
                 AND head_branch = ?
                 AND (lower(coalesce(repo_key, repo)) = ? OR lower(coalesce(repo_key, repo)) = ?)
               ORDER BY id DESC''',
            (branch, rk, short),
        ).fetchall()
        if candidates:
            if ts_ms is None or len(candidates) == 1:
                return int(candidates[0][0]), int(candidates[0][1])

            def _branch_rank(row: tuple) -> tuple[int, int, int]:
                wid, _, merged_at = row
                if merged_at is None:
                    return (0, 0, -int(wid))
                # Prefer PRs merged at or after the CI run (allowing 5m clock/hook grace)
                after = 0 if merged_at >= ts_ms - 300_000 else 1
                return (after, abs(int(merged_at) - ts_ms), -int(wid))

            best = min(candidates, key=_branch_rank)
            return int(best[0]), int(best[1])

    return None, None


def backfill_ci_wait_links(
    db: DB,
    repo: str,
    run_id: str,
    *,
    pr_num: int | None = None,
    head_sha: str | None = None,
    head_branch: str | None = None,
    ts_ms: int | None = None,
) -> int:
    """Backfill missing work_item_id/session_id on existing gh-job wait intervals for a cached run."""
    work_item_id, resolved_pr = _resolve_work_item_for_run(
        db, repo, pr_num=pr_num, head_sha=head_sha, head_branch=head_branch, ts_ms=ts_ms,
    )
    session_id = _resolve_session_for_pr(db, repo, resolved_pr) if resolved_pr is not None else None
    if session_id is None:
        session_id = _resolve_session_for_branch(db, repo, head_branch, ts_ms)
    if work_item_id is None and session_id is None:
        return 0
    cur = db.x(
        '''UPDATE wait_interval
           SET work_item_id = coalesce(work_item_id, ?),
               session_id   = coalesce(session_id, ?)
           WHERE external_id LIKE ?
             AND bucket = 'ci'
             AND (
               (work_item_id IS NULL AND ? IS NOT NULL)
               OR (session_id IS NULL AND ? IS NOT NULL)
             )''',
        (work_item_id, session_id, f'gh-job:{run_id}:%', work_item_id, session_id),
    )
    return int(cur.rowcount or 0)


def _upsert_wait_interval(
    db: DB,
    external_id: str,
    session_id: int | None,
    work_item_id: int | None,
    start_ms: int,
    end_ms: int,
    bucket: str,
) -> None:
    db.x(
        '''INSERT INTO wait_interval(external_id, session_id, work_item_id, start_ms, end_ms, bucket)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(external_id) DO UPDATE SET
             session_id   = coalesce(excluded.session_id, wait_interval.session_id),
             work_item_id = coalesce(excluded.work_item_id, wait_interval.work_item_id),
             start_ms     = excluded.start_ms,
             end_ms       = excluded.end_ms,
             bucket       = excluded.bucket''',
        (external_id, session_id, work_item_id, start_ms, end_ms, bucket),
    )


def _extract_job_envelopes(data: object, source: str | Path) -> list[dict]:
    if isinstance(data, dict):
        if 'jobs' in data and isinstance(data['jobs'], list):
            return [data]
        raise UsageError(f'{source}: GitHub jobs JSON object must contain a "jobs" list')
    if isinstance(data, list):
        if not data:
            return [{'jobs': []}]
        if all(isinstance(x, dict) and 'jobs' in x for x in data):
            for idx, env in enumerate(data):
                if not isinstance(env['jobs'], list):
                    raise UsageError(f'{source}: envelope[{idx}].jobs must be a list')
            return data
        if all(isinstance(x, dict) for x in data):
            return [{'jobs': data}]
    raise UsageError(
        f'{source}: GitHub jobs JSON must be a jobs envelope, a list of envelopes, or a list of job objects'
    )


def _job_slug(name: str) -> str:
    return re.sub(r'[^a-zA-Z0-9._-]+', '_', name).strip('_') or 'job'


def _lookup_prior_attempt_in_db(
    db: DB,
    run_id: str,
    job_name: str,
    prev_attempt: int,
    work_item_id: int | None,
) -> tuple[int | None, int | None]:
    if prev_attempt < 1:
        return None, None
    slug = _job_slug(job_name)
    exec_pattern = f'gh-job:{run_id}:{slug}:%:attempt:{prev_attempt}:exec'
    if work_item_id is not None:
        rows = db.x(
            '''SELECT external_id, start_ms, end_ms FROM wait_interval
               WHERE external_id LIKE ? AND work_item_id = ?''',
            (exec_pattern, work_item_id),
        ).fetchall()
    else:
        rows = db.x(
            'SELECT external_id, start_ms, end_ms FROM wait_interval WHERE external_id LIKE ?',
            (exec_pattern,),
        ).fetchall()
    if len(rows) != 1:
        return None, None
    ext_id, exec_start, exec_end = rows[0]
    disp_id = ext_id[:-len(':exec')] + ':dispatch'
    disp_start = db.one('SELECT start_ms FROM wait_interval WHERE external_id = ?', (disp_id,))
    return (disp_start if disp_start is not None else exec_start), exec_end


def ingest_github_jobs_data(
    db: DB,
    data: object,
    *,
    default_repo: str | None = None,
    source: str = '<memory>',
) -> dict:
    """Ingest GitHub Actions `?filter=all` Jobs JSON using strictly job-level timestamps.

    Flattens all paginated envelopes before grouping by (repo, run_id, job_name), and ignores
    stale `workflow_run.created_at` so reruns never fabricate fake queue waits.
    """
    envelopes = _extract_job_envelopes(data, source)

    jobs_processed = 0
    wait_intervals = 0
    dispatch_wait_total = 0
    execution_total = 0
    rerun_delay_total = 0
    flake_wasted_total = 0
    rerun_count = 0
    ignored_workflow_run_ts = 0
    per_attempt: list[dict] = []

    grouped: dict[
        tuple[str, str, str],
        list[tuple[dict, str, int | None, int | None, str, str | None, str | None]],
    ] = {}

    for env in envelopes:
        wf_run = _as_dict(env.get('workflow_run'))
        if wf_run.get('created_at') is not None:
            ignored_workflow_run_ts += 1

        wf_repo = _as_dict(wf_run.get('repository'))
        env_repo = (
            env.get('repo')
            or wf_repo.get('full_name')
            or wf_repo.get('nameWithOwner')
            or wf_repo.get('name')
            or _repo_from_url(wf_run.get('html_url'))
        )
        env_pr = _parse_optional_int(env.get('pr_number'), 'pr_number', source)
        if env_pr is None and isinstance(wf_run.get('pull_requests'), list) and wf_run['pull_requests']:
            first_pr = _as_dict(wf_run['pull_requests'][0])
            if first_pr.get('number') is not None:
                env_pr = _parse_int(first_pr['number'], 'workflow_run.pull_requests[0].number', source)
        env_session_id = _parse_optional_int(env.get('session_id'), 'session_id', source)
        env_head_branch = _clean_opt_str(env.get('head_branch') or wf_run.get('head_branch'))
        env_head_sha = _clean_opt_str(env.get('head_sha') or wf_run.get('head_sha'))

        for idx, job in enumerate(env.get('jobs', [])):
            if not isinstance(job, dict):
                raise UsageError(f'{source}: jobs[{idx}] must be a JSON object')
            run_id_raw = job.get('run_id') if job.get('run_id') is not None else wf_run.get('id')
            run_id = str(run_id_raw if run_id_raw is not None else '0')
            name = str(job.get('name') or job.get('id') or 'job')
            repo = _normalize_repo(
                job.get('repo') or env_repo or _repo_from_url(job.get('html_url')),
                default_repo,
            )
            pr_num = (
                _parse_int(job['pr_number'], f'jobs[{idx}].pr_number', source)
                if job.get('pr_number') is not None
                else env_pr
            )
            session_id = (
                _parse_int(job['session_id'], f'jobs[{idx}].session_id', source)
                if job.get('session_id') is not None
                else env_session_id
            )
            head_branch = _clean_opt_str(job.get('head_branch')) or env_head_branch
            head_sha = _clean_opt_str(job.get('head_sha')) or env_head_sha
            grouped.setdefault((repo, run_id, name), []).append(
                (job, repo, pr_num, session_id, run_id, head_branch, head_sha)
            )

    db.begin()
    try:
        for (_, _, job_name), items in grouped.items():
            parsed_items = []
            for seq, (job, repo, pr_num, session_id, rid, head_branch, head_sha) in enumerate(items):
                attempt = (
                    _parse_int(job['run_attempt'], f'job({job_name}).run_attempt', source)
                    if job.get('run_attempt') is not None
                    else (seq + 1)
                )
                raw_jid = job.get('id')
                sort_jid = _parse_int(raw_jid, f'job({job_name}).id', source) if raw_jid is not None else 0
                parsed_items.append((
                    attempt, ms(job.get('created_at')) or 0, sort_jid,
                    job, repo, pr_num, session_id, rid, head_branch, head_sha,
                ))

            parsed_items.sort(key=lambda x: (x[0], x[1], x[2]))
            prev_completed: int | None = None
            prev_created: int | None = None
            prev_attempt: int | None = None

            for idx, (
                attempt, _, _, job, repo, pr_num, session_id, rid, head_branch, head_sha
            ) in enumerate(parsed_items):
                job_id = str(job.get('id') if job.get('id') is not None else f'{job_name}-{idx + 1}')
                created_ms = ms(job.get('created_at'))
                started_ms = ms(job.get('started_at'))
                completed_ms = ms(job.get('completed_at'))
                ref_ts = created_ms or started_ms or completed_ms

                work_item_id, resolved_pr = _resolve_work_item_for_run(
                    db,
                    repo,
                    pr_num=pr_num,
                    head_sha=head_sha,
                    head_branch=head_branch,
                    ts_ms=ref_ts,
                )
                if session_id is None and resolved_pr is not None:
                    session_id = _resolve_session_for_pr(db, repo, resolved_pr)
                if session_id is None:
                    session_id = _resolve_session_for_branch(db, repo, head_branch, ref_ts)

                slug = _job_slug(job_name)
                if idx == 0 and attempt > 1:
                    prev_created, prev_completed = _lookup_prior_attempt_in_db(
                        db, rid, job_name, attempt - 1, work_item_id
                    )
                    if prev_completed is not None:
                        prev_attempt = attempt - 1

                dispatch_ms: int | None = None
                if created_ms is not None and started_ms is not None and started_ms >= created_ms:
                    dispatch_ms = started_ms - created_ms
                    dispatch_wait_total += dispatch_ms
                    _upsert_wait_interval(
                        db,
                        f'gh-job:{rid}:{slug}:{job_id}:attempt:{attempt}:dispatch',
                        session_id,
                        work_item_id,
                        created_ms,
                        started_ms,
                        'ci',
                    )
                    wait_intervals += 1

                exec_ms: int | None = None
                if started_ms is not None and completed_ms is not None and completed_ms >= started_ms:
                    exec_ms = completed_ms - started_ms
                    execution_total += exec_ms
                    _upsert_wait_interval(
                        db,
                        f'gh-job:{rid}:{slug}:{job_id}:attempt:{attempt}:exec',
                        session_id,
                        work_item_id,
                        started_ms,
                        completed_ms,
                        'ci',
                    )
                    wait_intervals += 1

                rerun_gap_ms: int | None = None
                is_rerun = (idx > 0 and (prev_attempt is None or attempt >= prev_attempt)) or (
                    idx == 0 and attempt > 1 and prev_completed is not None
                )
                if is_rerun:
                    rerun_count += 1
                    if prev_completed is not None and created_ms is not None and created_ms >= prev_completed:
                        rerun_gap_ms = created_ms - prev_completed
                        rerun_delay_total += rerun_gap_ms
                        _upsert_wait_interval(
                            db,
                            f'gh-job:{rid}:{slug}:{job_id}:attempt:{attempt}:rerun_delay',
                            session_id,
                            work_item_id,
                            prev_completed,
                            created_ms,
                            'ci',
                        )
                        wait_intervals += 1
                    if prev_created is not None and prev_completed is not None and prev_completed >= prev_created:
                        flake_wasted_total += prev_completed - prev_created

                per_attempt.append({
                    'repo': repo,
                    'run_id': rid,
                    'job_id': job_id,
                    'name': job_name,
                    'attempt': attempt,
                    'conclusion': job.get('conclusion'),
                    'dispatch_wait_ms': dispatch_ms,
                    'execution_ms': exec_ms,
                    'rerun_delay_ms': rerun_gap_ms,
                })
                jobs_processed += 1
                prev_completed = completed_ms
                prev_created = created_ms
                prev_attempt = attempt
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        'source': str(source),
        'jobs_processed': jobs_processed,
        'rerun_count': rerun_count,
        'dispatch_wait_ms': dispatch_wait_total,
        'execution_ms': execution_total,
        'rerun_delay_ms': rerun_delay_total,
        'flake_wasted_ms': flake_wasted_total,
        'wait_intervals': wait_intervals,
        'ignored_workflow_run_created_at': ignored_workflow_run_ts,
        'attempts': per_attempt,
    }


def ingest_github_jobs(db: DB, path: Path, *, default_repo: str | None = None) -> dict:
    return ingest_github_jobs_data(db, _load_json(path), default_repo=default_repo, source=str(path))


def _extract_pr_records(data: object, source: str | Path) -> list[dict]:
    if isinstance(data, dict):
        for key in ('pull_requests', 'prs'):
            if key in data:
                if not isinstance(data[key], list) or not all(isinstance(x, dict) for x in data[key]):
                    raise UsageError(f'{source}: "{key}" must be a list of PR objects')
                return data[key]
        if 'number' in data or 'pr_number' in data:
            return [data]
        raise UsageError(f'{source}: GitHub PR JSON object must have "number" or a "pull_requests"/"prs" list')
    if isinstance(data, list) and all(isinstance(x, dict) for x in data):
        return data
    raise UsageError(f'{source}: GitHub PR JSON must be a PR object or list of PR objects')


def _classify_pr_files(raw_files: object) -> tuple[str, int | None, int | None, int | None]:
    if not isinstance(raw_files, list):
        return 'unknown', None, None, None
    paths: list[str] = []
    removed: list[str] = []
    added: list[str] = []
    add_sum = 0
    del_sum = 0
    has_counts = False
    has_rename = False
    for entry in raw_files:
        if isinstance(entry, str):
            paths.append(entry)
            continue
        if not isinstance(entry, dict):
            continue
        p = entry.get('path') or entry.get('filename')
        if p:
            paths.append(str(p))
        if entry.get('status') == 'renamed' or entry.get('previous_filename'):
            has_rename = True
        if isinstance(entry.get('additions'), int) and not isinstance(entry.get('additions'), bool):
            add_sum += entry['additions']
            has_counts = True
        if isinstance(entry.get('deletions'), int) and not isinstance(entry.get('deletions'), bool):
            del_sum += entry['deletions']
            has_counts = True
        patch = entry.get('patch')
        if isinstance(patch, str):
            for ln in patch.splitlines():
                if ln.startswith('+++') or ln.startswith('---') or ln.startswith('@@'):
                    continue
                if ln.startswith('+'):
                    added.append(ln[1:])
                elif ln.startswith('-'):
                    removed.append(ln[1:])
    diff_class = classify_diff(paths, removed, added, has_rename=has_rename) if paths else 'unknown'
    return diff_class, len(paths), (add_sum if has_counts else None), (del_sum if has_counts else None)


def ingest_github_prs_data(
    db: DB,
    data: object,
    *,
    default_repo: str | None = None,
    source: str = '<memory>',
) -> dict:
    """Ingest GitHub PR JSON (`gh pr list/view --json ...` or GraphQL) into work_item, verdict, and review waits."""
    prs = _extract_pr_records(data, source)

    work_items = 0
    verdicts = 0
    review_waits = 0

    db.begin()
    try:
        for pr_idx, pr in enumerate(prs):
            raw_num = pr.get('number') if pr.get('number') is not None else pr.get('pr_number')
            if raw_num is None:
                raise UsageError(f'{source}: prs[{pr_idx}] is missing "number"')
            pr_number = _parse_int(raw_num, f'prs[{pr_idx}].number', source)
            base_repo = _as_dict(pr.get('baseRepository'))
            repo = _normalize_repo(
                pr.get('repo') or pr.get('repository') or base_repo.get('nameWithOwner') or base_repo.get('name')
                or _repo_from_url(pr.get('url') or pr.get('html_url')),
                default_repo,
            )

            diff_class, file_count, f_adds, f_dels = _classify_pr_files(pr.get('files'))
            raw_changed = pr.get('changedFiles') if pr.get('changedFiles') is not None else pr.get('changed_files')
            files = file_count if file_count is not None else _parse_optional_int(raw_changed, 'changedFiles', source)
            additions = (
                _parse_int(pr['additions'], 'additions', source) if pr.get('additions') is not None else f_adds
            )
            deletions = (
                _parse_int(pr['deletions'], 'deletions', source) if pr.get('deletions') is not None else f_dels
            )
            merged_at = ms(pr.get('mergedAt') or pr.get('merged_at'))
            created_at = ms(pr.get('createdAt') or pr.get('created_at'))
            ready_at = ms(pr.get('readyForReviewAt') or pr.get('ready_for_review_at'))
            review_start_ts = (
                ready_at
                if (ready_at is not None and (created_at is None or ready_at >= created_at))
                else created_at
            )

            head_branch = _clean_opt_str(pr.get('headRefName') or pr.get('head_branch'))
            head_sha = _clean_opt_str(pr.get('headRefOid') or pr.get('head_sha'))

            repo_key = canonical_repo_key(repo)
            db.x(
                '''INSERT INTO work_item(
                     repo, repo_key, pr_number, diff_class, files, additions, deletions, merged_at,
                     head_branch, head_sha
                   )
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(repo, pr_number) DO UPDATE SET
                     repo_key    = excluded.repo_key,
                     diff_class  = CASE WHEN excluded.diff_class <> 'unknown' THEN excluded.diff_class
                                        ELSE work_item.diff_class END,
                     files       = coalesce(excluded.files, work_item.files),
                     additions   = coalesce(excluded.additions, work_item.additions),
                     deletions   = coalesce(excluded.deletions, work_item.deletions),
                     merged_at   = coalesce(excluded.merged_at, work_item.merged_at),
                     head_branch = coalesce(excluded.head_branch, work_item.head_branch),
                     head_sha    = coalesce(excluded.head_sha, work_item.head_sha)''',
                (repo, repo_key, pr_number, diff_class, files, additions, deletions, merged_at, head_branch, head_sha),
            )
            wid = db.one('SELECT id FROM work_item WHERE repo = ? AND pr_number = ?', (repo, pr_number))
            if isinstance(pr.get('files'), list):
                for fobj in pr['files']:
                    if isinstance(fobj, dict):
                        fpath = fobj.get('path') or fobj.get('filename')
                        if isinstance(fpath, str) and fpath:
                            db.x('INSERT OR IGNORE INTO work_item_file(work_item_id, path) VALUES (?, ?)', (wid, fpath))
            work_items += 1

            session_id = _parse_optional_int(pr.get('session_id'), f'prs[{pr_idx}].session_id', source)
            if session_id is None:
                session_id = _resolve_session_for_pr(db, repo, pr_number)
            if session_id is None:
                session_id = _resolve_session_for_branch(db, repo, head_branch, review_start_ts or merged_at)

            reviews = pr.get('reviews')
            if reviews is not None and not isinstance(reviews, list):
                raise UsageError(f'{source}: prs[{pr_idx}].reviews must be a list')
            if isinstance(reviews, list):
                reviewer_rounds: dict[str, int] = {}
                prev_ts = review_start_ts
                for idx, rev in enumerate(reviews):
                    if not isinstance(rev, dict):
                        raise UsageError(f'{source}: prs[{pr_idx}].reviews[{idx}] must be an object')
                    author = rev.get('author')
                    author_name = author.get('login') if isinstance(author, dict) else author
                    reviewer = str(
                        rev.get('reviewer_model') or rev.get('model') or author_name or f'reviewer-{idx + 1}'
                    )
                    round_num = (
                        _parse_int(rev['round'], f'prs[{pr_idx}].reviews[{idx}].round', source)
                        if rev.get('round') is not None
                        else (reviewer_rounds.get(reviewer, 0) + 1)
                    )
                    reviewer_rounds[reviewer] = round_num
                    raw_state = str(rev.get('verdict') or rev.get('state') or '').strip().upper()
                    verdict_val = VERDICT_MAP.get(raw_state, 'NO_VERDICT')
                    p_level = rev.get('p_level')
                    if verdict_val == 'NO_VERDICT':
                        body_verdict, body_p = parse_verdict_from_text(str(rev.get('body') or ''))
                        if body_verdict is not None:
                            verdict_val = body_verdict
                        if p_level is None and body_p is not None:
                            p_level = body_p
                    db.x(
                        '''INSERT INTO verdict(work_item_id, reviewer_model, round, verdict, p_level)
                           VALUES (?, ?, ?, ?, ?)
                           ON CONFLICT(work_item_id, reviewer_model, round) DO UPDATE SET
                             verdict = excluded.verdict,
                             p_level = coalesce(excluded.p_level, verdict.p_level)''',
                        (wid, reviewer, round_num, verdict_val, p_level),
                    )
                    verdicts += 1
                    submitted = ms(rev.get('submittedAt') or rev.get('submitted_at'))
                    if prev_ts is not None and submitted is not None and submitted >= prev_ts:
                        _upsert_wait_interval(
                            db,
                            f'gh-pr:{repo}:{pr_number}:review:{idx + 1}',
                            session_id,
                            wid,
                            prev_ts,
                            submitted,
                            'review',
                        )
                        review_waits += 1
                        prev_ts = submitted
        dedup = deduplicate_work_items(db.c)
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        'source': str(source),
        'work_items': work_items,
        'verdicts': verdicts,
        'review_waits': review_waits,
        **dedup,
    }


def ingest_github_prs(db: DB, path: Path, *, default_repo: str | None = None) -> dict:
    return ingest_github_prs_data(db, _load_json(path), default_repo=default_repo, source=str(path))
