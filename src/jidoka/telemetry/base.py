import json
import re
from datetime import datetime

CLAUDE, CODEX, AGY = 1, 2, 3
SOURCE_NAMES = {CLAUDE: 'claude', CODEX: 'codex', AGY: 'agy'}
_REMOTE_SLUG_RE = re.compile(r'[:/]([^/:]+/[^/]+?)(?:\.git)?/?$')


def canonical_repo_slug(remote_url: str | None, fallback: str | None) -> str:
    """Extract 'Owner/Repo' from a git remote URL when present, otherwise return fallback."""
    if remote_url:
        cleaned = remote_url.strip()
        m = _REMOTE_SLUG_RE.search(cleaned)
        if m:
            slug = m.group(1).strip('/')
            if slug and '/' in slug:
                return slug
    if fallback:
        return fallback.strip().strip('/')
    return 'unknown'


def canonical_repo_key(repo: str | None) -> str:
    """Lowercase normalized repo key for case-insensitive matching across git and GitHub enrichment."""
    if not repo:
        return 'unknown'
    cleaned = repo.strip().strip('/')
    if cleaned.endswith('.git'):
        cleaned = cleaned[:-4]
    return cleaned.lower() or 'unknown'


def deduplicate_work_items(conn) -> dict[str, int]:
    """Safely merge duplicate bare-name vs owner/repo work_item rows for positive PR numbers."""
    conn.execute("UPDATE work_item SET repo_key = lower(trim(repo, '/')) WHERE repo_key IS NULL")

    # 1. Exact same (repo_key, pr_number) differing only by repo casing.
    case_dups = conn.execute(
        '''SELECT repo_key, pr_number, group_concat(id) AS ids
           FROM work_item
           WHERE repo_key IS NOT NULL
           GROUP BY repo_key, pr_number
           HAVING count(*) > 1'''
    ).fetchall()

    # 2. Bare repo_key matching a unique owner/repo_key for the same positive pr_number.
    qualified_by_base: dict[str, set[str]] = {}
    for (rk,) in conn.execute("SELECT DISTINCT repo_key FROM work_item WHERE repo_key LIKE '%/%'").fetchall():
        base = rk.rsplit('/', 1)[-1]
        qualified_by_base.setdefault(base, set()).add(rk)
    unique_alias = {base: next(iter(rks)) for base, rks in qualified_by_base.items() if len(rks) == 1}

    merge_pairs: list[tuple[int, int]] = []
    for _, _, raw_ids in case_dups:
        ids = sorted(int(x) for x in str(raw_ids).split(','))
        survivor = ids[0]
        for dup in ids[1:]:
            merge_pairs.append((dup, survivor))

    for bare_key, qual_key in unique_alias.items():
        rows = conn.execute(
            '''SELECT b.id, q.id
               FROM work_item b
               JOIN work_item q ON q.pr_number = b.pr_number AND q.repo_key = ?
               WHERE b.repo_key = ? AND b.pr_number > 0 AND b.id <> q.id''',
            (qual_key, bare_key),
        ).fetchall()
        for dup_id, surv_id in rows:
            merge_pairs.append((int(dup_id), int(surv_id)))

    merged = 0
    seen_dups: set[int] = set()
    for dup_id, surv_id in merge_pairs:
        if dup_id in seen_dups or dup_id == surv_id:
            continue
        seen_dups.add(dup_id)
        dup_row = conn.execute(
            'SELECT diff_class, files, additions, deletions, merged_at, head_branch, head_sha '
            'FROM work_item WHERE id = ?',
            (dup_id,),
        ).fetchone()
        surv_row = conn.execute(
            'SELECT diff_class, files, additions, deletions, merged_at, repo_key, head_branch, head_sha '
            'FROM work_item WHERE id = ?',
            (surv_id,),
        ).fetchone()
        if dup_row is None or surv_row is None:
            continue
        # Prefer git-classified non-unknown diff_class; prefer survivor (GitHub/qualified) for PR stats.
        new_class = surv_row[0] if surv_row[0] != 'unknown' else dup_row[0]
        new_files = surv_row[1] if surv_row[1] is not None else dup_row[1]
        new_adds = surv_row[2] if surv_row[2] is not None else dup_row[2]
        new_dels = surv_row[3] if surv_row[3] is not None else dup_row[3]
        new_merged = surv_row[4] if surv_row[4] is not None else dup_row[4]
        surv_repo_key = surv_row[5]
        new_branch = surv_row[6] if surv_row[6] is not None else dup_row[5]
        new_sha = surv_row[7] if surv_row[7] is not None else dup_row[6]
        conn.execute(
            '''UPDATE work_item
               SET diff_class = ?, files = ?, additions = ?, deletions = ?, merged_at = ?,
                   head_branch = ?, head_sha = ?
               WHERE id = ?''',
            (new_class, new_files, new_adds, new_dels, new_merged, new_branch, new_sha, surv_id),
        )
        # Re-point child tables safely without violating child UNIQUE constraints.
        conn.execute(
            '''INSERT OR IGNORE INTO verdict(work_item_id, reviewer_model, round, verdict, p_level)
               SELECT ?, reviewer_model, round, verdict, p_level FROM verdict WHERE work_item_id = ?''',
            (surv_id, dup_id),
        )
        conn.execute('DELETE FROM verdict WHERE work_item_id = ?', (dup_id,))
        conn.execute(
            '''INSERT OR IGNORE INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)
               SELECT ?, detected_at, severity, source, discovery_delay_ms
               FROM defect_escape WHERE work_item_id = ?''',
            (surv_id, dup_id),
        )
        conn.execute('DELETE FROM defect_escape WHERE work_item_id = ?', (dup_id,))
        conn.execute('UPDATE wait_interval SET work_item_id = ? WHERE work_item_id = ?', (surv_id, dup_id))
        has_be = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='boundary_event'"
        ).fetchone()
        if has_be:
            conn.execute('UPDATE boundary_event SET work_item_id = ? WHERE work_item_id = ?', (surv_id, dup_id))
        has_wif = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_item_file'"
        ).fetchone()
        if has_wif:
            conn.execute(
                '''INSERT OR IGNORE INTO work_item_file(work_item_id, path)
                   SELECT ?, path FROM work_item_file WHERE work_item_id = ?''',
                (surv_id, dup_id),
            )
            conn.execute('DELETE FROM work_item_file WHERE work_item_id = ?', (dup_id,))
        has_wic = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_item_commit'"
        ).fetchone()
        if has_wic:
            if surv_repo_key:
                conn.execute(
                    '''INSERT OR IGNORE INTO work_item_commit(repo_key, sha, work_item_id, subject, committed_at_ms)
                       SELECT ?, sha, ?, subject, committed_at_ms
                       FROM work_item_commit WHERE work_item_id = ?''',
                    (surv_repo_key, surv_id, dup_id),
                )
                conn.execute('DELETE FROM work_item_commit WHERE work_item_id = ?', (dup_id,))
            else:
                conn.execute('UPDATE work_item_commit SET work_item_id = ? WHERE work_item_id = ?', (surv_id, dup_id))
        conn.execute('DELETE FROM work_item WHERE id = ?', (dup_id,))
        merged += 1

    # Also upgrade remaining bare-name rows that have no conflict when alias is unique.
    upgraded = 0
    for bare_key, qual_key in unique_alias.items():
        qual_repo = conn.execute(
            'SELECT repo FROM work_item WHERE repo_key = ? LIMIT 1', (qual_key,)
        ).fetchone()
        if not qual_repo:
            continue
        cur = conn.execute(
            '''UPDATE OR IGNORE work_item
               SET repo = ?, repo_key = ?
               WHERE repo_key = ? AND pr_number > 0''',
            (qual_repo[0], qual_key, bare_key),
        )
        upgraded += cur.rowcount

    return {'merged_duplicates': merged, 'upgraded_bare_repos': upgraded}


def ms(ts):
    if ts is None or ts == '':
        return None
    if isinstance(ts, (int, float)):
        return int(ts * 1000) if ts < 1e11 else int(ts)
    try:
        return int(datetime.fromisoformat(ts.replace('Z', '+00:00')).timestamp() * 1000)
    except (ValueError, AttributeError):
        return None


def clean(v):
    if isinstance(v, str):
        return v.encode('utf-8', 'replace').decode('utf-8')
    return v


def as_text(content):
    """Flatten a tool-result / message content value to text."""
    if content is None:
        return None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for c in content:
            if isinstance(c, dict):
                if 'text' in c:
                    parts.append(c['text'])
                elif c.get('type') in ('image', 'input_image'):
                    parts.append('[image]')
            elif isinstance(c, str):
                parts.append(c)
        return '\n'.join(parts)
    return json.dumps(content, ensure_ascii=False)


def diff_counts(lines):
    add = rem = 0
    for ln in lines:
        if ln.startswith('+') and not ln.startswith('+++'):
            add += 1
        elif ln.startswith('-') and not ln.startswith('---'):
            rem += 1
    return add, rem


class FileIngest:
    """Shared per-file state. Subclasses parse one source format."""
    source_id = None

    def __init__(self, db, file_id, path):
        self.db, self.file_id, self.path = db, file_id, path
        self.session_id = db.one('SELECT id FROM session WHERE file_id = ?', (file_id,))
        self.turns = {}       # turn external id -> row id
        self.calls = {}       # tool call external id -> (row id, tool name, input, started_at)
        self.sess = {}        # session columns to fill if still NULL

    def finish(self):
        pass

    def inherited(self, o):
        return False

    def ensure_session(self, external_id, **cols):
        if self.session_id is None:
            row = {'source_id': self.source_id, 'external_id': external_id, 'file_id': self.file_id}
            row.update({k: v for k, v in cols.items() if v is not None})
            self.session_id = self.db.ins('session', row)
            if self.session_id is None:  # same external id seen in another file
                row['external_id'] = f'{external_id}#{self.file_id}'
                self.session_id = self.db.ins('session', row)

    def fill(self, **cols):
        for k, v in cols.items():
            if v is not None and k not in self.sess:
                self.sess[k] = v

    def flush_session(self):
        if self.session_id is None or not self.sess:
            return
        sets = ', '.join(f'{k} = coalesce({k}, ?)' for k in self.sess)
        self.db.x(f'UPDATE session SET {sets} WHERE id = ?', (*self.sess.values(), self.session_id))
        self.sess = {}

    def turn(self, external_id, **cols):
        if not external_id:
            return None
        t = self.turns.get(external_id)
        if t is None:
            key = external_id
            r = self.db.x('SELECT id, session_id FROM turn WHERE external_id = ?', (key,)).fetchone()
            if r and r[1] != self.session_id:   # turn id owned by another session (legacy subagent)
                key = f'{external_id}@{self.session_id}'
                r = self.db.x('SELECT id, session_id FROM turn WHERE external_id = ?', (key,)).fetchone()
            t = r[0] if r else self.db.ins('turn', {'session_id': self.session_id, 'external_id': key,
                                                     **{k: v for k, v in cols.items() if v is not None}})
            self.turns[external_id] = t
        return t

    def update_turn(self, turn_id, **cols):
        cols = {k: v for k, v in cols.items() if v is not None}
        if turn_id and cols:
            sets = ', '.join(f'{k} = ?' for k in cols)
            self.db.x(f'UPDATE turn SET {sets} WHERE id = ?', (*cols.values(), turn_id))

    def find_call(self, external_id):
        c = self.calls.get(external_id)
        if c is None:
            r = self.db.x('''SELECT tc.id, t.name, b.text, tc.started_at FROM tool_call tc
                             JOIN tool t ON t.id = tc.tool_id
                             LEFT JOIN blob b ON b.id = tc.input_blob_id
                             WHERE tc.external_id = ?''', (external_id,)).fetchone()
            if r:
                try:
                    inp = json.loads(r[2]) if r[2] else {}
                except ValueError:
                    inp = r[2]
                c = (r[0], r[1], inp, r[3])
                self.calls[external_id] = c
        return c

    def add_message(self, ev_id, external_id, **cols):
        """Insert a message; if it already exists elsewhere, record the copy and return None."""
        mid = self.db.ins('message', {'session_id': self.session_id, 'event_id': ev_id,
                                      'external_id': external_id, **cols})
        if mid is None:
            owner = self.db.x('SELECT id, session_id FROM message WHERE external_id = ?',
                              (external_id,)).fetchone()
            if owner and owner[1] != self.session_id:
                self.db.ins('message_copy', {'session_id': self.session_id, 'message_id': owner[0],
                                             'event_id': ev_id})
        return mid

    def add_block(self, message_id, idx, type_, text=None, tool_call_id=None):
        self.db.ins('content_block', {'message_id': message_id, 'idx': idx, 'type': type_,
                                      'blob_id': self.db.blob(text), 'tool_call_id': tool_call_id})

    def add_action(self, ev_id, external_id, kind, turn_id=None, tool_call_id=None, **cols):
        return self.db.ins('action', {'session_id': self.session_id, 'turn_id': turn_id,
                                      'tool_call_id': tool_call_id, 'event_id': ev_id,
                                      'external_id': external_id, 'kind': kind, **cols})

