import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from jidoka.skill_validator import LINK_RE, REF_DEF_RE, Violation, _strip_fenced_code

ALLOWED_EVIDENCE_TAGS = frozenset({
    'measured',
    'derived',
    'cited',
    'observed-in-repo',
    'user-reported',
    'inferred',
    'hypothesis',
})

KNOWN_NONSTANDARD_TAGS = frozenset({
    'assumed',
    'assumed-range',
    'assumption',
    'observed',
    'observed-in-code',
    'observed-in-git',
    'estimated',
    'estimate',
    'calculated',
    'computed',
    'projected',
    'unverified',
    'unmeasured',
    'speculative',
    'anecdotal',
    'extrapolated',
    'modeled',
    'simulated',
    'calibrated',
    'benchmarked',
    'reported',
    'client-reported',
    'operator-reported',
    'proxy',
    'guess',
    'unknown-evidence',
    'measured-in-repo',
    'empirical',
    'theoretical',
})

# Matches plain or single-backticked bracket tokens like [measured: params.json] or `[derived]`
# without matching markdown links [text](url), path segments app/[id]/page.tsx, or array subscripts.
BRACKET_TOKEN_RE = re.compile(
    r'(?<![\w/\\])`?\[([a-z][a-z0-9-]*(?:\s*:\s*[^\]\n]+)?)\]`?(?![\w/\\(\[:])'
)
DISPLAY_MATH_RE = re.compile(r'\$\$.*?\$\$', re.S)
INLINE_MATH_RE = re.compile(r'(?<!\$)\$(?!\$)([^$\n]+?)\$(?!\$)')
ARTIFACT_PATH_RE = re.compile(
    r'(?<![A-Za-z0-9_./-])'
    r'((?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9]{0,7})'
    r'(?:[:#][^\s,;)\\]*)?'
)
TELEMETRY_REF_RE = re.compile(r'\bsessions\.db\b|\bjidoka\s+sql\b|\bv_canonical_[a-z0-9_]+\b')

MSA_WITNESS_KEYS = frozenset({
    'msa',
    'msa_gate',
    'msa_audit',
    'msa_audit_summary',
    'msa_check',
    'msa_result',
    'zero_item_gate',
})

POSITIVE_SCOPE_COUNT_KEYS = frozenset({
    'count',
    'n',
    'items',
    'rows',
    'row_count',
    'runs',
    'sessions',
    'total_runs',
    'total_canonical_runs',
    'matched_threads',
    'requested_threads',
    'runs_14d_all',
    'runs_14d_human',
    'session_count',
    'work_items',
})

GEAR_LINE_RE = re.compile(r'^\s*[-*]?\s*\*{0,2}\s*(?:gear|기어)\s*:?\s*\*{0,2}\s*:?\s*(.+)$', re.I)
EXCLUDED_TRACKS_RE = re.compile(
    r'(?:not\s+selected|unselected|excluded\s+tracks?|out\s+of\s+scope|미선택|제외\s*트랙|비선택|선택하지\s*않)',
    re.I,
)
ROUTING_HEADING_RE = re.compile(r'^#{1,6}\s+.*(?:routing|라우팅|트랙)', re.I)
DESIGN_OR_VALIDATE_RE = re.compile(r'\b(?:design|validate)\b', re.I)


@dataclass(frozen=True)
class StudyReport:
    study_dir: str
    inspected_files: list[str]
    gear: str
    uses_telemetry: bool
    tag_counts: dict[str, int]
    msa_witnesses: list[str]
    violations: list[Violation]

    def as_json(self) -> dict:
        return {
            'study_dir': self.study_dir,
            'inspected_files': self.inspected_files,
            'gear': self.gear,
            'uses_telemetry': self.uses_telemetry,
            'tag_counts': self.tag_counts,
            'msa_witnesses': self.msa_witnesses,
            'violations': [asdict(v) for v in self.violations],
        }


def _clean_markdown_for_tags(text: str) -> str:
    prose = _strip_fenced_code(text)
    prose = DISPLAY_MATH_RE.sub(' ', prose)
    prose = INLINE_MATH_RE.sub(' ', prose)
    prose = LINK_RE.sub(' ', prose)
    prose = REF_DEF_RE.sub(' ', prose)
    return prose


def _extract_artifact_paths(detail: str) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for part in re.split(r'->|→|,|;|\+', detail):
        cleaned = part.strip().strip('`')
        for m in ARTIFACT_PATH_RE.finditer(cleaned):
            candidate = m.group(1)
            if candidate not in seen:
                seen.add(candidate)
                paths.append(candidate)
    return paths


def _check_artifact_refs(study_root: Path, md_file: Path, tag: str, refs: list[str],
                         add) -> None:
    for rel in refs:
        resolved = (study_root / rel).resolve()
        if not resolved.is_relative_to(study_root):
            add(md_file, f'invalid-{tag}-ref', f'[{tag}: {rel}] points outside the study directory')
        elif not resolved.is_file():
            add(md_file, f'missing-{tag}-artifact', f'[{tag}: {rel}] artifact does not exist in study directory')
        elif resolved.stat().st_size == 0:
            add(md_file, f'empty-{tag}-artifact', f'[{tag}: {rel}] artifact file is empty')


def _is_explicit_fail_value(key: str, val: object) -> bool:
    lk = key.lower()
    if lk == 'zero_item_gate':
        if val is False or val == 0:
            return True
        if isinstance(val, str) and val.strip().lower().startswith('fail'):
            return True
    if lk in ('passed', 'ok') and val is False:
        return True
    if lk == 'status' and isinstance(val, str) and val.strip().lower().startswith('fail'):
        return True
    return False


POSITIVE_SCOPE_COUNT_SUFFIXES = (
    '_count',
    '_rows',
    '_runs',
    '_sessions',
    '_items',
    '_prs',
    '_threads',
    '_events',
)


def _is_number(val: object) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _find_explicit_failure(prefix: str, obj: dict) -> str | None:
    for k, v in obj.items():
        if _is_explicit_fail_value(k, v):
            return f'{prefix}.{k} indicates MSA failure ({v!r})'
        if isinstance(v, dict):
            nested = _find_explicit_failure(f'{prefix}.{k}', v)
            if nested:
                return nested
    return None


def _collect_scope_counts(obj: dict) -> list[float]:
    counts: list[float] = []
    for k, v in obj.items():
        lk = k.lower()
        is_count_key = lk in POSITIVE_SCOPE_COUNT_KEYS or lk.endswith(POSITIVE_SCOPE_COUNT_SUFFIXES)
        if is_count_key and _is_number(v):
            counts.append(float(v))
        elif is_count_key and isinstance(v, dict):
            for sub_v in v.values():
                if _is_number(sub_v):
                    counts.append(float(sub_v))
                elif isinstance(sub_v, dict):
                    counts.extend(_collect_scope_counts(sub_v))
        elif isinstance(v, dict):
            counts.extend(_collect_scope_counts(v))
    return counts


def _evaluate_msa_object(key: str, obj: object) -> tuple[bool, str | None]:
    """Return (passed, failure_reason) for a candidate MSA witness node (structural presence + positive count)."""
    if key.lower() == 'zero_item_gate' and not isinstance(obj, dict):
        if _is_explicit_fail_value(key, obj):
            return False, f'zero_item_gate failed ({obj!r})'
        if _is_number(obj) and obj > 0:
            return True, None
        return (
            False,
            f'zero_item_gate ({obj!r}) must be a positive count or an MSA object with a positive numeric scope count',
        )

    if not isinstance(obj, dict):
        return False, f'{key} is not a JSON object'
    if not obj:
        return False, f'{key} is an empty object'

    failure = _find_explicit_failure(key, obj)
    if failure:
        return False, failure

    scope_counts = _collect_scope_counts(obj)
    if not scope_counts:
        return False, f'{key} lacks a positive numeric in-scope count (zero-item gate not evidenced)'
    if all(c <= 0 for c in scope_counts):
        return False, f'{key} reports zero in-scope items'

    return True, None


def _inspect_json_msa_witness(json_path: Path) -> tuple[bool, list[str]]:
    """Inspect a study JSON file for MSA witness keys. Returns (has_passing_witness, failure_reasons)."""
    try:
        raw = json_path.read_text(encoding='utf-8')
        if not raw.strip():
            return False, []
        data = json.loads(raw)
    except (OSError, ValueError):
        return False, []

    if not isinstance(data, dict):
        return False, []

    passed = False
    failures: list[str] = []

    def walk(node: object) -> None:
        nonlocal passed
        if isinstance(node, dict):
            for k, v in node.items():
                if k.lower() in MSA_WITNESS_KEYS:
                    ok, reason = _evaluate_msa_object(k, v)
                    if ok:
                        passed = True
                    elif reason:
                        failures.append(reason)
                elif isinstance(v, dict):
                    walk(v)

    walk(data)
    return passed, failures


def _parse_charter_gear_and_tracks(charter_text: str) -> tuple[str, bool, bool]:
    """Return (gear, has_excluded_tracks, routes_design_or_validate)."""
    gear = 'unknown'
    gear_line_text = ''
    for line in charter_text.splitlines():
        m = GEAR_LINE_RE.match(line)
        if m:
            gear_line_text = m.group(1).strip()
            low = gear_line_text.lower()
            has_formal = 'formal' in low
            has_light = 'light' in low
            if has_formal and has_light:
                gear = 'hybrid'
            elif has_formal:
                gear = 'formal'
            elif has_light:
                gear = 'light'
            break

    has_excluded = bool(EXCLUDED_TRACKS_RE.search(charter_text))

    # Extract routing section lines (if a routing heading exists) to detect selected Design/Validate tracks
    lines = charter_text.splitlines()
    routing_lines: list[str] = []
    in_routing = False
    for line in lines:
        if ROUTING_HEADING_RE.match(line):
            in_routing = True
            continue
        if in_routing and re.match(r'^#{1,6}\s+', line):
            break
        if in_routing:
            routing_lines.append(line)

    candidate_lines = [gear_line_text] + (routing_lines if routing_lines else lines)
    selected_lines = [ln for ln in candidate_lines if not EXCLUDED_TRACKS_RE.search(ln)]
    routes_design_or_validate = any(DESIGN_OR_VALIDATE_RE.search(ln) for ln in selected_lines)
    return gear, has_excluded, routes_design_or_validate


def validate_study(study_dir: Path) -> StudyReport:
    root = study_dir.resolve()
    violations: list[Violation] = []

    def add(path: Path, rule: str, message: str) -> None:
        violations.append(Violation(str(path), rule, message))

    md_files = sorted(p for p in root.rglob('*.md') if p.is_file())
    inspected = [p.relative_to(root).as_posix() for p in md_files]
    tag_counts: dict[str, int] = {}

    for md_file in md_files:
        text = md_file.read_text(encoding='utf-8', errors='replace')
        cleaned = _clean_markdown_for_tags(text)
        for m in BRACKET_TOKEN_RE.finditer(cleaned):
            raw_token = m.group(1)
            head, sep, detail = raw_token.partition(':')
            tag = head.strip().lower()
            detail = detail.strip()
            if tag in ALLOWED_EVIDENCE_TAGS:
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
                if tag == 'measured':
                    refs = _extract_artifact_paths(detail) if sep else []
                    if not refs:
                        add(
                            md_file, 'ungrounded-measured',
                            f'[{raw_token}] requires an inline study artifact citation '
                            '(e.g. [measured: params.json] or [measured: script.py -> results.json])',
                        )
                    else:
                        _check_artifact_refs(root, md_file, 'measured', refs, add)
                elif tag == 'derived' and sep and detail:
                    refs = _extract_artifact_paths(detail)
                    if refs:
                        _check_artifact_refs(root, md_file, 'derived', refs, add)
                elif tag == 'cited' and (not sep or not detail):
                    add(
                        md_file, 'ungrounded-cited',
                        f'[{raw_token}] requires an inline textbook/literature citation '
                        '(e.g. [cited: Hopp & Spearman Ch.8 p.293])',
                    )
            elif tag in KNOWN_NONSTANDARD_TAGS:
                add(
                    md_file, 'unknown-evidence-tag',
                    f'[{raw_token}] is not in the closed evidence tag set {sorted(ALLOWED_EVIDENCE_TAGS)}',
                )

    uses_telemetry = False
    for p in sorted(root.rglob('*')):
        if p.is_file() and p.suffix in ('.md', '.py', '.sql'):
            if TELEMETRY_REF_RE.search(p.read_text(encoding='utf-8', errors='replace')):
                uses_telemetry = True
                break

    msa_witnesses: list[str] = []
    msa_failures: list[tuple[Path, str]] = []
    if uses_telemetry and tag_counts.get('measured', 0) > 0:
        for jp in sorted(root.rglob('*.json')):
            if not jp.is_file():
                continue
            ok, reasons = _inspect_json_msa_witness(jp)
            if ok:
                msa_witnesses.append(jp.relative_to(root).as_posix())
            for reason in reasons:
                msa_failures.append((jp, reason))
        if not msa_witnesses:
            if msa_failures:
                for jp, reason in msa_failures:
                    add(jp, 'failed-msa-witness', reason)
            else:
                add(
                    root, 'missing-msa-witness',
                    'study references telemetry with [measured] claims but has no passing MSA witness JSON '
                    '(expected a study *.json containing an msa / msa_gate / zero_item_gate object)',
                )

    gear = 'unknown'
    charter_path = root / 'charter.md'
    if charter_path.is_file():
        charter_text = charter_path.read_text(encoding='utf-8', errors='replace')
        gear, has_excluded, routes_design_or_validate = _parse_charter_gear_and_tracks(charter_text)
        if gear in ('formal', 'hybrid'):
            if not has_excluded:
                add(
                    charter_path, 'missing-excluded-tracks',
                    f'{gear} gear charter must record unselected/excluded tracks and reasons',
                )
            if routes_design_or_validate:
                assumptions_path = root / 'assumptions.md'
                if not assumptions_path.is_file() or assumptions_path.stat().st_size == 0:
                    add(
                        assumptions_path, 'missing-assumptions',
                        f'{gear} gear study routing to Design/Validate requires a non-empty assumptions.md',
                    )

    return StudyReport(
        study_dir=str(root),
        inspected_files=inspected,
        gear=gear,
        uses_telemetry=uses_telemetry,
        tag_counts=tag_counts,
        msa_witnesses=msa_witnesses,
        violations=violations,
    )
