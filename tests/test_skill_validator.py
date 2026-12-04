import json

import pytest
from support.skills import assert_skill_contract, make_skill, violations

from jidoka.errors import ExitCode
from jidoka.skill_validator import MAX_SKILL_BYTES, validate

OPENAI_YAML = """\
interface:
  display_name: "IE Audit"
  short_description: "Audit multi-agent delivery runs"
  brand_color: "#3B82F6"
  default_prompt: "Use $ie-audit to audit this run."

dependencies:
  tools:
    - type: "mcp"
      value: "github"
      description: "GitHub MCP server"
      url: "https://api.githubcopilot.com/mcp/"

policy:
  allow_implicit_invocation: true
"""
PROSE = ('Compare cost per run and/or latency against the operator price table. Skip step 3/4 when the '
         'reviewer tier is unset. See [the method][m].\n\n[m]: references/method.md\n')


def valid_skill(root):
    return make_skill(root, 'ie-audit', body='Load [the method](references/method.md) when auditing.\n' + PROSE,
                      extra_frontmatter='metadata:\n  version: "1"\n',
                      files={'references/method.md': 'Step one.\n', 'agents/openai.yaml': OPENAI_YAML})


def test_valid_skill_passes(tmp_path, cli):
    """Catches the validator rejecting a conforming skill, which would make every downstream check red."""
    valid_skill(tmp_path / 'skills')
    (tmp_path / '.claude-plugin').mkdir()
    (tmp_path / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': 'jidoka', 'skills': 'skills'}))
    assert_skill_contract(tmp_path)
    assert cli.ok('validate-skills', tmp_path).json['inspected'] == 1


@pytest.mark.parametrize('rule, build', [
    ('name', lambda r: make_skill(r, 'IE-audit')),
    ('name-directory', lambda r: make_skill(r, 'ie-audit', name='ie-watch')),
    ('size', lambda r: make_skill(r, 'big', body='x' * MAX_SKILL_BYTES)),
    ('frontmatter-field', lambda r: make_skill(r, 'ie-audit', extra_frontmatter='model: fast\n')),
    ('reference', lambda r: make_skill(r, 'ie-audit', body='See [m](references/missing.md).\n')),
    ('reference-depth', lambda r: make_skill(r, 'ie-audit', body='See [a](a.md).\n',
                                             files={'a.md': 'Then [b](b.md).\n', 'b.md': 'b\n'})),
    ('absolute-path', lambda r: make_skill(r, 'ie-audit', body='Read /home/alice/sessions.db first.\n')),
    ('hardcoded-model', lambda r: make_skill(r, 'ie-audit', body='Use claude-opus-4-1 for review.\n')),
    ('hardcoded-price', lambda r: make_skill(r, 'ie-audit', body='Output costs $15 per MTok.\n')),
    ('codex-manifest', lambda r: make_skill(r, 'ie-audit', files={'agents/openai.yaml': 'interface:\n  x: y\n'})),
    ('codex-manifest', lambda r: make_skill(r, 'ie-audit', files={
        'agents/openai.yaml': 'interface:\n  display_name: "unclosed\n'})),
    ('reference', lambda r: make_skill(r, 'ie-audit', body='See [m][ref].\n\n[ref]: references/missing.md\n')),
    ('reference-depth', lambda r: make_skill(r, 'ie-audit', body='See [a](a.md).\n',
                                             files={'a.md': 'Then [b][b].\n\n[b]: b.md\n', 'b.md': 'b\n'})),
    ('absolute-path', lambda r: make_skill(r, 'ie-audit', body='Run /opt/jidoka/bin/x.\n')),
    ('hardcoded-model', lambda r: make_skill(r, 'ie-audit', body='Route review to o3.\n')),
    ('hardcoded-model', lambda r: make_skill(r, 'ie-audit', body='Prefer gpt-5 here.\n')),
    ('hardcoded-model', lambda r: make_skill(r, 'ie-audit', body='Use claude-opus.\n')),
    ('hardcoded-price', lambda r: make_skill(r, 'ie-audit', body='Input is USD 15 per million.\n')),
    ('hardcoded-price', lambda r: make_skill(r, 'ie-audit', body='Input is $15/M.\n')),
])
def test_contract_violation_is_reported(tmp_path, rule, build):
    """Catches each Agent Skills rule silently passing, as the uppercase IE-audit name once did."""
    build(tmp_path)
    assert rule in violations(tmp_path)


def test_violations_exit_4(tmp_path, cli):
    """Catches CI treating a contract violation, including malformed YAML, as success."""
    make_skill(tmp_path, 'IE-audit')
    make_skill(tmp_path, 'ie-watch', files={'agents/openai.yaml': 'interface:\n  display_name: "unclosed\n'})
    r = cli.run('validate-skills', tmp_path)
    assert r.code == ExitCode.LINT
    assert {v['rule'] for v in r.json['violations']} == {'name', 'codex-manifest'}


def test_zero_skill_scan_fails(tmp_path, cli):
    """Catches a wrong path or empty glob producing a green validation run."""
    (tmp_path / 'skills').mkdir()
    assert validate([tmp_path]).inspected == 0
    with pytest.raises(AssertionError, match='zero skills'):
        assert_skill_contract(tmp_path)
    r = cli.run('validate-skills', tmp_path)
    assert r.code == ExitCode.GATE
    assert r.json['inspected'] == 0


def test_bad_plugin_manifest_is_reported(tmp_path):
    """Catches a broken .claude-plugin/plugin.json shipping while the skills themselves pass."""
    valid_skill(tmp_path / 'skills')
    (tmp_path / '.claude-plugin').mkdir()
    (tmp_path / '.claude-plugin' / 'plugin.json').write_text('{"name": "Jidoka", "skills": "nope"}')
    assert violations(tmp_path) == {'plugin-manifest'}


def test_openai_yaml_inline_comments_quotes_and_tool_names(tmp_path):
    """Catches YAML inline comments failing, bad single quotes passing, or gemini-cli triggering model bans."""
    skill = make_skill(
        tmp_path / 'skills', 'ie-audit',
        body='Body.\n',
        files={
            'agents/openai.yaml': (
                'interface:\n  display_name: "Sample" # trailing comment\n'
                '  short_description: \'It\'\'s fine\' # ok\n'
            ),
        },
    )
    (skill / 'SKILL.md').write_text(
        f'---\nname: {skill.name}\ndescription: Works with gemini-cli and codex.\n---\nBody.\n'
    )
    assert violations(tmp_path) == set()

    (skill / 'agents' / 'openai.yaml').write_text(
        "interface:\n  display_name: 'an' invalid string'\n"
    )
    assert 'codex-manifest' in violations(tmp_path)


@pytest.mark.parametrize('rule, build', [
    (
        'orphan-ref',
        lambda r: make_skill(
            r, 'ie-audit',
            body='See [m](references/method.md).\n',
            files={'references/method.md': '# Method\n', 'references/method.ko.md': '# 방법\n'},
        ),
    ),
    (
        'missing-ref',
        lambda r: make_skill(
            r, 'ie-audit',
            body='See [m](references/method.md).\n',
            files={'references/method.md': 'Cross-check `references/ghost.md` §2.\n'},
        ),
    ),
    (
        'missing-anchor',
        lambda r: make_skill(
            r, 'ie-audit',
            body='See [m](references/method.md#does-not-exist).\n',
            files={'references/method.md': '## Real Heading\n'},
        ),
    ),
    (
        'missing-section',
        lambda r: make_skill(
            r, 'ie-audit',
            body='See [m](references/method.md) and [b](references/other.md).\n',
            files={
                'references/method.md': '## 1. First\nSee `references/other.md` §9.\n',
                'references/other.md': '## 1. Only One\n',
            },
        ),
    ),
    (
        'cli-drift',
        lambda r: make_skill(
            r, 'ie-audit',
            body='Run `jidoka nonexistent-subcmd` first.\n',
        ),
    ),
])
def test_static_boundary_violations_are_caught(tmp_path, rule, build):
    """Catches orphan mirrors, broken non-link refs, missing anchors/sections, and unknown CLI subcommands."""
    build(tmp_path)
    assert rule in violations(tmp_path)


def test_valid_inline_ref_anchor_and_section_pass(tmp_path):
    """Catches false positives on conforming backtick references with valid §N sections and #anchors."""
    make_skill(
        tmp_path, 'ie-audit',
        body='Load [a](references/a.md#section-one) and [b](references/b.md).\n',
        files={
            'references/a.md': '## Section One\nApply `references/b.md` §2.\n',
            'references/b.md': '## 1. Setup\n## 2. Gates\n',
        },
    )
    assert violations(tmp_path) == set()


def test_telemetry_schema_parity_catches_real_drift_classes(tmp_path):
    """Catches omitted CLI commands (e.g. netdata), missing view columns, phantom views, and missing config sections."""
    broken_schema = (
        '# Telemetry Schema\n\n'
        '- `jidoka path`\n'
        '- **`v_canonical_quota_latest`**: `used_pct`\n'
        '- **`v_canonical_phantom`**: `id`\n\n'
        '```toml\n'
        '[telemetry]\n'
        '[nonexistent_section]\n'
        '```\n'
    )
    make_skill(
        tmp_path, 'ie-audit',
        body='See [schema](references/telemetry-schema.md).\n',
        files={'references/telemetry-schema.md': broken_schema},
    )
    found = violations(tmp_path)
    assert {'cli-drift', 'schema-drift', 'config-drift'} <= found
