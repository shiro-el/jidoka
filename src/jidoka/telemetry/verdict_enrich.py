"""Permanent enrichment pass that extracts structured AI review verdicts from ingested sessions.

Populates `verdict(work_item_id, reviewer_model, round, verdict, p_level)` using the actual
primary model from `v_canonical_run` (never the GitHub token owner), closing the MSA gap where
GitHub PR comment ingestion left all AI reviews as `NO_VERDICT` under the human's login.
"""

from __future__ import annotations

import re

from jidoka.telemetry.base import canonical_repo_key
from jidoka.telemetry.db import DB

_REVIEW_TITLE_RE = re.compile(r'\b(?:review|audit|interrogate|re-?check|verdict)\b', re.IGNORECASE)
_VERDICT_HEADER_RE = re.compile(
    r'(?:^|\n)\s*(?:[-*]\s*)?(?:\*\*|`)?verdict(?:\*\*|`)?\s*[:\-=]\s*(?:\*\*|`)?'
    r'(request[_\s-]?changes|changes[_\s-]?requested|fail|approve[d]?|pass|no[_\s-]?verdict)\b',
    re.IGNORECASE,
)
_VERDICT_INLINE_RE = re.compile(
    r'\bverdict\s*[:\-=]\s*[`*_\s]*'
    r'(request[_\s-]?changes|changes[_\s-]?requested|fail|approve[d]?|pass|no[_\s-]?verdict)\b',
    re.IGNORECASE,
)
_VERDICT_FAIL_BARE_RE = re.compile(r'\bREQUEST_CHANGES\b', re.IGNORECASE)
_VERDICT_PASS_BARE_RE = re.compile(r'(?:^|\n)\s*(?:##+\s*)?(?:\*\*|`)?APPROVE(?:D)?(?:\*\*|`)?\b', re.IGNORECASE)
_VERDICT_NONE_RE = re.compile(r'\bNO_VERDICT\b', re.IGNORECASE)
_ROUND_WORD_RE = re.compile(r'\bround[-\s]*([1-9]\d?)\b', re.IGNORECASE)
_ROUND_SHORT_RE = re.compile(
    r'(?:review(?:er)?|re-?check|audit|verify|stage-?\d|pr\s*#?\d+|#\d+)'
    r'[^(\n]{0,40}\bR([1-9])(?![\dA-Za-z]|[–—-](?:R?\d|[a-zA-Z]))',
    re.IGNORECASE,
)
_PR_REF_RE = re.compile(r'(?:/pull/|PR\s*#|#)(\d{2,6})\b', re.IGNORECASE)
_P_LEVEL_RE = re.compile(r'\b(P[0-3])\b')


def _classify_verdict_token(token: str) -> str:
    norm = re.sub(r'[\s-]+', '_', token.strip().upper())
    if norm in ('REQUEST_CHANGES', 'CHANGES_REQUESTED', 'FAIL'):
        return 'FAIL'
    if norm in ('APPROVE', 'APPROVED', 'PASS'):
        return 'PASS'
    return 'NO_VERDICT'


def parse_verdict_from_text(text: str) -> tuple[str | None, str | None]:
    """Return `(verdict, highest_p_level)` from structured review text, or `(None, None)` if absent."""
    if not text:
        return None, None
    verdict: str | None = None
    header_matches = _VERDICT_HEADER_RE.findall(text)
    if header_matches:
        verdict = _classify_verdict_token(header_matches[-1])
    else:
        inline_matches = _VERDICT_INLINE_RE.findall(text)
        if inline_matches:
            verdict = _classify_verdict_token(inline_matches[-1])
        else:
            has_fail = bool(_VERDICT_FAIL_BARE_RE.search(text))
            has_pass = bool(_VERDICT_PASS_BARE_RE.search(text))
            if has_fail and not has_pass:
                verdict = 'FAIL'
            elif has_pass and not has_fail:
                verdict = 'PASS'
            elif _VERDICT_NONE_RE.search(text):
                verdict = 'NO_VERDICT'
    if verdict is None:
        return None, None

    if verdict != 'FAIL':
        return verdict, None

    p_levels = _P_LEVEL_RE.findall(text)
    highest_p = min(p_levels) if p_levels else None
    return verdict, highest_p


def _extract_round(title: str | None) -> int | None:
    if not title:
        return None
    m = _ROUND_WORD_RE.search(title)
    if m:
        return int(m.group(1))
    m2 = _ROUND_SHORT_RE.search(title)
    return int(m2.group(1)) if m2 else None


def _resolve_work_item_for_session(
    db: DB,
    session_id: int,
    repo: str | None,
    title: str | None,
    text: str,
) -> int | None:
    # 1. Explicit pr_link table (highest confidence)
    row = db.x(
        '''SELECT w.id
           FROM pr_link p
           JOIN work_item w ON w.pr_number = p.number
            AND (
              lower(coalesce(w.repo_key, w.repo)) = lower(p.repo)
              OR lower(coalesce(w.repo_key, w.repo)) LIKE '%/' || lower(p.repo)
              OR lower(p.repo) LIKE '%/' || lower(coalesce(w.repo_key, w.repo))
            )
           WHERE p.session_id = ?
           ORDER BY p.ts DESC LIMIT 1''',
        (session_id,),
    ).fetchone()
    if row is not None:
        return int(row[0])

    # 2. Fallback: PR number in title or verdict header + session repo
    pr_match = _PR_REF_RE.search(title or '') or _PR_REF_RE.search(text[:500])
    if not pr_match or not repo:
        return None
    pr_num = int(pr_match.group(1))
    rk = canonical_repo_key(repo)
    short = rk.rsplit('/', 1)[-1] if '/' in rk else rk
    row = db.x(
        '''SELECT id FROM work_item
           WHERE pr_number = ?
             AND (
               lower(coalesce(repo_key, repo)) = ?
               OR lower(coalesce(repo_key, repo)) = ?
               OR lower(coalesce(repo_key, repo)) LIKE '%/' || ?
             )
           ORDER BY id DESC LIMIT 1''',
        (pr_num, rk, short, short),
    ).fetchone()
    if row is not None:
        return int(row[0])
    return None


def ingest_session_verdicts(db: DB) -> dict:
    """Scan review/audit sessions in `db` and upsert structured AI verdicts into `verdict`."""
    sessions = db.x(
        '''SELECT r.session_id, r.source, r.model, r.repo,
                  coalesce(s.custom_title, s.ai_title) AS title,
                  r.started_at
           FROM v_canonical_run r
           JOIN session s ON s.id = r.session_id
           WHERE (
             lower(coalesce(s.custom_title, s.ai_title, '')) LIKE '%review%'
             OR lower(coalesce(s.custom_title, s.ai_title, '')) LIKE '%audit%'
             OR lower(coalesce(s.custom_title, s.ai_title, '')) LIKE '%verdict%'
             OR lower(coalesce(r.spawn_role, '')) = 'review'
           )
           ORDER BY coalesce(r.started_at, 0) ASC, r.session_id ASC'''
    ).fetchall()

    inspected = 0
    parsed = 0
    upserted = 0
    unlinked = 0
    by_verdict = {'PASS': 0, 'FAIL': 0, 'NO_VERDICT': 0}
    round_tracker: dict[tuple[int, str], int] = {}

    db.begin()
    try:
        for sid, source, model_name, repo, title, _started_at in sessions:
            inspected += 1
            blocks = db.x(
                '''SELECT b.text
                   FROM message m
                   JOIN content_block cb ON cb.message_id = m.id
                   JOIN blob b ON b.id = cb.blob_id
                   WHERE m.session_id = ? AND m.role = 'assistant' AND cb.type = 'text'
                   ORDER BY m.id DESC, cb.idx DESC
                   LIMIT 5''',
                (sid,),
            ).fetchall()
            joined = '\n'.join(row[0] for row in blocks if row[0])
            verdict_val, p_level = parse_verdict_from_text(joined)
            if verdict_val is None:
                continue
            parsed += 1
            wid = _resolve_work_item_for_session(db, int(sid), repo, title, joined)
            if wid is None:
                unlinked += 1
                continue
            reviewer_model = str(model_name or source or 'unknown-agent')
            explicit_round = _extract_round(title)
            pair = (wid, reviewer_model)
            next_round = round_tracker.get(pair, 0) + 1
            round_num = explicit_round if explicit_round is not None else next_round
            round_tracker[pair] = max(round_tracker.get(pair, 0), round_num)

            db.x(
                '''INSERT INTO verdict(work_item_id, reviewer_model, round, verdict, p_level)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(work_item_id, reviewer_model, round) DO UPDATE SET
                     verdict = excluded.verdict,
                     p_level = CASE WHEN excluded.verdict = 'FAIL'
                                    THEN coalesce(excluded.p_level, verdict.p_level)
                                    ELSE NULL END''',
                (wid, reviewer_model, round_num, verdict_val, p_level),
            )
            upserted += 1
            by_verdict[verdict_val] = by_verdict.get(verdict_val, 0) + 1
        db.x('COMMIT')
    except BaseException:
        db.x('ROLLBACK')
        raise

    return {
        'sessions_inspected': inspected,
        'verdicts_parsed': parsed,
        'verdicts_upserted': upserted,
        'unlinked_verdicts': unlinked,
        'by_verdict': by_verdict,
    }
