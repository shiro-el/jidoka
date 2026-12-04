import glob
import json
import os
import re
import subprocess
import sys
import time
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from jidoka.telemetry import antigravity, t3
from jidoka.telemetry.antigravity import AgyIngest
from jidoka.telemetry.base import AGY, CLAUDE, CODEX, deduplicate_work_items, ms
from jidoka.telemetry.claude import ClaudeIngest
from jidoka.telemetry.codex import CodexIngest
from jidoka.telemetry.db import DB

INGESTERS = {CLAUDE: ClaudeIngest, CODEX: CodexIngest, AGY: AgyIngest}


def standard_roots():
    home = os.path.expanduser('~')
    return {
        CLAUDE: [f'{home}/.claude/projects'],
        CODEX: [f'{home}/.codex/sessions', f'{home}/.codex/archived_sessions'],
        AGY: [f'{home}/.gemini/antigravity-cli/brain',
              f'{home}/.t3/userdata/providers/antigravity/*/antigravity-acp/brain'],
    }


@dataclass(frozen=True)
class IngestSettings:
    db: Path
    raw: Path
    roots: dict = field(default_factory=standard_roots)
    bot_markers: tuple[str, ...] = ()
    t3_state_db: str | None = None
    recompute_bots: bool = False
    full: bool = False
    limit: int | None = None


def order_key(source_id, path):
    """Ingest order: first timestamp, then originals before the resumed or forked files that copy them.

    Claude copies keep the original sessionId on the inherited prefix, so a first record whose
    sessionId differs from the file stem marks the file as the copy.
    """
    ts, copy = 1 << 62, 0
    try:
        with open(path, 'rb') as f:
            for n in range(30):
                line = f.readline()
                if not line:
                    break
                if n == 0 and source_id == CLAUDE:
                    try:
                        sid = json.loads(line).get('sessionId')
                    except (ValueError, AttributeError):
                        sid = None
                    copy = int(bool(sid) and sid != os.path.basename(path)[:-len('.jsonl')])
                m = re.search(rb'"(?:timestamp|created_at)"\s*:\s*"([^"]+)"', line)
                if m:
                    ts = ms(m.group(1).decode()) or ts
                    break
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        mtime = 0
    return ts, copy, mtime, path


def discover_files(source_id, roots):
    out = []
    seen = set()
    for pattern in roots:
        for root in sorted(glob.glob(pattern)):
            if not os.path.isdir(root):
                continue
            if source_id == AGY:
                for conv_dir in glob.glob(os.path.join(root, '*')):
                    logs = os.path.join(conv_dir, '.system_generated', 'logs')
                    full = os.path.join(logs, 'transcript_full.jsonl')
                    compact = os.path.join(logs, 'transcript.jsonl')
                    chosen = full if os.path.isfile(full) else (compact if os.path.isfile(compact) else None)
                    if chosen and chosen not in seen:
                        seen.add(chosen)
                        out.append(chosen)
            else:
                for p in glob.glob(os.path.join(root, '**', '*.jsonl'), recursive=True):
                    if p not in seen:
                        seen.add(p)
                        out.append(p)
    return out


@contextmanager
def ingest_lock(db_file: Path, *, if_idle: bool = False):
    """Advisory file lock around DB deletion and writes so concurrent ingests never collide."""
    db_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = db_file.parent / '.ingest.lock'
    if fcntl is None:
        yield True
        return
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if if_idle else 0)
        try:
            fcntl.flock(fd, flags)
            acquired = True
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)


def ingest_file(db, source_id, path, stats):
    st = os.stat(path)
    row = db.x('SELECT id, size, mtime_ns, byte_offset, line_count FROM ingest_file WHERE path = ?',
               (path,)).fetchone()
    if row is None and source_id == CODEX:
        base = os.path.basename(path)
        for old in db.x(
            'SELECT id, path, size, mtime_ns, byte_offset, line_count FROM ingest_file '
            'WHERE source_id = ? AND path LIKE ?',
            (CODEX, '%/' + base),
        ).fetchall():
            if os.path.basename(old[1]) == base and not os.path.exists(old[1]):
                db.x('UPDATE ingest_file SET path = ? WHERE id = ?', (path, old[0]))
                row = (old[0], old[2], old[3], old[4], old[5])
                break
    if row and row[1] == st.st_size and row[2] == st.st_mtime_ns:
        return
    if row and st.st_size < row[3]:
        print(f'  ! {path} shrank; skipped (re-run with --full to rebuild)', file=sys.stderr)
        return
    db.begin()
    if row:
        file_id, offset, line_no = row[0], row[3], row[4]
    else:
        file_id = db.ins('ingest_file', {'source_id': source_id, 'path': path})
        offset, line_no = 0, 0
    cls = INGESTERS[source_id]
    fi = cls(db, file_id, path)
    bad = 0
    with open(path, 'rb') as f:
        f.seek(offset)
        data = f.read()
    fi.start(data)
    end = data.rfind(b'\n') + 1          # never consume a half-written last line
    for raw in data[:end].splitlines():
        line_no += 1
        if not raw.strip():
            continue
        try:
            o = json.loads(raw)
        except ValueError:
            bad += 1
            o = None
        if not isinstance(o, dict):
            ev = db.ins('event', {'session_id': fi.session_id, 'file_id': file_id, 'line_no': line_no,
                                  'type': '_unparsed'})
            db.ins('raw.event_raw', {'event_id': ev, 'data': zlib.compress(raw, 6)})
            continue
        ts = ms(o.get('timestamp') or o.get('created_at'))
        typ, sub = cls.classify(o)
        inh = fi.inherited(o)
        ev = db.ins('event', {'session_id': fi.session_id, 'file_id': file_id, 'line_no': line_no,
                              'ts': ts, 'type': typ, 'subtype': sub, 'inherited': int(inh)})
        db.ins('raw.event_raw', {'event_id': ev, 'data': zlib.compress(raw, 6)})
        if not inh:
            fi.line_no = line_no
            fi.line(o, ev, ts)
        stats['lines'] += 1
    fi.flush_session()
    fi.finish()
    db.x('''UPDATE ingest_file SET size = ?, mtime_ns = ?, byte_offset = ?, line_count = ?,
            bad_lines = bad_lines + ?, ingested_at = ? WHERE id = ?''',
         (st.st_size, st.st_mtime_ns, offset + end, line_no, bad, int(time.time() * 1000), file_id))
    db.x('COMMIT')
    stats['files'] += 1


def git(path, *args):
    try:
        r = subprocess.run(['git', '-C', path, *args], capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def repo_name(remote, top):
    if remote:
        return re.sub(r'\.git$', '', remote.rstrip('/').rsplit('/', 1)[-1].rsplit(':', 1)[-1])
    return os.path.basename(top)


def resolve_repos(db, extra_roots=None):
    """Map workdirs to repos: codex git metadata, git on disk, T3 project roots, and deleted worktree paths."""
    extra_roots = extra_roots or {}
    git_cache = {}

    def git_repo_for(dir_path):
        if not dir_path or not os.path.isdir(dir_path):
            return None
        if dir_path in git_cache:
            return git_cache[dir_path]
        common = git(dir_path, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        res = None
        if common:
            top = os.path.dirname(common) if common.endswith('/.git') else common
            remote = git(dir_path, 'remote', 'get-url', 'origin')
            res = (remote, top)
        git_cache[dir_path] = res
        return res

    def assign_repo(wid, remote, top):
        key = remote or top
        rid = db.dim('repo', key=key, name=repo_name(remote, top), remote_url=remote)
        db.x('UPDATE workdir SET repo_id = ?, repo_checked = 1 WHERE id = ?', (rid, wid))
        return rid

    db.begin()
    for wid, path in db.x('SELECT id, path FROM workdir WHERE repo_checked = 0').fetchall():
        remote = db.one('''SELECT git_remote FROM session WHERE workdir_id = ? AND git_remote IS NOT NULL
                           LIMIT 1''', (wid,))
        top = None
        g = git_repo_for(path)
        if g:
            remote = remote or g[0]
            top = g[1]
        if remote or top:
            assign_repo(wid, remote, top)
        else:
            db.x('UPDATE workdir SET repo_checked = 1 WHERE id = ?', (wid,))

    repos_by_name = {}
    for rid, rname in db.x('SELECT id, name FROM repo').fetchall():
        repos_by_name.setdefault(rname.lower(), []).append(rid)
    known_dirs_by_parent = {}
    for wpath, wrid in db.x('SELECT path, repo_id FROM workdir WHERE repo_id IS NOT NULL').fetchall():
        if '/.claude/worktrees/' in wpath or '/.t3/worktrees/' in wpath:
            continue
        pdir, base = os.path.dirname(wpath), os.path.basename(wpath)
        if pdir and base:
            known_dirs_by_parent.setdefault(pdir, {})[base] = wrid

    for wid, path in db.x('SELECT id, path FROM workdir WHERE repo_id IS NULL').fetchall():
        root = extra_roots.get(path)
        if root:
            g = git_repo_for(root)
            if g:
                assign_repo(wid, g[0], g[1])
                continue
        if '/.claude/worktrees/' in path:
            base = path.split('/.claude/worktrees/', 1)[0]
            g = git_repo_for(base)
            if g:
                assign_repo(wid, g[0], g[1])
                continue
        if '/.t3/worktrees/' in path:
            rname = path.split('/.t3/worktrees/', 1)[1].split('/', 1)[0].lower()
            hits = repos_by_name.get(rname)
            if hits and len(hits) == 1:
                db.x('UPDATE workdir SET repo_id = ?, repo_checked = 1 WHERE id = ?', (hits[0], wid))
                continue
        if not os.path.isdir(path):
            pdir, base = os.path.dirname(path), os.path.basename(path)
            siblings = known_dirs_by_parent.get(pdir)
            if siblings:
                low = base.lower()
                for sbase in sorted(siblings, key=len, reverse=True):
                    if low.startswith(sbase.lower() + '-'):
                        db.x('UPDATE workdir SET repo_id = ?, repo_checked = 1 WHERE id = ?', (siblings[sbase], wid))
                        break
    db.x('COMMIT')


SYSTEM_NOTIFICATION_PREFIXES = (
    'Delegated task node:',
    'Update on pull request #',
    '<SYSTEM_MESSAGE>',
    '<system_notification>',
    '[T3 Code: scheduled task',
    '[T3 Code: this message came through T3 Code',
    'Context handoff (',
    '<task-notification>',
    '<system-reminder>',
    '<local-command-caveat>',
)

PR_WATCH_PHRASES = (
    'was merged',
    'was closed',
    'so T3 Code stopped watching',
    'T3 Code is watching',
    'conflicts with its base branch',
)

WORKER_BRIEF_MARKERS = (
    'poteto-mode/worker.md',
    'Write your result to a file whose last nonempty line is',
    'harness/pstack/claude-code/agents/',
    'harness/pstack/claude-code/skills/poteto-mode/',
)


def is_system_notification_prompt(text: str | None) -> bool:
    """Return True for automated T3/PR/harness notification prompts that are not real human input."""
    if not text:
        return False
    stripped = text.lstrip()
    if any(stripped.startswith(prefix) for prefix in SYSTEM_NOTIFICATION_PREFIXES):
        return True
    if stripped.startswith('Pull request #') and any(p in stripped for p in PR_WATCH_PHRASES):
        return True
    if stripped.startswith('PR #') and '(https://github.com/' in stripped:
        return True
    return False


def _sys_notif_like_clause(col: str) -> str:
    prefixes = [f"ltrim({col}) LIKE '{p}%'" for p in SYSTEM_NOTIFICATION_PREFIXES]
    pr_watch = (
        f"(ltrim({col}) LIKE 'Pull request #%' AND ("
        + ' OR '.join(f"{col} LIKE '%{p}%'" for p in PR_WATCH_PHRASES)
        + '))'
    )
    pr_short = f"(ltrim({col}) LIKE 'PR #%' AND {col} LIKE '%(https://github.com/%')"
    return ' OR '.join([*prefixes, pr_watch, pr_short])


def _worker_brief_like_clause(col: str) -> str:
    markers = ' OR '.join(f"{col} LIKE '%{m}%'" for m in WORKER_BRIEF_MARKERS)
    return f"ltrim({col}) NOT LIKE '<command-message>%' AND ({markers})"


POST_SQL = [
    '''UPDATE session SET
         started_at = (SELECT min(ts) FROM event e WHERE e.session_id = session.id AND e.inherited = 0),
         ended_at   = (SELECT max(ts) FROM event e WHERE e.session_id = session.id AND e.inherited = 0)''',
    '''UPDATE session SET parent_session_id = (
         SELECT p.id FROM session p WHERE p.source_id = session.source_id
           AND p.external_id = session.parent_external_id)
       WHERE parent_external_id IS NOT NULL AND parent_session_id IS NULL''',
    # claude resume: session whose history was copied from an earlier one
    '''UPDATE session SET relation = 'resume', parent_session_id = (
         SELECT m.session_id FROM message_copy c JOIN message m ON m.id = c.message_id
         WHERE c.session_id = session.id ORDER BY c.event_id LIMIT 1)
       WHERE relation IS NULL AND parent_session_id IS NULL
         AND EXISTS (SELECT 1 FROM message_copy c WHERE c.session_id = session.id)''',
    '''UPDATE session SET spawned_by_tool_call_id = (
         SELECT tc.id FROM tool_call tc WHERE tc.spawned_external_id = session.external_id)
       WHERE relation = 'subagent' AND spawned_by_tool_call_id IS NULL''',
    # codex: each item belongs to the next usage record in the same turn
    '''UPDATE tool_call SET response_id = (
         SELECT r.id FROM model_response r WHERE r.session_id = tool_call.session_id
           AND r.turn_id IS tool_call.turn_id AND r.event_id > tool_call.event_id
         ORDER BY r.event_id LIMIT 1)
       WHERE response_id IS NULL AND session_id IN (SELECT id FROM session WHERE source_id = 2)''',
    '''UPDATE message SET response_id = (
         SELECT r.id FROM model_response r WHERE r.session_id = message.session_id
           AND r.turn_id IS message.turn_id AND r.event_id > message.event_id
         ORDER BY r.event_id LIMIT 1)
       WHERE response_id IS NULL AND role = 'assistant'
         AND session_id IN (SELECT id FROM session WHERE source_id = 2)''',
    # codex: an action belongs to the call that was open when it started; long commands
    # finish after the call already returned, so match on start time first
    '''UPDATE action SET tool_call_id = (
         SELECT tc.id FROM tool_call tc WHERE tc.session_id = action.session_id
           AND tc.started_at <= action.started_at + 1000
           AND coalesce(tc.ended_at, 1 << 62) >= action.started_at
         ORDER BY tc.started_at DESC LIMIT 1)
       WHERE tool_call_id IS NULL AND action.started_at IS NOT NULL''',
    '''UPDATE action SET tool_call_id = (
         SELECT tc.id FROM tool_call tc WHERE tc.session_id = action.session_id
           AND tc.event_id < action.event_id
           AND coalesce(tc.result_event_id, 1 << 62) > action.event_id
         ORDER BY tc.event_id DESC LIMIT 1)
       WHERE tool_call_id IS NULL''',
    # codex responses logged before any turn_context: use the session's, else the parent's model
    '''UPDATE model_response SET model_id = coalesce(
         (SELECT t.model_id FROM turn t WHERE t.session_id = model_response.session_id
            AND t.model_id IS NOT NULL ORDER BY t.id LIMIT 1),
         (SELECT t.model_id FROM turn t JOIN session s ON s.parent_session_id = t.session_id
            WHERE s.id = model_response.session_id AND t.model_id IS NOT NULL ORDER BY t.id LIMIT 1))
       WHERE model_id IS NULL''',
    # T3 agent-sent prompts ([T3 Code: the agent in T3 thread ...]) are not human prompts
    '''UPDATE message SET origin = CASE
         WHEN (SELECT relation FROM session s WHERE s.id = message.session_id) = 'subagent' THEN 'parent_agent'
         ELSE 'peer'
       END
       WHERE kind = 'prompt' AND coalesce(origin, 'human') IN ('human', 'sdk')
         AND id IN (
           SELECT cb.message_id FROM content_block cb JOIN blob b ON b.id = cb.blob_id
           WHERE cb.idx = 0 AND cb.type = 'text' AND b.text LIKE '[T3 Code: the agent in T3 thread %'
         )''',
    # Hive-chat (<hc ...>) inter-agent messages (raw or wrapped in <pasted_content>) are peer prompts
    '''UPDATE message SET origin = 'peer'
       WHERE kind = 'prompt' AND coalesce(origin, 'human') IN ('human', 'sdk')
         AND id IN (
           SELECT cb.message_id FROM content_block cb JOIN blob b ON b.id = cb.blob_id
           WHERE cb.idx = 0 AND cb.type = 'text'
             AND (
               ltrim(b.text) LIKE '<hc %'
               OR ltrim(b.text) LIKE '<hc>%'
               OR (ltrim(b.text) LIKE '<pasted_content %' AND (b.text LIKE '%<hc %' OR b.text LIKE '%<hc>%'))
             )
         )''',
    # CLI-spawned pstack/swarm worker briefs are parent_agent prompts, never human input
    f'''UPDATE message SET origin = 'parent_agent'
       WHERE kind = 'prompt' AND coalesce(origin, 'human') IN ('human', 'sdk')
         AND id IN (
           SELECT cb.message_id FROM content_block cb JOIN blob b ON b.id = cb.blob_id
           WHERE cb.idx = 0 AND cb.type = 'text' AND ({_worker_brief_like_clause('b.text')})
         )''',
    '''UPDATE turn SET trigger = (
         SELECT m.origin FROM message m
         WHERE m.turn_id = turn.id AND m.kind = 'prompt' AND m.origin IN ('parent_agent', 'peer')
         ORDER BY m.event_id LIMIT 1
       )
       WHERE coalesce(trigger, 'human') IN ('human', 'sdk')
         AND EXISTS (
           SELECT 1 FROM message m
           WHERE m.turn_id = turn.id AND m.kind = 'prompt' AND m.origin IN ('parent_agent', 'peer')
         )''',
    # Automated T3/PR/harness notifications injected as user turns are not human input.
    # Runs AFTER the [T3 Code: ...] parent_agent/peer pass so agent-to-agent origins stay intact.
    f'''UPDATE message SET origin = 'system_notification'
       WHERE kind = 'prompt' AND coalesce(origin, 'human') IN ('human', 'sdk')
         AND id IN (
           SELECT cb.message_id FROM content_block cb JOIN blob b ON b.id = cb.blob_id
           WHERE cb.idx = 0 AND cb.type = 'text' AND ({_sys_notif_like_clause('b.text')})
         )''',
    '''UPDATE turn SET trigger = 'system_notification'
       WHERE coalesce(trigger, 'human') IN ('human', 'sdk')
         AND EXISTS (
           SELECT 1 FROM message m
           WHERE m.turn_id = turn.id AND m.kind = 'prompt' AND m.origin = 'system_notification'
         )''',
    # full-text index for conversational text (fts_indexed tracks what is already in)
    '''CREATE TEMP TABLE IF NOT EXISTS fts_new (blob_id INTEGER PRIMARY KEY)''',
    '''DELETE FROM fts_new''',
    '''INSERT OR IGNORE INTO fts_new
       SELECT cb.blob_id FROM content_block cb JOIN message m ON m.id = cb.message_id
       JOIN blob b ON b.id = cb.blob_id
       WHERE cb.type IN ('text', 'thinking', 'reasoning')
         AND m.kind IN ('prompt', 'response', 'reasoning', 'agent_message', 'notification')
         AND b.length > 0 AND cb.blob_id NOT IN (SELECT blob_id FROM fts_indexed)''',
    '''INSERT INTO fts_text(rowid, text) SELECT b.id, b.text FROM fts_new n JOIN blob b ON b.id = n.blob_id''',
    '''INSERT INTO fts_indexed SELECT blob_id FROM fts_new''',
]




def tag_bots(db, markers, recompute):
    """Recompute is_bot from configured markers; with none configured, keep inherited tags unless asked."""
    if markers or recompute:
        db.x('CREATE TEMP TABLE IF NOT EXISTS bot_marker (marker TEXT PRIMARY KEY)')
        db.x('DELETE FROM bot_marker')
        for marker in markers:
            db.x('INSERT OR IGNORE INTO bot_marker VALUES (?)', (marker,))
        db.x('UPDATE session SET is_bot = 0 WHERE is_bot <> 0')
        db.x('''UPDATE session SET is_bot = 1 WHERE id IN (
               SELECT m.session_id FROM message m JOIN content_block cb ON cb.message_id = m.id
               JOIN blob b ON b.id = cb.blob_id
               JOIN bot_marker k ON substr(b.text, 1, length(k.marker)) = k.marker
               WHERE m.kind = 'prompt' AND cb.type = 'text')''')
    db.x('''WITH RECURSIVE bots(id) AS (
           SELECT id FROM session WHERE is_bot = 1
           UNION SELECT s.id FROM session s JOIN bots ON s.parent_session_id = bots.id)
         UPDATE session SET is_bot = 1 WHERE is_bot = 0 AND id IN bots''')


def run_ingest(settings: IngestSettings) -> dict:
    if settings.full:
        for p in (settings.db, settings.raw):
            for suf in ('', '-wal', '-shm'):
                Path(f'{p}{suf}').unlink(missing_ok=True)
    settings.db.parent.mkdir(parents=True, exist_ok=True)
    db = DB(str(settings.db), str(settings.raw))
    files = []
    for sid, roots in settings.roots.items():
        fs = discover_files(sid, roots)
        keys = {p: order_key(sid, p) for p in fs}
        fs = sorted(fs, key=keys.get)[: settings.limit] if settings.limit else fs
        files += [(keys[p], sid, p) for p in fs]
    files.sort(key=lambda f: (*f[0][:3], f[1], f[2]))
    stats = {'files': 0, 'lines': 0}
    t0 = time.time()
    for n, (_, sid, path) in enumerate(files, 1):
        try:
            ingest_file(db, sid, path, stats)
        except Exception:
            db.x('ROLLBACK')
            print(f'  ! failed: {path}', file=sys.stderr)
            raise
        if n % 100 == 0 and stats['lines']:
            print(f'  {n}/{len(files)} files, {stats["lines"]} lines, {time.time() - t0:.0f}s', file=sys.stderr)
    antigravity.refresh_meta(db)
    extra_roots = t3.refresh_meta(db, settings.t3_state_db)
    resolve_repos(db, extra_roots)
    db.begin()
    for q in POST_SQL:
        db.x(q)
    t3.link_delegations(db)
    tag_bots(db, settings.bot_markers, settings.recompute_bots)
    db.set_meta('last_sync:logs', str(int(time.time() * 1000)))
    db.x('COMMIT')
    t3_waits = t3.extract_waits(db, settings.t3_state_db)
    dedup = deduplicate_work_items(db.c)
    db.x('ANALYZE')
    db.c.close()
    return {**stats, **dedup, 't3_waits': t3_waits, 'discovered': len(files),
            'seconds': round(time.time() - t0, 3), 'db': str(settings.db), 'raw': str(settings.raw)}
