import datetime as dt
import math
import time
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

from jidoka.errors import StorageError, UsageError
from jidoka.telemetry.base import ms
from jidoka.workspace import IN_REPO_DIR, jidoka_home, resolve_workspace

STALE_CONTEXT_DAYS = 60
OPERATOR_CONTEXT_FILE = 'operator.md'
REPO_CONTEXT_FILE = 'context.md'

PRICE_BUCKET_ALIASES: dict[str, tuple[str, ...]] = {
    'input': ('input', 'in', 'p_in', 'uncached_in'),
    'cache_read': ('cache_read', 'cr', 'p_cr'),
    'cache_write_5m': ('cache_write_5m', 'cw5m', 'p_cw5m'),
    'cache_write_1h': ('cache_write_1h', 'cw1h', 'p_cw1h'),
    'output': ('output', 'out', 'p_out'),
}
ALL_PRICE_ALIASES = frozenset(alias for aliases in PRICE_BUCKET_ALIASES.values() for alias in aliases)
PRICING_META_KEYS = frozenset({'source_url', 'updated_at', 'tier', 'context_band', 'currency', 'notes'})
BILLING_MODES = frozenset({'api', 'subscription', 'unknown'})
BILLING_ENTRY_KEYS = frozenset({'mode', 'effective_from', 'weekly_usd', 'monthly_usd'})

REMOVED_CONFIG_KEYS: dict[str, str] = {
    'cost_weights': (
        'removed in jidoka v2: linear USD scalarization (usd_per_human_hour, usd_per_wall_hour, '
        'usd_per_weekly_quota_pct) distorts non-linear resources; keep physical resource vectors separate '
        'and use [budgets] caps or risk-tier policies instead'
    ),
    'models': (
        'removed in jidoka v2: unused [models.tiers] config was retired; configure active models in [billing] '
        'and [pricing] instead'
    ),
    'permissions': (
        'removed in jidoka v2: unused [permissions] config was retired; declare enforceable authority and '
        'hook controls in study design artifacts'
    ),
    'calibration': (
        'removed in jidoka v2: measured calibration parameters belong in provenance-tagged study artifacts, '
        'never in static config.toml'
    ),
}


def default_config() -> dict:
    return tomllib.loads(resources.files('jidoka').joinpath('config.default.toml').read_text())


def _nonneg_float(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise UsageError(f'{label} must be a non-negative finite number')
    return float(value)


def _validate_iso_date(value: object, label: str) -> None:
    if isinstance(value, (dt.datetime, dt.date)):
        return
    if isinstance(value, str) and value.strip():
        if ms(value.strip()) is not None:
            return
        try:
            dt.date.fromisoformat(value.strip())
            return
        except ValueError:
            pass
    raise UsageError(f'{label}: expected ISO date/timestamp, got {value!r}')


def validate_pricing(raw: object) -> None:
    if not raw:
        return
    if not isinstance(raw, dict):
        raise UsageError('pricing must be a table of model rate tables')
    for model, table in raw.items():
        if not isinstance(table, dict):
            raise UsageError(f'pricing.{model} must be a table')
        unknown = sorted(set(table) - ALL_PRICE_ALIASES)
        if unknown:
            raise UsageError(
                f'pricing.{model}: unknown key(s) {", ".join(unknown)} '
                '(store source_url/updated_at metadata under [pricing_meta.<model>])'
            )
        for key, val in table.items():
            if val is not None:
                _nonneg_float(val, f'pricing.{model}.{key}')


def validate_pricing_meta(raw: object) -> None:
    if not raw:
        return
    if not isinstance(raw, dict):
        raise UsageError('pricing_meta must be a table')
    for model, table in raw.items():
        if not isinstance(table, dict):
            raise UsageError(f'pricing_meta.{model} must be a table')
        unknown = sorted(set(table) - PRICING_META_KEYS)
        if unknown:
            raise UsageError(f'pricing_meta.{model}: unknown key(s) {", ".join(unknown)}')
        for key, val in table.items():
            if not isinstance(val, (str, dt.datetime, dt.date)):
                raise UsageError(f'pricing_meta.{model}.{key} must be a string or ISO date')


def validate_billing(raw: object) -> None:
    if not raw:
        return
    if not isinstance(raw, dict):
        raise UsageError('billing must be a table')
    unknown_top = sorted(set(raw) - {'sources', 'providers'})
    if unknown_top:
        raise UsageError(
            f'billing: unknown key(s) {", ".join(unknown_top)} (expected "sources" and/or "providers")'
        )
    for group_name in ('sources', 'providers'):
        group = raw.get(group_name)
        if group is None:
            continue
        if not isinstance(group, dict):
            raise UsageError(f'billing.{group_name} must be a table')
        for key, table in group.items():
            if not isinstance(table, dict):
                raise UsageError(f'billing.{group_name}.{key} must be a table')
            unknown = sorted(set(table) - BILLING_ENTRY_KEYS)
            if unknown:
                raise UsageError(f'billing.{group_name}.{key}: unknown key(s) {", ".join(unknown)}')
            mode = table.get('mode')
            if not isinstance(mode, str) or mode not in BILLING_MODES:
                raise UsageError(
                    f'billing.{group_name}.{key}.mode: expected one of {sorted(BILLING_MODES)}, got {mode!r}'
                )
            if table.get('effective_from') is not None:
                _validate_iso_date(table['effective_from'], f'billing.{group_name}.{key}.effective_from')
            if table.get('weekly_usd') is not None:
                _nonneg_float(table['weekly_usd'], f'billing.{group_name}.{key}.weekly_usd')
            if table.get('monthly_usd') is not None:
                _nonneg_float(table['monthly_usd'], f'billing.{group_name}.{key}.monthly_usd')


def validate_quota(raw: object) -> None:
    if not raw:
        return
    if not isinstance(raw, dict):
        raise UsageError('quota must be a table')
    allowed = ALL_PRICE_ALIASES | {'weekly_quota_pct_per_1m'}
    for model, table in raw.items():
        if not isinstance(table, dict):
            raise UsageError(f'quota.{model} must be a table')
        unknown = sorted(set(table) - allowed)
        if unknown:
            raise UsageError(f'quota.{model}: unknown key(s) {", ".join(unknown)}')
        has_flat = table.get('weekly_quota_pct_per_1m') is not None
        has_bucket = any(table.get(a) is not None for a in ALL_PRICE_ALIASES)
        if has_flat and has_bucket:
            raise UsageError(f'quota.{model}: specify either weekly_quota_pct_per_1m or per-bucket rates, not both')
        for key, val in table.items():
            if val is not None:
                _nonneg_float(val, f'quota.{model}.{key}')


def _merge(base: dict, override: dict, schema: dict, where: str, source: Path) -> dict:
    """Merge one layer; keys and types are checked against the shipped schema, and empty tables are open."""
    out = dict(base)
    for key, value in override.items():
        path = f'{where}.{key}' if where else key
        if not schema:
            existing = base.get(key)
            if isinstance(value, dict):
                if existing is not None and not isinstance(existing, dict):
                    raise UsageError(f'{source}: {path!r} cannot replace scalar with table')
                out[key] = _merge(existing or {}, value, {}, path, source)
            else:
                if isinstance(existing, dict):
                    raise UsageError(f'{source}: {path!r} cannot replace table with scalar')
                out[key] = value
            continue
        if key not in schema:
            if not where and key in REMOVED_CONFIG_KEYS:
                raise UsageError(f'{source}: config section [{key}] was {REMOVED_CONFIG_KEYS[key]}')
            raise UsageError(f'{source}: unknown config key {path!r}')
        expected = schema[key]
        if isinstance(expected, dict):
            if not isinstance(value, dict):
                raise UsageError(f'{source}: {path!r} must be a table')
            out[key] = _merge(base[key], value, expected, path, source)
        elif type(value) is not type(expected):
            raise UsageError(f'{source}: {path!r} must be {type(expected).__name__}, got {type(value).__name__}')
        elif isinstance(value, list) and not all(isinstance(v, str) for v in value):
            raise UsageError(f'{source}: {path!r} must be a list of strings')
        else:
            out[key] = value
    return out


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise UsageError(f'{path}: invalid TOML: {e}') from e


@dataclass(frozen=True)
class Config:
    values: dict
    sources: tuple[Path, ...]

    @property
    def telemetry(self) -> dict:
        return self.values['telemetry']

    @property
    def bot_markers(self) -> list[str]:
        return list(self.telemetry['bot_markers'])

    @property
    def t3_state_db(self) -> str | None:
        return self.telemetry['t3_state_db'] or None

    def extra_roots(self, source: str) -> list[str]:
        return list(self.telemetry['extra_roots'][source])

    @property
    def git_auto(self) -> bool:
        return bool(self.telemetry['git']['auto'])

    @property
    def git_lookback_days(self) -> int:
        return int(self.telemetry['git']['lookback_days'])

    @property
    def github_repos(self) -> list[str]:
        return list(self.telemetry['github']['repos'])

    @property
    def github_lookback_days(self) -> int:
        return int(self.telemetry['github']['lookback_days'])

    @property
    def github_overlap_days(self) -> int:
        return int(self.telemetry['github']['overlap_days'])

    @property
    def github_max_runs(self) -> int:
        return int(self.telemetry['github']['max_runs'])

    @property
    def boundary_files(self) -> list[str]:
        return list(self.telemetry['boundary']['files'])

    @property
    def books_dir(self) -> str | None:
        return self.values['references']['books_dir'] or None

    @property
    def books_text_cache(self) -> str | None:
        return self.values['references']['books_text_cache'] or None


def load_config(repo_root: Path | None) -> Config:
    schema = default_config()
    values = schema
    candidates = [jidoka_home() / 'config.toml']
    if repo_root is not None:
        candidates.append(repo_root / '.jidoka' / 'config.toml')
    applied = []
    for path in candidates:
        if path.is_file():
            values = _merge(values, _read(path), schema, '', path)
            applied.append(path)
    if values['operator']['away_gap_minutes'] < 0:
        raise UsageError('operator.away_gap_minutes must be >= 0')
    if values['telemetry']['git']['lookback_days'] < 0:
        raise UsageError('telemetry.git.lookback_days must be >= 0')
    if values['telemetry']['github']['lookback_days'] < 0:
        raise UsageError('telemetry.github.lookback_days must be >= 0')
    if values['telemetry']['github']['overlap_days'] < 0:
        raise UsageError('telemetry.github.overlap_days must be >= 0')
    if values['telemetry']['github']['max_runs'] < 1:
        raise UsageError('telemetry.github.max_runs must be >= 1')
    validate_pricing(values.get('pricing', {}))
    validate_pricing_meta(values.get('pricing_meta', {}))
    validate_billing(values.get('billing', {}))
    validate_quota(values.get('quota', {}))
    return Config(values, tuple(applied))


def context_locations(repo_root: Path | None) -> dict[str, object]:
    operator_path = jidoka_home() / OPERATOR_CONTEXT_FILE
    repo_paths: list[Path] = []
    if repo_root is not None:
        ws = resolve_workspace(repo_root)
        candidates = [ws.path / REPO_CONTEXT_FILE, repo_root / IN_REPO_DIR / REPO_CONTEXT_FILE]
        seen: set[Path] = set()
        for p in candidates:
            key = p.resolve(strict=False)
            if key not in seen:
                seen.add(key)
                repo_paths.append(p)
    return {'operator': str(operator_path), 'repo': [str(p) for p in repo_paths]}


def load_contexts(repo_root: Path | None, now: float | None = None,
                  stale_days: int = STALE_CONTEXT_DAYS) -> list[dict]:
    """Load qualitative operator/repo markdown context files with mtime-based staleness metadata."""
    now_ts = time.time() if now is None else now
    locs = context_locations(repo_root)
    targets: list[tuple[str, Path]] = [('operator', Path(locs['operator']))]
    targets.extend(('repo', Path(p)) for p in locs['repo'])
    entries: list[dict] = []
    for scope, path in targets:
        if not path.is_file():
            continue
        try:
            stat = path.stat()
            raw = path.read_bytes()
        except OSError as e:
            raise StorageError(f'cannot read context file {path}: {e}') from e
        try:
            content = raw.decode('utf-8')
        except UnicodeDecodeError as e:
            raise UsageError(f'{path}: invalid UTF-8: {e}') from e
        mtime = stat.st_mtime
        age_days = max(0, int((now_ts - mtime) // 86400))
        updated_at = datetime.fromtimestamp(mtime, tz=UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
        entries.append({
            'scope': scope,
            'path': str(path),
            'updated_at': updated_at,
            'age_days': age_days,
            'stale': age_days >= stale_days,
            'bytes': len(raw),
            'content': content,
        })
    return entries
