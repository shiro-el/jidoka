from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import math
import os
import re
import select
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jidoka.errors import UsageError
from jidoka.telemetry.base import ms
from jidoka.telemetry.db import DB

QUOTA_SOURCES = ('claude', 'codex', 'agy')
SESSION_MINS = 5 * 60
WEEK_MINS = 7 * 24 * 60
MONTH_MINS = 30 * 24 * 60

_QUIET_RE = re.compile(r'^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$')
_PCT_RE = re.compile(r'([0-9]+(?:\.[0-9]+)?)\s*%')


def _clamp_pct(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 4)


def _slug(name: str) -> str:
    token = re.sub(r'[^a-z0-9]+', '_', name.strip().lower()).strip('_')
    return token or 'other'


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _iso_from_ms(ts_ms: int | None) -> str | None:
    if ts_ms is None:
        return None
    return dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.UTC).isoformat().replace('+00:00', 'Z')


@dataclass(frozen=True)
class QuotaWindow:
    captured_at_ms: int
    source: str
    scope: str
    window_id: str
    kind: str
    window_mins: int | None
    used_pct: float
    remaining_pct: float
    resets_at_ms: int | None = None
    plan_type: str | None = None
    reset_credits: int | None = None

    @property
    def pool_id(self) -> str:
        return f'{self.source}:{self.scope}'


@dataclass(frozen=True)
class QuotaProbeResult:
    captured_at_ms: int
    windows: list[QuotaWindow]
    errors: dict[str, str]


def parse_quiet_hours(quiet_hours: list[str] | tuple[str, ...]) -> list[tuple[int, int]]:
    """Parse ['HH:MM-HH:MM', ...] into non-overlapping minute-of-day half-open intervals [start, end)."""
    intervals: list[tuple[int, int]] = []
    for raw in quiet_hours:
        m = _QUIET_RE.match(raw)
        if not m:
            raise UsageError(f'invalid quiet_hours entry {raw!r}; expected "HH:MM-HH:MM"')
        sh, sm, eh, em = (int(g) for g in m.groups())
        if not (0 <= sh <= 24 and 0 <= sm < 60 and 0 <= eh <= 24 and 0 <= em < 60):
            raise UsageError(f'invalid quiet_hours time in {raw!r}')
        start = sh * 60 + sm
        end = eh * 60 + em
        if start > 1440 or end > 1440 or start == end:
            raise UsageError(f'invalid quiet_hours range {raw!r}')
        if start < end:
            intervals.append((start, end))
        else:
            intervals.append((start, 1440))
            if end > 0:
                intervals.append((0, end))
    if not intervals:
        return []
    intervals.sort()
    merged: list[tuple[int, int]] = [intervals[0]]
    for s, e in intervals[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _resolve_tz(tz_name: str | None) -> dt.tzinfo:
    if not tz_name:
        return dt.UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as e:
        raise UsageError(f'unknown operator.timezone {tz_name!r}') from e


def effective_hours_between(
    start_ms: int,
    end_ms: int,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
) -> float:
    """Return active hours in [start_ms, end_ms], excluding operator quiet_hours in operator timezone."""
    if end_ms <= start_ms:
        return 0.0
    if not quiet_hours:
        return (end_ms - start_ms) / 3_600_000.0
    merged = parse_quiet_hours(quiet_hours)
    if not merged:
        return (end_ms - start_ms) / 3_600_000.0

    tz = _resolve_tz(timezone)
    start_dt = dt.datetime.fromtimestamp(start_ms / 1000.0, tz=dt.UTC).astimezone(tz)
    end_dt = dt.datetime.fromtimestamp(end_ms / 1000.0, tz=dt.UTC).astimezone(tz)

    quiet_seconds = 0.0
    day = start_dt.date()
    end_day = end_dt.date()
    while day <= end_day:
        midnight = dt.datetime(day.year, day.month, day.day, tzinfo=tz)
        for s_min, e_min in merged:
            q_start = midnight + dt.timedelta(minutes=s_min)
            q_end = midnight + dt.timedelta(minutes=e_min)
            ov_start = max(start_dt, q_start)
            ov_end = min(end_dt, q_end)
            if ov_end > ov_start:
                quiet_seconds += (ov_end - ov_start).total_seconds()
        day += dt.timedelta(days=1)

    total_seconds = (end_dt - start_dt).total_seconds()
    return max(0.0, (total_seconds - quiet_seconds) / 3600.0)


def effective_hours_in_window(
    window_mins: int | None,
    ref_ms: int,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
) -> float:
    mins = window_mins if window_mins and window_mins > 0 else WEEK_MINS
    return effective_hours_between(ref_ms, ref_ms + mins * 60_000, timezone=timezone, quiet_hours=quiet_hours)


def parse_claude_usage(payload: dict, captured_at_ms: int) -> list[QuotaWindow]:
    """Parse Claude Code `get_usage` response payload into canonical QuotaWindow rows."""
    if not isinstance(payload, dict) or not payload.get('rate_limits_available'):
        return []
    rl = payload.get('rate_limits')
    if not isinstance(rl, dict):
        return []
    plan_type = payload.get('subscription_type') if isinstance(payload.get('subscription_type'), str) else None
    windows: list[QuotaWindow] = []

    standard = (
        ('five_hour', 'session', SESSION_MINS),
        ('seven_day', 'weekly', WEEK_MINS),
    )
    for wid, kind, wmins in standard:
        entry = rl.get(wid)
        if not isinstance(entry, dict):
            continue
        util = _finite_number(entry.get('utilization_precise'))
        if util is None:
            util = _finite_number(entry.get('utilization'))
        if util is None:
            continue
        used = _clamp_pct(util)
        resets_at = ms(entry.get('resets_at')) if isinstance(entry.get('resets_at'), str) else None
        windows.append(QuotaWindow(
            captured_at_ms=captured_at_ms,
            source='claude',
            scope='all',
            window_id=wid,
            kind=kind,
            window_mins=wmins,
            used_pct=used,
            remaining_pct=_clamp_pct(100.0 - used),
            resets_at_ms=resets_at if resets_at and resets_at > 0 else None,
            plan_type=plan_type,
        ))

    scoped_raw = rl.get('model_scoped')
    if isinstance(scoped_raw, list):
        for entry in scoped_raw:
            if not isinstance(entry, dict):
                continue
            name = entry.get('display_name')
            if not isinstance(name, str) or not name.strip():
                continue
            util = _finite_number(entry.get('utilization_precise'))
            if util is None:
                util = _finite_number(entry.get('utilization'))
            if util is None:
                continue
            scope = _slug(name)
            used = _clamp_pct(util)
            resets_at = ms(entry.get('resets_at')) if isinstance(entry.get('resets_at'), str) else None
            windows.append(QuotaWindow(
                captured_at_ms=captured_at_ms,
                source='claude',
                scope=scope,
                window_id=f'seven_day_{scope}',
                kind='weekly',
                window_mins=WEEK_MINS,
                used_pct=used,
                remaining_pct=_clamp_pct(100.0 - used),
                resets_at_ms=resets_at if resets_at and resets_at > 0 else None,
                plan_type=plan_type,
            ))

    return windows


def _codex_kind(mins: int) -> str:
    if mins >= MONTH_MINS:
        return 'monthly'
    if mins >= WEEK_MINS:
        return 'weekly'
    return 'session'


def parse_codex_rate_limits(payload: dict, captured_at_ms: int) -> list[QuotaWindow]:
    """Parse Codex `account/rateLimits/read` result into canonical QuotaWindow rows."""
    if not isinstance(payload, dict):
        return []
    by_id = payload.get('rateLimitsByLimitId')
    snap = by_id.get('codex') if isinstance(by_id, dict) and isinstance(by_id.get('codex'), dict) else None
    if snap is None:
        snap = payload.get('rateLimits') if isinstance(payload.get('rateLimits'), dict) else payload
    if not isinstance(snap, dict):
        return []

    limit_id = snap.get('limitId')
    if isinstance(limit_id, str) and limit_id and limit_id != 'codex':
        return []

    plan_type = snap.get('planType') if isinstance(snap.get('planType'), str) else None
    reset_credits: int | None = None
    rc = payload.get('rateLimitResetCredits')
    avail = rc.get('availableCount') if isinstance(rc, dict) else None
    if isinstance(avail, int) and not isinstance(avail, bool):
        reset_credits = max(0, avail)

    is_monthly = plan_type in ('free', 'go')
    positions = (
        ('primary', snap.get('primary'), MONTH_MINS if is_monthly else SESSION_MINS),
        ('secondary', snap.get('secondary'), WEEK_MINS),
    )
    windows: list[QuotaWindow] = []
    for wid, win, fallback_mins in positions:
        if not isinstance(win, dict):
            continue
        used_raw = _finite_number(win.get('usedPercent'))
        if used_raw is None:
            continue
        wmins_raw = _finite_number(win.get('windowDurationMins'))
        wmins = int(wmins_raw) if wmins_raw is not None and wmins_raw > 0 else fallback_mins
        resets_sec = _finite_number(win.get('resetsAt'))
        resets_ms = int(resets_sec * 1000) if resets_sec is not None and resets_sec > 0 else None
        used = _clamp_pct(used_raw)
        windows.append(QuotaWindow(
            captured_at_ms=captured_at_ms,
            source='codex',
            scope='all',
            window_id=wid,
            kind=_codex_kind(wmins),
            window_mins=wmins,
            used_pct=used,
            remaining_pct=_clamp_pct(100.0 - used),
            resets_at_ms=resets_ms,
            plan_type=plan_type,
            reset_credits=reset_credits,
        ))

    indiv = snap.get('individualLimit')
    if isinstance(indiv, dict):
        rem_raw = _finite_number(indiv.get('remainingPercent'))
        if rem_raw is not None:
            rem = _clamp_pct(rem_raw)
            resets_sec = _finite_number(indiv.get('resetsAt'))
            resets_ms = int(resets_sec * 1000) if resets_sec is not None and resets_sec > 0 else None
            windows.append(QuotaWindow(
                captured_at_ms=captured_at_ms,
                source='codex',
                scope='all',
                window_id='individual',
                kind='monthly',
                window_mins=MONTH_MINS,
                used_pct=_clamp_pct(100.0 - rem),
                remaining_pct=rem,
                resets_at_ms=resets_ms,
                plan_type=plan_type,
                reset_credits=reset_credits,
            ))

    return windows


def _agy_scope(group: str) -> str:
    low = group.strip().lower()
    if 'gemini' in low:
        return 'gemini'
    if 'claude' in low and 'gpt' in low:
        return 'claude_gpt'
    return _slug(group)


def parse_agy_usage(stdout: str, captured_at_ms: int) -> list[QuotaWindow]:
    """Parse `agy -p "/usage"` TSV output into canonical QuotaWindow rows."""
    windows: list[QuotaWindow] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or '\t' not in line:
            continue
        parts = [p.strip() for p in line.split('\t')]
        if len(parts) < 3:
            continue
        group, label, pct_text = parts[0], parts[1], parts[2]
        reset_text = parts[3] if len(parts) >= 4 else ''
        m = _PCT_RE.search(pct_text)
        if not m:
            continue
        pct = _clamp_pct(float(m.group(1)))
        scope = _agy_scope(group)
        low_label = label.lower()
        if 'weekly' in low_label or '7d' in low_label or 'seven' in low_label:
            kind, wmins, suffix = 'weekly', WEEK_MINS, 'weekly'
        elif 'five hour' in low_label or '5h' in low_label or 'session' in low_label:
            kind, wmins, suffix = 'session', SESSION_MINS, '5h'
        elif 'monthly' in low_label:
            kind, wmins, suffix = 'monthly', MONTH_MINS, 'monthly'
        else:
            kind, wmins, suffix = 'other', None, _slug(label)

        if 'remaining' in low_label:
            rem = pct
            used = _clamp_pct(100.0 - rem)
        else:
            used = pct
            rem = _clamp_pct(100.0 - used)

        resets_ms = ms(reset_text) if reset_text else None
        if resets_ms is not None and resets_ms <= 0:
            resets_ms = None

        windows.append(QuotaWindow(
            captured_at_ms=captured_at_ms,
            source='agy',
            scope=scope,
            window_id=f'{scope}_{suffix}',
            kind=kind,
            window_mins=wmins,
            used_pct=used,
            remaining_pct=rem,
            resets_at_ms=resets_ms,
        ))
    return windows


def _readline_timeout(stream, deadline: float) -> str | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    ready, _, _ = select.select([stream], [], [], remaining)
    if not ready:
        return None
    line = stream.readline()
    return line if line else None


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


def _has_claude_managed_mcp() -> bool:
    for candidate in (
        Path('/etc/claude-code/managed-mcp.json'),
        Path('/Library/Application Support/ClaudeCode/managed-mcp.json'),
    ):
        if candidate.exists():
            return True
    return False


def probe_claude(timeout_s: float = 15.0, captured_at_ms: int | None = None) -> list[QuotaWindow]:
    binary = shutil.which('claude')
    if not binary:
        raise RuntimeError('claude CLI not found on PATH')
    now_ms = captured_at_ms if captured_at_ms is not None else int(time.time() * 1000)
    env = os.environ.copy()
    env['ENABLE_CLAUDEAI_MCP_SERVERS'] = 'false'
    env['CLAUDE_CODE_AUTO_CONNECT_IDE'] = '0'
    env['CLAUDE_CODE_IDE_SKIP_AUTO_INSTALL'] = '1'
    env.pop('FORCE_CODE_TERMINAL', None)

    cmd = [
        binary,
        '--print',
        '--verbose',
        '--no-session-persistence',
        '--input-format', 'stream-json',
        '--output-format', 'stream-json',
        '--settings', json.dumps({'disableAllHooks': True}),
    ]
    if not _has_claude_managed_mcp():
        cmd.extend(['--strict-mcp-config', '--mcp-config', json.dumps({'mcpServers': {}})])

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    deadline = time.monotonic() + timeout_s
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({
            'type': 'control_request',
            'request_id': 'jidoka-init',
            'request': {'subtype': 'initialize'},
        }) + '\n')
        proc.stdin.flush()

        inited = False
        while time.monotonic() < deadline:
            line = _readline_timeout(proc.stdout, deadline)
            if line is None:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get('type') == 'control_response' and msg.get('response', {}).get('request_id') == 'jidoka-init':
                inited = True
                break
        if not inited:
            raise RuntimeError('claude CLI timed out before initialize response')

        proc.stdin.write(json.dumps({
            'type': 'control_request',
            'request_id': 'jidoka-usage',
            'request': {'subtype': 'get_usage', 'skip_behaviors': True},
        }) + '\n')
        proc.stdin.flush()

        while time.monotonic() < deadline:
            line = _readline_timeout(proc.stdout, deadline)
            if line is None:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            resp = msg.get('response') if isinstance(msg, dict) else None
            is_usage_resp = (
                msg.get('type') == 'control_response'
                and isinstance(resp, dict)
                and resp.get('request_id') == 'jidoka-usage'
            )
            if is_usage_resp:
                if resp.get('subtype') != 'success':
                    raise RuntimeError(f'claude get_usage failed: {resp.get("error") or resp}')
                return parse_claude_usage(resp.get('response') or {}, now_ms)
        raise RuntimeError('claude CLI timed out waiting for get_usage response')
    finally:
        _terminate_proc(proc)


def probe_codex(timeout_s: float = 15.0, captured_at_ms: int | None = None) -> list[QuotaWindow]:
    binary = shutil.which('codex')
    if not binary:
        raise RuntimeError('codex CLI not found on PATH')
    now_ms = captured_at_ms if captured_at_ms is not None else int(time.time() * 1000)
    proc = subprocess.Popen(
        [binary, 'app-server'],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + timeout_s
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps({
            'jsonrpc': '2.0',
            'id': 1,
            'method': 'initialize',
            'params': {'clientInfo': {'name': 'jidoka', 'version': '0.2.0'}},
        }) + '\n')
        proc.stdin.flush()

        inited = False
        while time.monotonic() < deadline:
            line = _readline_timeout(proc.stdout, deadline)
            if line is None:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get('id') == 1:
                if 'error' in msg:
                    raise RuntimeError(f'codex initialize failed: {msg["error"]}')
                inited = True
                break
        if not inited:
            raise RuntimeError('codex app-server timed out during initialize')

        proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'method': 'initialized', 'params': {}}) + '\n')
        proc.stdin.write(json.dumps({
            'jsonrpc': '2.0',
            'id': 2,
            'method': 'account/rateLimits/read',
            'params': None,
        }) + '\n')
        proc.stdin.flush()

        while time.monotonic() < deadline:
            line = _readline_timeout(proc.stdout, deadline)
            if line is None:
                break
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if msg.get('id') == 2:
                if 'error' in msg:
                    raise RuntimeError(f'codex rateLimits failed: {msg["error"]}')
                return parse_codex_rate_limits(msg.get('result') or {}, now_ms)
        raise RuntimeError('codex app-server timed out waiting for account/rateLimits/read')
    finally:
        _terminate_proc(proc)


def probe_agy(timeout_s: float = 20.0, captured_at_ms: int | None = None) -> list[QuotaWindow]:
    binary = shutil.which('agy')
    if not binary:
        raise RuntimeError('agy CLI not found on PATH')
    now_ms = captured_at_ms if captured_at_ms is not None else int(time.time() * 1000)
    try:
        proc = subprocess.run(
            [binary, '-p', '/usage'],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f'agy /usage timed out after {timeout_s}s') from e
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip().splitlines()[:3]
        raise RuntimeError(f'agy /usage exited {proc.returncode}: {"; ".join(detail)}')
    return parse_agy_usage(proc.stdout, now_ms)


_PROBES = {
    'claude': probe_claude,
    'codex': probe_codex,
    'agy': probe_agy,
}


def probe_all(
    sources: list[str] | tuple[str, ...] | None = None,
    timeout_s: float = 15.0,
    captured_at_ms: int | None = None,
) -> QuotaProbeResult:
    selected = list(dict.fromkeys(sources or QUOTA_SOURCES))
    invalid = [s for s in selected if s not in _PROBES]
    if invalid:
        raise UsageError(f'unknown quota source(s): {", ".join(invalid)} (expected one of {", ".join(QUOTA_SOURCES)})')
    now_ms = captured_at_ms if captured_at_ms is not None else int(time.time() * 1000)
    windows: list[QuotaWindow] = []
    errors: dict[str, str] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(selected))) as pool:
        futs = {pool.submit(_PROBES[src], timeout_s, now_ms): src for src in selected}
        for fut, src in futs.items():
            try:
                windows.extend(fut.result())
            except Exception as e:
                errors[src] = str(e)

    windows.sort(key=lambda w: (w.source, w.scope, w.window_id))
    return QuotaProbeResult(captured_at_ms=now_ms, windows=windows, errors=errors)


def store_quota_snapshots(db: DB, windows: list[QuotaWindow]) -> int:
    if not windows:
        return 0
    stored = 0
    db.begin()
    try:
        for w in windows:
            row_id = db.ins('quota_snapshot', {
                'captured_at_ms': w.captured_at_ms,
                'source': w.source,
                'scope': w.scope,
                'window_id': w.window_id,
                'kind': w.kind,
                'window_mins': w.window_mins,
                'used_pct': w.used_pct,
                'remaining_pct': w.remaining_pct,
                'resets_at_ms': w.resets_at_ms,
                'plan_type': w.plan_type,
                'reset_credits': w.reset_credits,
            }, mode='INSERT OR REPLACE')
            if row_id is not None:
                stored += 1
        db.set_meta('last_sync:quota', str(max(w.captured_at_ms for w in windows)))
    except BaseException:
        db.c.execute('ROLLBACK')
        raise
    db.c.execute('COMMIT')
    return stored


def read_latest_quota(
    conn: sqlite3.Connection,
    sources: list[str] | tuple[str, ...] | None = None,
) -> list[QuotaWindow]:
    where = ''
    args: tuple[object, ...] = ()
    if sources:
        placeholders = ','.join('?' * len(sources))
        where = f' WHERE source IN ({placeholders})'
        args = tuple(sources)
    rows = conn.execute(
        f'SELECT captured_at_ms, source, scope, window_id, kind, window_mins, '
        f'used_pct, remaining_pct, resets_at_ms, plan_type, reset_credits '
        f'FROM v_canonical_quota_latest{where} '
        f'ORDER BY source, scope, window_id',
        args,
    ).fetchall()
    return [
        QuotaWindow(
            captured_at_ms=int(r[0]),
            source=str(r[1]),
            scope=str(r[2]),
            window_id=str(r[3]),
            kind=str(r[4]),
            window_mins=int(r[5]) if r[5] is not None else None,
            used_pct=float(r[6]),
            remaining_pct=float(r[7]),
            resets_at_ms=int(r[8]) if r[8] is not None else None,
            plan_type=str(r[9]) if r[9] is not None else None,
            reset_credits=int(r[10]) if r[10] is not None else None,
        )
        for r in rows
    ]


def window_to_json(
    w: QuotaWindow,
    now_ms: int | None = None,
    timezone: str | None = None,
    quiet_hours: list[str] | tuple[str, ...] = (),
) -> dict:
    ref_ms = now_ms if now_ms is not None else w.captured_at_ms
    if w.resets_at_ms is not None and w.resets_at_ms > ref_ms:
        wall_h = round((w.resets_at_ms - ref_ms) / 3_600_000.0, 3)
        eff_h = round(effective_hours_between(ref_ms, w.resets_at_ms, timezone=timezone, quiet_hours=quiet_hours), 3)
    elif w.resets_at_ms is None:
        wall_h = round((w.window_mins or WEEK_MINS) / 60.0, 3)
        eff_h = round(effective_hours_in_window(w.window_mins, ref_ms, timezone=timezone, quiet_hours=quiet_hours), 3)
    else:
        wall_h = 0.0
        eff_h = 0.0

    headroom_per_eff_h = round(w.remaining_pct / eff_h, 4) if eff_h > 0 else None
    cycle_eff_h = effective_hours_in_window(w.window_mins, ref_ms, timezone=timezone, quiet_hours=quiet_hours)
    eff_hours_per_day = cycle_eff_h / max(((w.window_mins or WEEK_MINS) / 1440.0), 1e-6)
    headroom_per_day = round(headroom_per_eff_h * eff_hours_per_day, 3) if headroom_per_eff_h is not None else None

    return {
        'pool_id': w.pool_id,
        'source': w.source,
        'scope': w.scope,
        'window_id': w.window_id,
        'kind': w.kind,
        'window_mins': w.window_mins,
        'used_pct': w.used_pct,
        'remaining_pct': w.remaining_pct,
        'captured_at_ms': w.captured_at_ms,
        'captured_at': _iso_from_ms(w.captured_at_ms),
        'resets_at_ms': w.resets_at_ms,
        'resets_at': _iso_from_ms(w.resets_at_ms),
        'plan_type': w.plan_type,
        'reset_credits': w.reset_credits,
        'wall_hours_left': wall_h,
        'effective_hours_left': eff_h,
        'headroom_pct_per_effective_hour': headroom_per_eff_h,
        'headroom_pct_per_active_day': headroom_per_day,
    }
