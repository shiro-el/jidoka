import json
import os
import re
import sqlite3
import time

from jidoka.telemetry.base import AGY, CLAUDE, CODEX, ms

T3_PROVIDERS = {'claudeAgent': CLAUDE, 'codex': CODEX, 'antigravity': AGY}


def refresh_meta(db, t3_db):
    """Link T3 Code threads, cross-provider subagent/fork parents, titles, branches, and worktree roots."""
    if not t3_db or not os.path.exists(t3_db):
        return {}
    try:
        t3 = sqlite3.connect(f'file:{t3_db}?mode=ro', uri=True, timeout=2.0)
    except sqlite3.Error:
        return {}
    extra_roots = {}
    try:
        projects = {
            pid: root
            for pid, root in t3.execute('SELECT project_id, workspace_root FROM projection_projects')
            if pid and root
        }
        threads = {}
        for tid, pid, title, pj in t3.execute(
            'SELECT thread_id, project_id, title, payload_json FROM orchestration_v2_projection_threads'
        ):
            if not tid:
                continue
            try:
                d = json.loads(pj) if pj else {}
            except ValueError:
                d = {}
            root = projects.get(pid)
            wt = d.get('worktreePath')
            if wt and root:
                extra_roots[wt] = root
            lin = d.get('lineage') if isinstance(d.get('lineage'), dict) else {}
            rel = lin.get('relationshipToParent')
            if rel not in ('subagent', 'fork'):
                rel = None
            stripped = title.strip() if isinstance(title, str) else ''
            clean_title = stripped if stripped and stripped != 'New thread' else None
            threads[tid] = (root, clean_title, wt, d.get('branch'), lin.get('parentThreadId'), rel)
        native_to_t3 = {}
        for prov, tid, pj in t3.execute(
            'SELECT provider, thread_id, payload_json FROM orchestration_v2_projection_provider_threads '
            'ORDER BY updated_at ASC'
        ):
            src_id = T3_PROVIDERS.get(prov)
            if not src_id or not tid:
                continue
            try:
                d = json.loads(pj) if pj else {}
            except ValueError:
                continue
            ntr = d.get('nativeThreadRef')
            nid = ntr.get('nativeId') if isinstance(ntr, dict) else None
            if nid and (tid in threads or (src_id, nid) not in native_to_t3):
                native_to_t3[(src_id, nid)] = tid
    except sqlite3.Error:
        return {}
    finally:
        t3.close()

    if not native_to_t3:
        return extra_roots

    db.begin()
    rows = db.x('''SELECT id, source_id, external_id, t3_thread_id, workdir_id, ai_title, git_branch,
                          relation, parent_session_id
                     FROM session''').fetchall()
    t3_to_sid = {}
    matched = []
    for sid, src_id, ext_id, cur_t3, wd_id, title, branch, rel, parent_sid in rows:
        tid = cur_t3 or native_to_t3.get((src_id, ext_id))
        if not tid:
            continue
        t3_to_sid.setdefault(tid, sid)
        info = threads.get(tid)
        if not info:
            if cur_t3 is None:
                db.x('UPDATE session SET t3_thread_id = ? WHERE id = ?', (tid, sid))
            continue
        root, t_title, wt, t_branch, parent_tid, t_rel = info
        new_wd = wd_id
        if new_wd is None and (wt or root):
            new_wd = db.workdir(wt or root)
        new_title = title or t_title
        new_branch = branch or t_branch
        new_rel = rel or t_rel
        if (tid, new_wd, new_title, new_branch, new_rel) != (cur_t3, wd_id, title, branch, rel):
            db.x('''UPDATE session
                       SET t3_thread_id = coalesce(t3_thread_id, ?),
                           workdir_id   = coalesce(workdir_id, ?),
                           ai_title     = coalesce(ai_title, ?),
                           git_branch   = coalesce(git_branch, ?),
                           relation     = coalesce(relation, ?)
                     WHERE id = ?''',
                 (tid, new_wd, new_title, new_branch, new_rel, sid))
        matched.append((sid, parent_tid, parent_sid, t_rel))
    for sid, parent_tid, parent_sid, t_rel in matched:
        if parent_sid is None and parent_tid:
            psid = t3_to_sid.get(parent_tid)
            if psid and psid != sid:
                db.x('''UPDATE session
                           SET parent_session_id = coalesce(parent_session_id, ?),
                               relation          = coalesce(relation, ?)
                         WHERE id = ?''',
                     (psid, t_rel or 'subagent', sid))
    db.x('COMMIT')
    return extra_roots


_CHILD_THREAD_RE = re.compile(r'"childThreadId"\s*:\s*"([^"]+)"')


def link_delegations(db) -> int:
    """Point T3 delegated child sessions at the `delegate_task` call that spawned them.

    Claude's native `Agent` children are linked through `toolUseResult.agentId`; T3 children
    are only identifiable through the `childThreadId` in the delegate_task output. The call's
    input carries the delegation `role` and brief, which v_canonical_run exposes as spawn_role.
    """
    first_session = {}
    for sid, tid in db.x('''SELECT id, t3_thread_id FROM session
                             WHERE t3_thread_id IS NOT NULL AND spawned_by_tool_call_id IS NULL
                             ORDER BY coalesce(started_at, 0), id''').fetchall():
        first_session.setdefault(tid, sid)
    if not first_session:
        return 0
    linked = 0
    for cid, out in db.x('''SELECT tc.id, b.text FROM tool_call tc
                              JOIN tool t ON t.id = tc.tool_id
                              JOIN blob b ON b.id = tc.output_blob_id
                             WHERE t.name = 'delegate_task'
                               AND tc.id NOT IN (SELECT spawned_by_tool_call_id FROM session
                                                  WHERE spawned_by_tool_call_id IS NOT NULL)
                             ORDER BY tc.id''').fetchall():
        m = _CHILD_THREAD_RE.search(out or '')
        sid = first_session.pop(m.group(1), None) if m else None
        if sid is not None:
            db.x('UPDATE session SET spawned_by_tool_call_id = ? WHERE id = ?', (cid, sid))
            linked += 1
    return linked


def _pick_session_for_thread(sessions: list[tuple[int, int | None, int | None]], ts_ms: int) -> int | None:
    if not sessions:
        return None
    for sid, started, ended in sessions:
        if started is not None and started <= ts_ms and (ended is None or ts_ms <= ended + 60_000):
            return sid
    return sessions[-1][0]


def extract_waits(db, t3_db) -> dict[str, int]:
    """Extract approval gate and run dispatch wait intervals from T3 statev2.sqlite.

    Isolated from refresh_meta so missing projection tables in older T3 DBs never
    affect thread/repo linking. Skips unresolved requests and excludes human
    user_input prompts from the approval bucket.
    """
    if not t3_db or not os.path.exists(t3_db):
        return {'approval_waits': 0, 'dispatch_waits': 0}
    try:
        t3 = sqlite3.connect(f'file:{t3_db}?mode=ro', uri=True, timeout=2.0)
    except sqlite3.Error:
        return {'approval_waits': 0, 'dispatch_waits': 0}

    approvals: list[tuple[str, str, int, int]] = []
    dispatches: list[tuple[str, str, int, int]] = []
    try:
        try:
            for req_id, thread_id, kind, created_at, resolved_at in t3.execute(
                '''SELECT runtime_request_id, thread_id, kind, created_at, resolved_at
                   FROM orchestration_v2_projection_runtime_requests
                   WHERE resolved_at IS NOT NULL'''
            ):
                if not req_id or kind == 'user_input':
                    continue
                start_ms = ms(created_at)
                end_ms = ms(resolved_at)
                if start_ms is not None and end_ms is not None and end_ms >= start_ms:
                    approvals.append((str(req_id), str(thread_id or ''), start_ms, end_ms))
        except sqlite3.Error:
            pass

        try:
            for run_id, thread_id, requested_at, pj in t3.execute(
                '''SELECT run_id, thread_id, requested_at, payload_json
                   FROM orchestration_v2_projection_runs'''
            ):
                if not run_id or not pj:
                    continue
                try:
                    d = json.loads(pj)
                except ValueError:
                    continue
                if not isinstance(d, dict):
                    continue
                start_ms = ms(requested_at)
                end_ms = ms(d.get('startedAt'))
                if start_ms is not None and end_ms is not None and end_ms >= start_ms:
                    dispatches.append((str(run_id), str(thread_id or ''), start_ms, end_ms))
        except sqlite3.Error:
            pass
    finally:
        t3.close()

    by_thread: dict[str, list[tuple[int, int | None, int | None]]] = {}
    for sid, tid, started, ended in db.x(
        '''SELECT id, t3_thread_id, started_at, ended_at
           FROM session
           WHERE t3_thread_id IS NOT NULL
           ORDER BY coalesce(started_at, 0) ASC, id ASC'''
    ).fetchall():
        by_thread.setdefault(tid, []).append((sid, started, ended))

    db.begin()
    try:
        for req_id, tid, start_ms, end_ms in approvals:
            sid = _pick_session_for_thread(by_thread.get(tid, []), start_ms)
            db.x(
                '''INSERT INTO wait_interval(external_id, session_id, work_item_id, start_ms, end_ms, bucket)
                   VALUES (?, ?, NULL, ?, ?, 'approval')
                   ON CONFLICT(external_id) DO UPDATE SET
                     session_id = coalesce(excluded.session_id, wait_interval.session_id),
                     start_ms   = excluded.start_ms,
                     end_ms     = excluded.end_ms,
                     bucket     = excluded.bucket''',
                (f't3-approval:{req_id}', sid, start_ms, end_ms),
            )
        for run_id, tid, start_ms, end_ms in dispatches:
            sid = _pick_session_for_thread(by_thread.get(tid, []), start_ms)
            db.x(
                '''INSERT INTO wait_interval(external_id, session_id, work_item_id, start_ms, end_ms, bucket)
                   VALUES (?, ?, NULL, ?, ?, 'dispatch')
                   ON CONFLICT(external_id) DO UPDATE SET
                     session_id = coalesce(excluded.session_id, wait_interval.session_id),
                     start_ms   = excluded.start_ms,
                     end_ms     = excluded.end_ms,
                     bucket     = excluded.bucket''',
                (f't3-run:{run_id}', sid, start_ms, end_ms),
            )
        db.set_meta('last_sync:t3_waits', str(int(time.time() * 1000)))
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {'approval_waits': len(approvals), 'dispatch_waits': len(dispatches)}

