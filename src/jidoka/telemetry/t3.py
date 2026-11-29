import json
import os
import sqlite3

from jidoka.telemetry.base import AGY, CLAUDE, CODEX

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

    db.x('BEGIN')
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

