import json
from pathlib import Path

import pytest

from jidoka.errors import ExitCode
from jidoka.study_validator import validate_study


def _write_study(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding='utf-8')
    return root


def _valid_formal_telemetry_study(root: Path) -> Path:
    return _write_study(root, {
        'charter.md': (
            '# Study Charter: Throughput Model\n\n'
            '- **Gear:** Formal\n\n'
            '## 8. Routing Plan\n'
            '- **Selected tracks:** Diagnose, Design\n'
            '- **Not selected (and why):** Monitor (no longitudinal drift question yet).\n'
        ),
        'assumptions.md': (
            '# Assumptions\n\n'
            '- `Unconditional`: Quota windows reset every 7d [measured: params.json].\n'
            '- `Conditional-on-H`: Away gap stays 30m [user-reported].\n'
        ),
        '01_extract.py': 'import sqlite3\n# queries v_canonical_run from sessions.db\n',
        'params.json': json.dumps({
            'msa': {'zero_item_gate': 'PASS', 'sessions': 120, 'bot_runs': 0},
            'mean_ct_min': 23.5,
        }),
        'results.json': json.dumps({'th_eff': 176.1}),
        'report.md': (
            '# Report\n\n'
            '- Mean CT is 23.5m [measured: 01_extract.py -> params.json].\n'
            '- Shadow price is +1.91 [derived: results.json] and steady-state bound [derived].\n'
            '- VUT applicability condition [cited: Hopp & Spearman Ch.8 p.293].\n'
            '- Sample stats [n: 30], [p90: 12m], [tier: f1] are normal bracket prose, not evidence tags.\n'
            '- Hook config in `src/app.py:12` [observed-in-repo: src/app.py:12].\n'
            '- Operator target [user-reported], mechanism [inferred], falsifiable claim [hypothesis].\n'
            '- Math $E[W_vac] = 73.5$, Next.js route `app/boxes/[boxId]/page.tsx`, '
            'TOML `[billing]`, finding [P0-1], gate [pending / approved YYYY-MM-DD].\n'
            '```python\n'
            '# [measured] inside code block is ignored\n'
            'x = arr[assumed]\n'
            '```\n'
        ),
    })


def test_valid_formal_telemetry_study_passes(tmp_path, cli):
    """Catches false positives on a conforming Formal telemetry study with prose/code brackets."""
    study = _valid_formal_telemetry_study(tmp_path / '2026-12-04-valid')
    res = cli.ok('validate-study', study).json
    assert res['violations'] == []
    assert res['gear'] == 'formal'
    assert res['uses_telemetry'] is True
    assert res['msa_witnesses'] == ['params.json']
    assert res['tag_counts']['measured'] == 2
    assert res['tag_counts']['derived'] == 2
    assert res['tag_counts']['cited'] == 1


def test_light_gear_non_telemetry_study_does_not_require_assumptions_or_msa(tmp_path, cli):
    """Catches over-constraining Light Gear or non-telemetry studies with Formal/MSA requirements."""
    study = _write_study(tmp_path / '2026-12-04-light', {
        'charter.md': '# Charter\n- **Gear:** Light\n',
        'bench.json': '{"latency_ms": 42}\n',
        'report.md': 'Local benchmark took 42ms `[measured: bench.json]` and scales linearly `[derived]`.\n',
    })
    res = cli.ok('validate-study', study).json
    assert res['violations'] == []
    assert res['gear'] == 'light'
    assert res['uses_telemetry'] is False


@pytest.mark.parametrize('expected_rule, files', [
    (
        'ungrounded-measured',
        {
            'report.md': 'Observed throughput dropped 45% `[measured]`.\n',
        },
    ),
    (
        'missing-measured-artifact',
        {
            'report.md': 'Observed throughput dropped 45% [measured: missing.json].\n',
        },
    ),
    (
        'empty-measured-artifact',
        {
            'empty.json': '',
            'report.md': 'Observed throughput dropped 45% [measured: empty.json].\n',
        },
    ),
    (
        'invalid-measured-ref',
        {
            'report.md': 'Escaping ref [measured: ../secret.json].\n',
        },
    ),
    (
        'missing-derived-artifact',
        {
            'report.md': 'Computed bound [derived: ghost_results.json].\n',
        },
    ),
    (
        'ungrounded-cited',
        {
            'report.md': 'Kingman VUT bound holds `[cited]`.\n',
        },
    ),
    (
        'unknown-evidence-tag',
        {
            'report.md': 'Parameter range is 0.2-0.4 `[assumed-range]` and `[observed]`.\n',
        },
    ),
    (
        'unknown-evidence-tag',
        {
            'report.md': 'Wait time [estimated: 12m].\n',
        },
    ),
    (
        'missing-msa-witness',
        {
            '01_query.py': 'sql = "SELECT * FROM v_canonical_run"\n',
            'data.json': '{"rows": 42}\n',
            'report.md': 'Query found 42 runs [measured: data.json].\n',
        },
    ),
    (
        'failed-msa-witness',
        {
            '01_query.py': '# queries sessions.db\n',
            'data.json': json.dumps({'msa': {'note': 'looked fine'}}),
            'report.md': 'Query found 42 runs [measured: data.json].\n',
        },
    ),
    (
        'failed-msa-witness',
        {
            '01_query.py': '# queries sessions.db\n',
            'data.json': json.dumps({'zero_item_gate': 'PASS'}),
            'report.md': 'Query found 42 runs [measured: data.json].\n',
        },
    ),
    (
        'failed-msa-witness',
        {
            '01_query.py': '# queries sessions.db\n',
            'data.json': json.dumps({'msa': {'zero_item_gate': 'FAIL', 'sessions': 0}}),
            'report.md': 'Query found 0 runs [measured: data.json].\n',
        },
    ),
    (
        'failed-msa-witness',
        {
            '01_query.py': '# uses jidoka sql\n',
            'data.json': json.dumps({'msa': {'sessions': 0, 'bot_runs': 0}}),
            'report.md': 'Query found 0 runs [measured: data.json].\n',
        },
    ),
    (
        'missing-assumptions',
        {
            'charter.md': (
                '# Charter\n- **Gear:** Light-to-Formal Hybrid\n'
                '## Routing\n- Selected: Diagnose, Design\n- Not selected: Validate\n'
            ),
            'report.md': 'Summary [inferred].\n',
        },
    ),
    (
        'missing-excluded-tracks',
        {
            'charter.md': '# Charter\n- **Gear:** Formal\n## Routing\n- Selected: Diagnose\n',
            'report.md': 'Summary [inferred].\n',
        },
    ),
])
def test_study_violations_fail_closed(tmp_path, cli, expected_rule, files):
    """Catches each historical study defect (bare [measured], rogue tags, missing/zero MSA, Formal gaps) passing."""
    study = _write_study(tmp_path / 'study', files)
    r = cli.run('validate-study', study)
    assert r.code == ExitCode.LINT
    rules = {v['rule'] for v in r.json['violations']}
    assert expected_rule in rules


def test_nested_numeric_msa_counts_pass(tmp_path, cli):
    """Catches nested positive scope counts (e.g. netdata_chart_rows) being rejected by the stricter MSA check."""
    study = _write_study(tmp_path / '2026-12-06-nested', {
        '01_query.py': '# queries v_canonical_run from sessions.db\n',
        'audit.json': json.dumps({
            'msa_gate': {'passed': True, 'netdata_chart_rows': {'system.cpu': 300}},
        }),
        'report.md': 'Host CPU sampled [measured: audit.json] with [n: 300].\n',
    })
    res = cli.ok('validate-study', study).json
    assert res['violations'] == []
    assert res['msa_witnesses'] == ['audit.json']


def test_empty_or_missing_study_dir_fails_closed(tmp_path, cli):
    """Catches an empty or missing study directory producing a false-green validation."""
    empty_study = _write_study(tmp_path / 'empty', {'params.json': '{"msa": {"sessions": 10}}\n'})
    r_empty = cli.run('validate-study', empty_study)
    assert r_empty.code == ExitCode.GATE
    assert r_empty.json['inspected_files'] == []

    r_missing = cli.run('validate-study', tmp_path / 'does-not-exist')
    assert r_missing.code == ExitCode.USAGE

    report = validate_study(empty_study)
    assert report.inspected_files == []
