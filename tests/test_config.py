import os
import time
from pathlib import Path

from jidoka.errors import ExitCode


def test_shipped_defaults_leave_operator_values_empty(cli, git_repo):
    """Catches a fallback price, model tier, budget, permission, operator schedule, or bot marker in defaults."""
    r = cli.ok('config', '--repo', git_repo).json
    cfg = r['config']
    assert r['sources'] == []
    assert r['contexts'] == []
    assert cfg['pricing'] == {}
    assert cfg['pricing_meta'] == {}
    assert cfg['billing'] == {}
    assert cfg['quota'] == {}
    assert 'cost_weights' not in cfg
    assert 'models' not in cfg
    assert 'permissions' not in cfg
    assert 'calibration' not in cfg
    assert cfg['budgets'] == {}
    assert cfg['gate_profiles'] == {}
    assert cfg['diff_classes'] == {}
    assert cfg['operator'] == {'timezone': '', 'quiet_hours': [], 'away_gap_minutes': 0}
    assert cfg['telemetry']['bot_markers'] == []
    assert cfg['telemetry']['t3_state_db'] == ''
    assert all(v == [] for v in cfg['telemetry']['extra_roots'].values())
    assert cfg['references'] == {'books_dir': '', 'books_text_cache': ''}


def test_repo_config_overrides_user_config_overrides_defaults(cli, git_repo):
    """Catches the precedence order flipping or a later layer wiping unrelated earlier values."""
    user = cli.write_config('[pricing."anthropic/m"]\ninput = 1.5\n[telemetry]\nbot_markers = ["[user-bot]"]\n')
    repo_cfg = git_repo / '.jidoka' / 'config.toml'
    repo_cfg.parent.mkdir()
    repo_cfg.write_text('[telemetry]\nbot_markers = ["[repo-bot]"]\n')
    r = cli.ok('config', '--repo', git_repo).json
    assert r['sources'] == [str(user), str(repo_cfg)]
    assert r['config']['telemetry']['bot_markers'] == ['[repo-bot]']
    assert r['config']['pricing'] == {'anthropic/m': {'input': 1.5}}


def test_unknown_or_mistyped_keys_are_rejected(cli, git_repo):
    """Catches a typo like bot_marker or negative away_gap_minutes silently falling back to defaults."""
    for text in ('[telemetry]\nbot_marker = ["x"]\n', '[telemetry]\nbot_markers = "x"\n', 'pricing = 3\n',
                 '[telemetry\n', '[operator]\naway_gap_minutes = -1\n', '[operator]\nunknown = "x"\n',
                 '[operator]\nquiet_hours = [1]\n'):
        cli.write_config(text)
        r = cli.run('config', '--repo', git_repo)
        assert r.code == ExitCode.USAGE, text
        assert r.stdout == ''

    # Removed v1 sections fail with an actionable migration message.
    for section, body in (
        ('cost_weights', '[cost_weights]\nusd_per_human_hour = 100.0\n'),
        ('models', '[models.tiers]\nfast = "m"\n'),
        ('permissions', '[permissions]\nmode = "auto"\n'),
        ('calibration', '[calibration]\nmin_samples = 10\n'),
    ):
        cli.write_config(body)
        removed = cli.run('config', '--repo', git_repo)
        assert removed.code == ExitCode.USAGE, section
        assert section in removed.stderr and 'v2' in removed.stderr


def test_each_layer_can_add_operator_table_entries(cli, git_repo):
    """Catches a repo layer being validated against the user layer's keys, so it cannot price a new model."""
    cli.write_config('[pricing.alpha]\ninput = 1\n')
    (git_repo / '.jidoka').mkdir()
    (git_repo / '.jidoka' / 'config.toml').write_text('[pricing.beta]\ninput = 2\n')
    assert cli.ok('config', '--repo', git_repo).json['config']['pricing'] == {'alpha': {'input': 1},
                                                                              'beta': {'input': 2}}


def test_list_values_must_hold_strings(cli, git_repo):
    """Catches a non-string log root crashing ingest with a traceback instead of a misuse error."""
    cli.write_config('[telemetry.extra_roots]\nclaude = [17]\n')
    for args in (['config', '--repo', git_repo], ['ingest', '--repo', git_repo]):
        r = cli.run(*args)
        assert r.code == ExitCode.USAGE
        assert 'Traceback' not in r.stderr


def test_config_loads_qualitative_contexts_and_flags_stale_files(cli, git_repo):
    """Catches operator/repo markdown contexts being skipped, duplicated in --in-repo mode, or missing stale flags."""
    op_md = cli.jidoka_home / 'operator.md'
    op_md.parent.mkdir(parents=True, exist_ok=True)
    op_md.write_text('Sleep window varies; batch review preferred.\n', encoding='utf-8')

    ws_path = Path(cli.ok('workspace', '--repo', git_repo).json['path'])
    ext_ctx = ws_path / 'context.md'
    ext_ctx.write_text('External repo operations context.\n', encoding='utf-8')
    old_mtime = time.time() - 90 * 86400
    os.utime(ext_ctx, (old_mtime, old_mtime))

    in_repo_ctx = git_repo / '.jidoka' / 'context.md'
    in_repo_ctx.parent.mkdir(parents=True, exist_ok=True)
    in_repo_ctx.write_text('In-repo context.\n', encoding='utf-8')

    r = cli.ok('config', '--repo', git_repo).json
    by_path = {c['path']: c for c in r['contexts']}
    assert set(by_path) == {str(op_md), str(ext_ctx), str(in_repo_ctx)}
    assert by_path[str(op_md)]['scope'] == 'operator'
    assert by_path[str(op_md)]['stale'] is False
    assert 'batch review' in by_path[str(op_md)]['content']
    assert by_path[str(ext_ctx)]['scope'] == 'repo'
    assert by_path[str(ext_ctx)]['stale'] is True
    assert by_path[str(ext_ctx)]['age_days'] >= 89
    assert by_path[str(in_repo_ctx)]['stale'] is False

    cli.ok('init', '--in-repo', '--repo', git_repo)
    r_in_repo = cli.ok('config', '--repo', git_repo).json
    repo_paths = [c['path'] for c in r_in_repo['contexts'] if c['scope'] == 'repo']
    assert repo_paths == [str(in_repo_ctx)]


def test_invalid_utf8_context_file_exits_2_without_traceback(cli, git_repo):
    """Catches a corrupted context markdown file crashing config with an unhandled traceback."""
    op_md = cli.jidoka_home / 'operator.md'
    op_md.parent.mkdir(parents=True, exist_ok=True)
    op_md.write_bytes(b'\xff\xfe\x00')
    r = cli.run('config', '--repo', git_repo)
    assert r.code == ExitCode.USAGE
    assert r.stdout == ''
    assert 'Traceback' not in r.stderr


def test_config_serializes_unquoted_toml_dates_and_rejects_pricing_typos(cli, git_repo):
    """Catches emit crashing on TOML datetime.date values or parse_pricing silently ignoring unknown keys."""
    cli.write_config(
        '[billing.sources.claude]\nmode = "subscription"\neffective_from = 2026-11-01\nweekly_usd = 50.0\n\n'
        '[pricing."m-api"]\ninput = 3.0\noutput = 15.0\n\n'
        '[pricing_meta."m-api"]\nsource_url = "https://example.test/pricing"\nupdated_at = 2026-11-29\n'
    )
    out = cli.ok('config', '--repo', git_repo).json
    assert out['config']['billing']['sources']['claude']['effective_from'] == '2026-11-01'
    assert out['config']['pricing_meta']['m-api']['updated_at'] == '2026-11-29'

    # Unknown pricing key typo must fail with USAGE rather than silently dropping the rate.
    cli.write_config('[pricing."m-api"]\ninput = 3.0\nouput = 15.0\n')
    bad = cli.run('config', '--repo', git_repo)
    assert bad.code == ExitCode.USAGE
    assert bad.stdout == ''
