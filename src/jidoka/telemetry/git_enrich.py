import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from jidoka.errors import UsageError
from jidoka.telemetry.base import canonical_repo_key, canonical_repo_slug, deduplicate_work_items
from jidoka.telemetry.db import DB
from jidoka.telemetry.ingest import repo_name as resolve_repo_name

DB_PATH_RE = re.compile(
    r'(?:^|/)(?:migrations?|migrate|alembic/versions|prisma/migrations|db/migrate)(?:/|$)'
    r'|(?:^|/)(?:schema|canonical)\.sql$'
    r'|\.(?:sql|prisma)$',
    re.IGNORECASE,
)

DB_DDL_RE = re.compile(
    r'\b(?:CREATE|ALTER|DROP)\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|VIEW|TRIGGER|SCHEMA|TYPE|ENUM|SEQUENCE)\b'
    r'|\b(?:ADD|DROP|RENAME)\s+COLUMN\b'
    r'|\bop\.(?:create_table|drop_table|add_column|drop_column|alter_column|create_index|execute)\s*\('
    r'|\bmigrations\.(?:CreateModel|AddField|RemoveField|AlterField|RunSQL)\b',
    re.IGNORECASE,
)

DOC_ONLY_EXTS = {'.md', '.rst', '.txt', '.adoc', '.gitignore', '.gitattributes', '.editorconfig'}

CONTROL_KEYWORDS = frozenset({
    'if', 'elif', 'else', 'for', 'while', 'try', 'except', 'finally', 'with', 'return', 'yield',
    'raise', 'throw', 'break', 'continue', 'pass', 'and', 'or', 'not', 'in', 'is', 'true', 'false',
    'null', 'none', 'nil', 'await', 'async', 'switch', 'case', 'default', 'catch', 'new', 'delete',
})

TOKEN_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\d+(?:\.\d+)?|\S')
IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
IMPORT_LINE_RE = re.compile(
    r'^\s*(?:from\s+[\w.]+\s+import\b|import\b|export\s+.*?\s+from\b|(?:const|let|var)\s+[^=]+=\s*require\s*\()',
)
DEF_SYMBOL_RE = re.compile(
    r'^\s*(?:async\s+)?(?:def|class|function|interface|type|func)\s+([A-Za-z_][A-Za-z0-9_]*)\b',
)

PR_NUMBER_PATTERNS = (
    re.compile(r'^Merge pull request #(\d+)\b', re.IGNORECASE),
    re.compile(r'\(#(\d+)\)\s*$'),
)

REVERT_SHA_RE = re.compile(r'This reverts commit ([0-9a-f]{7,40})\b', re.IGNORECASE)
REVERT_SUBJECT_RE = re.compile(r'^Revert\s+"(.+)"\s*$')
HOTFIX_REF_RE = re.compile(
    r'\b(?:hotfix|fix(?:es|ed)?|fixup|reverts?|regression(?:\s+from)?|introduced\s+in|caused\s+by)'
    r'(?:\s+(?:for|of|commit|pr))?\s+(?:commit\s+)?(?:(?P<sha>[0-9a-f]{7,40})|#(?P<pr>\d+))\b',
    re.IGNORECASE,
)
POST_MERGE_FIX_SUBJECT_RE = re.compile(r'^fix(?:\([^)]*\))?:\s+', re.IGNORECASE)
_SZZ_SKIP_PATH_RE = re.compile(
    r'\.generated\.|lock\b|docs/api/|(?:^|/)(?:__tests__|tests?)/|\.(?:test|spec|typecheck)\.|(?:\.md|\.json)$',
    re.IGNORECASE,
)
_HUNK_DEL_RE = re.compile(r'^@@ -(\d+)(?:,(\d+))? ')


@dataclass(frozen=True)
class CommitDiff:
    sha: str
    committed_at_ms: int
    subject: str
    body: str
    files: tuple[str, ...]
    additions: int
    deletions: int
    has_binary: bool
    has_rename: bool
    removed_lines: tuple[str, ...]
    added_lines: tuple[str, ...]


def _is_comment_or_blank(line: str) -> bool:
    s = line.strip()
    return not s or s.startswith(('#', '//', '/*', '*', '*/', '--'))


def _is_pure_import_edit(removed: list[str], added: list[str]) -> bool:
    return bool(removed or added) and all(IMPORT_LINE_RE.match(ln) for ln in (*removed, *added))


def _is_defined_symbol_rename(removed: list[str], added: list[str]) -> bool:
    if len(removed) != len(added) or not removed:
        return False
    defined_old: set[str] = set()
    for ln in removed:
        m = DEF_SYMBOL_RE.match(ln)
        if m:
            defined_old.add(m.group(1))
    if not defined_old:
        return False
    forward: dict[str, str] = {}
    reverse: dict[str, str] = {}
    changed = False
    for old_line, new_line in zip(removed, added, strict=True):
        old_toks = TOKEN_RE.findall(old_line)
        new_toks = TOKEN_RE.findall(new_line)
        if len(old_toks) != len(new_toks):
            return False
        for a, b in zip(old_toks, new_toks, strict=True):
            if a == b:
                continue
            if not (IDENT_RE.match(a) and IDENT_RE.match(b)):
                return False
            if a.lower() in CONTROL_KEYWORDS or b.lower() in CONTROL_KEYWORDS:
                return False
            if a not in defined_old:
                return False
            if a in forward and forward[a] != b:
                return False
            if b in reverse and reverse[b] != a:
                return False
            forward[a] = b
            reverse[b] = a
            changed = True
    return changed


def classify_diff(
    files: list[str] | tuple[str, ...],
    removed_lines: list[str] | tuple[str, ...],
    added_lines: list[str] | tuple[str, ...],
    *,
    has_binary: bool = False,
    has_rename: bool = False,
) -> str:
    """Classify a diff strictly from touched file paths and hunk lines, never from branch or commit labels."""
    if not files:
        return 'unknown'
    if any(DB_PATH_RE.search(p.replace('\\', '/')) for p in files):
        return 'db'
    for line in (*removed_lines, *added_lines):
        if DB_DDL_RE.search(line):
            return 'db'
    if has_binary and not removed_lines and not added_lines:
        return 'unknown'
    code_removed = [ln for ln in removed_lines if not _is_comment_or_blank(ln)]
    code_added = [ln for ln in added_lines if not _is_comment_or_blank(ln)]
    if not code_removed and not code_added:
        return 'mechanical' if (has_rename or removed_lines or added_lines) else 'unknown'
    if [re.sub(r'\s+', '', ln) for ln in code_removed] == [re.sub(r'\s+', '', ln) for ln in code_added]:
        return 'mechanical'
    if _is_pure_import_edit(code_removed, code_added):
        return 'mechanical'
    if _is_defined_symbol_rename(code_removed, code_added):
        return 'mechanical'
    if all(Path(p).suffix.lower() in DOC_ONLY_EXTS or Path(p).name in DOC_ONLY_EXTS for p in files):
        return 'mechanical'
    return 'logic'


def _git(repo: Path, *args: str) -> str:
    r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, errors='replace')
    if r.returncode != 0:
        raise UsageError(f'git -C {repo} {" ".join(args)} failed: {r.stderr.strip()}')
    return r.stdout


def _extract_pr_number(subject: str) -> int | None:
    for pat in PR_NUMBER_PATTERNS:
        m = pat.search(subject.strip())
        if m:
            return int(m.group(1))
    return None


def _synthetic_pr_number(sha: str) -> int:
    return -(int(sha[:12], 16) or 1)


def _read_commit_diff(repo: Path, sha: str, committed_at_ms: int, subject: str, body: str) -> CommitDiff:
    raw = _git(repo, 'show', '-m', '--first-parent', '--format=', '--numstat', '-M', '--patch', '--unified=0', sha)
    files: list[str] = []
    additions = 0
    deletions = 0
    has_binary = False
    has_rename = False
    removed: list[str] = []
    added: list[str] = []
    in_patch = False
    for line in raw.splitlines():
        if line.startswith('diff --git '):
            in_patch = True
            continue
        if not in_patch:
            parts = line.split('\t')
            if len(parts) == 3:
                a, d, path = parts
                if a == '-' or d == '-':
                    has_binary = True
                else:
                    additions += int(a)
                    deletions += int(d)
                if ' => ' in path:
                    has_rename = True
                    path = re.sub(r'\{[^{}]*? => ([^{}]*?)\}', r'\1', path)
                    if ' => ' in path:
                        path = path.split(' => ', 1)[1]
                files.append(path)
            continue
        if line.startswith(('rename from ', 'rename to ')):
            has_rename = True
        elif line.startswith('+++') or line.startswith('---') or line.startswith('@@'):
            continue
        elif line.startswith('+'):
            added.append(line[1:])
        elif line.startswith('-'):
            removed.append(line[1:])
    return CommitDiff(
        sha=sha,
        committed_at_ms=committed_at_ms,
        subject=subject,
        body=body,
        files=tuple(files),
        additions=additions,
        deletions=deletions,
        has_binary=has_binary,
        has_rename=has_rename,
        removed_lines=tuple(removed),
        added_lines=tuple(added),
    )


def _resolve_escape_targets(
    commit: CommitDiff,
    by_sha: dict[str, tuple[int, int]],
    by_pr: dict[int, tuple[int, int]],
    by_subject: dict[str, tuple[int, int]],
) -> list[tuple[int, int, str, str]]:
    targets: list[tuple[int, int, str, str]] = []
    seen_ids: set[int] = set()
    text = f'{commit.subject}\n{commit.body}'
    low = text.lower()
    source = 'incident' if 'incident' in low else ('integration' if 'integration' in low else 'hotfix')

    def lookup_sha(prefix: str) -> tuple[int, int] | None:
        prefix = prefix.lower()
        if prefix in by_sha:
            return by_sha[prefix]
        matches = [v for k, v in by_sha.items() if k.startswith(prefix)]
        return matches[0] if len(matches) == 1 else None

    for m in REVERT_SHA_RE.finditer(commit.body):
        hit = lookup_sha(m.group(1))
        if hit and hit[0] not in seen_ids:
            seen_ids.add(hit[0])
            targets.append((hit[0], hit[1], source, 'high'))

    if not targets:
        m = REVERT_SUBJECT_RE.match(commit.subject.strip())
        if m:
            hit = by_subject.get(m.group(1).strip())
            if hit and hit[0] not in seen_ids:
                seen_ids.add(hit[0])
                targets.append((hit[0], hit[1], source, 'high'))

    for m in HOTFIX_REF_RE.finditer(text):
        sha_ref, pr_ref = m.group('sha'), m.group('pr')
        hit = lookup_sha(sha_ref) if sha_ref else by_pr.get(int(pr_ref))
        if hit and hit[0] not in seen_ids:
            seen_ids.add(hit[0])
            sev = 'high' if 'revert' in low or 'incident' in low else 'medium'
            targets.append((hit[0], hit[1], source, sev))

    return targets


def _detect_post_merge_szz_escapes(
    repo_path: Path,
    commit: CommitDiff,
    current_wid: int,
    by_sha: dict[str, tuple[int, int]],
    mechanical_shas: set[str],
    *,
    max_hunks: int = 6,
) -> list[tuple[int, int, str, str]]:
    """SZZ-lite post-merge escape detection for `fix(...):` commits lacking an explicit #PR/SHA back-reference.

    Filters out comment/blank/import lines, `*.typecheck.*`/test/generated files, and mechanical
    (formatting/rename/import-only) blamed commits to prevent common SZZ false-attribution noise.
    """
    if not POST_MERGE_FIX_SUBJECT_RE.match(commit.subject.strip()):
        return []
    candidate_files = [p for p in commit.files if p and not _SZZ_SKIP_PATH_RE.search(p.replace('\\', '/'))]
    if not candidate_files:
        return []
    parent_check = subprocess.run(
        ['git', '-C', str(repo_path), 'rev-parse', '--verify', f'{commit.sha}^1'],
        capture_output=True, text=True,
    )
    if parent_check.returncode != 0:
        return []
    base_sha = parent_check.stdout.strip()
    diff_proc = subprocess.run(
        ['git', '-C', str(repo_path), 'diff', '--unified=0', base_sha, commit.sha, '--', *candidate_files[:12]],
        capture_output=True, text=True, errors='replace',
    )
    if diff_proc.returncode != 0:
        return []

    blamed_hits: dict[int, tuple[int, int]] = {}
    cur_file: str | None = None
    hunks_done = 0
    for line in diff_proc.stdout.splitlines():
        if line.startswith('--- a/'):
            cur_file = line[6:]
            continue
        if not cur_file or hunks_done >= max_hunks:
            continue
        m = _HUNK_DEL_RE.match(line)
        if not m:
            continue
        start = int(m.group(1))
        count = int(m.group(2)) if m.group(2) is not None else 1
        if start <= 0 or count <= 0:
            continue
        end = min(start + count - 1, start + 3)
        blame_proc = subprocess.run(
            [
                'git', '-C', str(repo_path), 'blame', '-w', '-M', '-C', '-p',
                f'-L{start},{end}', base_sha, '--', cur_file,
            ],
            capture_output=True, text=True, errors='replace',
        )
        if blame_proc.returncode != 0:
            continue
        cur_bsha: str | None = None
        for bl in blame_proc.stdout.splitlines():
            if len(bl) >= 40 and bl[40:41] == ' ':
                cur_bsha = bl[:40].lower()
            elif bl.startswith('\t') and cur_bsha is not None:
                code_line = bl[1:]
                if _is_comment_or_blank(code_line) or IMPORT_LINE_RE.match(code_line):
                    cur_bsha = None
                    continue
                if cur_bsha in mechanical_shas:
                    cur_bsha = None
                    continue
                hit = by_sha.get(cur_bsha)
                if hit is not None and hit[0] != current_wid and hit[1] < commit.committed_at_ms:
                    prev_count, prev_ts = blamed_hits.get(hit[0], (0, hit[1]))
                    blamed_hits[hit[0]] = (prev_count + 1, min(prev_ts, hit[1]))
                cur_bsha = None
        hunks_done += 1

    if not blamed_hits:
        return []
    # Pick the most frequently blamed introducing work_item (tie-break by earliest committed_at_ms)
    best_wid, (_, best_ts) = max(blamed_hits.items(), key=lambda kv: (kv[1][0], -kv[1][1]))
    return [(best_wid, best_ts, 'post_merge_fix', 'medium')]


def _upsert_work_item(
    db: DB,
    repo: str,
    pr_number: int,
    diff_class: str,
    files: int | None,
    additions: int | None,
    deletions: int | None,
    merged_at: int | None,
    file_paths: tuple[str, ...] = (),
) -> int:
    repo_key = canonical_repo_key(repo)
    db.x(
        '''INSERT INTO work_item(repo, repo_key, pr_number, diff_class, files, additions, deletions, merged_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(repo, pr_number) DO UPDATE SET
             repo_key   = excluded.repo_key,
             diff_class = CASE WHEN excluded.diff_class <> 'unknown' THEN excluded.diff_class
                               ELSE work_item.diff_class END,
             files      = coalesce(excluded.files, work_item.files),
             additions  = coalesce(excluded.additions, work_item.additions),
             deletions  = coalesce(excluded.deletions, work_item.deletions),
             merged_at  = coalesce(excluded.merged_at, work_item.merged_at)''',
        (repo, repo_key, pr_number, diff_class, files, additions, deletions, merged_at),
    )
    wid = db.one('SELECT id FROM work_item WHERE repo = ? AND pr_number = ?', (repo, pr_number))
    for path in file_paths:
        if path:
            db.x('INSERT OR IGNORE INTO work_item_file(work_item_id, path) VALUES (?, ?)', (wid, path))
    return wid


def _resolve_default_ref(repo_path: Path) -> str:
    r = subprocess.run(
        ['git', '-C', str(repo_path), 'symbolic-ref', '--quiet', '--short', 'refs/remotes/origin/HEAD'],
        capture_output=True, text=True,
    )
    if r.returncode == 0:
        ref = r.stdout.strip()
        if ref:
            v = subprocess.run(
                ['git', '-C', str(repo_path), 'rev-parse', '--verify', f'{ref}^{{commit}}'],
                capture_output=True, text=True,
            )
            if v.returncode == 0:
                return ref
    return 'HEAD'


def discover_local_git_repos(db: DB) -> list[Path]:
    """Return deduplicated canonical local git repository roots referenced by workdirs on disk."""
    seen_common: set[str] = set()
    roots: list[Path] = []
    for (raw_path,) in db.x('SELECT DISTINCT path FROM workdir WHERE path IS NOT NULL ORDER BY path').fetchall():
        if not raw_path or not os.path.isdir(raw_path):
            continue
        try:
            proc = subprocess.run(
                ['git', '-C', raw_path, 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                capture_output=True, text=True, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        common = proc.stdout.strip()
        if not common or common in seen_common:
            continue
        seen_common.add(common)
        if common.endswith('/.git'):
            top = os.path.dirname(common)
        else:
            top_proc = subprocess.run(
                ['git', '-C', raw_path, 'rev-parse', '--show-toplevel'],
                capture_output=True, text=True, timeout=5,
            )
            top = top_proc.stdout.strip() if top_proc.returncode == 0 else ''
        if top and os.path.isdir(top):
            roots.append(Path(top).resolve())
    return sorted(set(roots))


def _load_escape_baseline(
    db: DB,
    repo_key: str,
) -> tuple[dict[str, tuple[int, int]], dict[int, tuple[int, int]], dict[str, tuple[int, int]]]:
    by_sha: dict[str, tuple[int, int]] = {}
    by_pr: dict[int, tuple[int, int]] = {}
    by_subject: dict[str, tuple[int, int]] = {}
    for sha, wid, subject, committed_at_ms in db.x(
        '''SELECT sha, work_item_id, subject, committed_at_ms
           FROM work_item_commit WHERE repo_key = ?''',
        (repo_key,),
    ).fetchall():
        entry = (int(wid), int(committed_at_ms))
        by_sha[sha.lower()] = entry
        if subject:
            by_subject[subject.strip()] = entry
    for wid, pr_num, merged_at in db.x(
        '''SELECT id, pr_number, merged_at
           FROM work_item
           WHERE repo_key = ? AND pr_number > 0 AND merged_at IS NOT NULL''',
        (repo_key,),
    ).fetchall():
        by_pr[int(pr_num)] = (int(wid), int(merged_at))
    return by_sha, by_pr, by_subject


def ingest_git(
    db: DB,
    repo_path: Path,
    *,
    repo_name: str | None = None,
    incremental: bool = False,
    ref: str | None = None,
    lookback_days: int = 0,
) -> dict:
    repo_path = repo_path.resolve()
    if not repo_path.is_dir():
        raise UsageError(f'--git {repo_path}: not a directory')
    top = _git(repo_path, 'rev-parse', '--show-toplevel').strip()
    remote_proc = subprocess.run(
        ['git', '-C', str(repo_path), 'remote', 'get-url', 'origin'],
        capture_output=True, text=True,
    )
    remote = remote_proc.stdout.strip() if remote_proc.returncode == 0 else None
    fallback_name = resolve_repo_name(remote, top)
    repo = repo_name or canonical_repo_slug(remote, fallback_name)
    repo_key = canonical_repo_key(repo)

    target_ref = ref or (_resolve_default_ref(repo_path) if incremental else 'HEAD')
    head_proc = subprocess.run(
        ['git', '-C', str(repo_path), 'rev-parse', '--verify', f'{target_ref}^{{commit}}'],
        capture_output=True, text=True,
    )
    if head_proc.returncode != 0:
        return {
            'repo': repo,
            'repo_key': repo_key,
            'ref': target_ref,
            'incremental': incremental,
            'commits_inspected': 0,
            'work_items': 0,
            'diff_classes': {'db': 0, 'logic': 0, 'mechanical': 0, 'unknown': 0},
            'defect_escapes': 0,
            'merged_duplicates': 0,
            'upgraded_bare_repos': 0,
        }
    target_sha = head_proc.stdout.strip()
    cursor_key = f'git_cursor:{repo_key}'
    cursor_sha = db.get_meta(cursor_key)
    now_ms = int(time.time() * 1000)

    used_incremental = False
    log_args = ['log', '--reverse', '--format=%H%x1f%ct%x1f%s%x1f%b%x1e']
    if incremental and cursor_sha:
        if cursor_sha == target_sha:
            db.begin()
            db.set_meta(f'last_sync:git:{repo_key}', str(now_ms))
            db.x('COMMIT')
            return {
                'repo': repo,
                'repo_key': repo_key,
                'ref': target_ref,
                'incremental': True,
                'up_to_date': True,
                'commits_inspected': 0,
                'work_items': 0,
                'diff_classes': {'db': 0, 'logic': 0, 'mechanical': 0, 'unknown': 0},
                'defect_escapes': 0,
                'merged_duplicates': 0,
                'upgraded_bare_repos': 0,
            }
        anc = subprocess.run(
            ['git', '-C', str(repo_path), 'merge-base', '--is-ancestor', cursor_sha, target_sha],
            capture_output=True, text=True,
        )
        if anc.returncode == 0:
            log_args.append(f'{cursor_sha}..{target_sha}')
            used_incremental = True
        else:
            log_args.append(target_sha)
    else:
        if incremental and lookback_days > 0:
            has_prior = db.one('SELECT 1 FROM work_item_commit WHERE repo_key = ? LIMIT 1', (repo_key,))
            if not has_prior:
                log_args.append(f'--since={lookback_days}.days.ago')
        log_args.append(target_sha)

    raw_log = _git(repo_path, *log_args)
    entries = [rec for rec in raw_log.split('\x1e') if rec.strip()]

    by_sha, by_pr, by_subject = _load_escape_baseline(db, repo_key) if used_incremental else ({}, {}, {})
    mechanical_shas: set[str] = (
        {
            str(sha).lower()
            for (sha,) in db.x(
                '''SELECT wic.sha FROM work_item_commit wic
                   JOIN work_item w ON w.id = wic.work_item_id
                   WHERE wic.repo_key = ? AND w.diff_class = 'mechanical' ''',
                (repo_key,),
            ).fetchall()
        }
        if used_incremental
        else set()
    )
    class_counts = {'db': 0, 'logic': 0, 'mechanical': 0, 'unknown': 0}
    work_items = 0
    escapes = 0

    db.begin()
    try:
        for rec in entries:
            parts = rec.lstrip('\n').split('\x1f')
            if len(parts) < 4:
                continue
            sha, ct_str, subject, body = parts[0].strip(), parts[1].strip(), parts[2], parts[3]
            committed_at_ms = int(ct_str) * 1000
            diff = _read_commit_diff(repo_path, sha, committed_at_ms, subject, body)
            diff_class = classify_diff(
                diff.files, diff.removed_lines, diff.added_lines,
                has_binary=diff.has_binary, has_rename=diff.has_rename,
            )
            pr_num = _extract_pr_number(subject)
            item_pr = pr_num if pr_num is not None else _synthetic_pr_number(sha)
            wid = _upsert_work_item(
                db, repo, item_pr, diff_class,
                len(diff.files), diff.additions, diff.deletions, committed_at_ms,
                file_paths=diff.files,
            )
            db.x(
                '''INSERT INTO work_item_commit(repo_key, sha, work_item_id, subject, committed_at_ms)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(repo_key, sha) DO UPDATE SET
                     work_item_id    = excluded.work_item_id,
                     subject         = excluded.subject,
                     committed_at_ms = excluded.committed_at_ms''',
                (repo_key, sha.lower(), wid, subject.strip(), committed_at_ms),
            )
            work_items += 1
            class_counts[diff_class] += 1

            escape_targets = _resolve_escape_targets(diff, by_sha, by_pr, by_subject)
            if not escape_targets:
                escape_targets = _detect_post_merge_szz_escapes(repo_path, diff, wid, by_sha, mechanical_shas)
            for target_wid, target_merged_at, source, severity in escape_targets:
                if target_wid == wid:
                    continue
                delay_ms = max(committed_at_ms - target_merged_at, 0)
                db.x(
                    '''INSERT INTO defect_escape(work_item_id, detected_at, severity, source, discovery_delay_ms)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(work_item_id, source, detected_at) DO UPDATE SET
                         severity = coalesce(excluded.severity, defect_escape.severity),
                         discovery_delay_ms = excluded.discovery_delay_ms''',
                    (target_wid, committed_at_ms, severity, source, delay_ms),
                )
                escapes += 1

            by_sha[sha.lower()] = (wid, committed_at_ms)
            if diff_class == 'mechanical':
                mechanical_shas.add(sha.lower())
            if pr_num is not None:
                by_pr[pr_num] = (wid, committed_at_ms)
            by_subject[subject.strip()] = (wid, committed_at_ms)
        dedup = deduplicate_work_items(db.c)
        db.set_meta(cursor_key, target_sha)
        db.set_meta(f'last_sync:git:{repo_key}', str(now_ms))
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        'repo': repo,
        'repo_key': repo_key,
        'ref': target_ref,
        'incremental': used_incremental,
        'commits_inspected': len(entries),
        'work_items': work_items,
        'diff_classes': class_counts,
        'defect_escapes': escapes,
        **dedup,
    }
