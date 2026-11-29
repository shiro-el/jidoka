import json
from pathlib import Path

from support.skills import assert_skill_contract, make_skill

from jidoka.errors import ExitCode

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_repo_claude_plugin_manifest_and_skills_validate(cli):
    """Catches .claude-plugin/plugin.json drifting from the repo layout or failing Seam 2 validation."""
    manifest_path = REPO_ROOT / '.claude-plugin' / 'plugin.json'
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    assert manifest['name'] == 'jidoka'
    assert (REPO_ROOT / manifest['skills']).is_dir()

    assert_skill_contract(REPO_ROOT)
    report = cli.ok('validate-skills', REPO_ROOT).json
    assert report['inspected'] >= 1
    assert report['violations'] == []


def test_install_skills_dry_run_install_reinstall_and_preserves_unrelated(cli, tmp_path):
    """Catches dry-run mutating disk, non-idempotent re-installs, or clobbering unrelated skills."""
    target = tmp_path / 'skills-target'
    unrelated = target / 'my-custom-skill'
    unrelated.mkdir(parents=True)
    unrelated_marker = unrelated / 'SKILL.md'
    unrelated_marker.write_text('---\nname: my-custom-skill\ndescription: Custom.\n---\nKeep me.\n')

    expected_skills = len(list((REPO_ROOT / 'skills').glob('*/SKILL.md')))
    dry_target = tmp_path / 'never-created'
    dry = cli.ok('install-skills', '--target', dry_target, '--dry-run').json
    assert dry['dry_run'] is True
    assert dry['mode'] == 'symlink'
    assert dry['summary'] == {'install': expected_skills, 'update': 0, 'unchanged': 0, 'conflict': 0}
    assert not dry_target.exists()

    first = cli.ok('install-skills', '--target', target).json
    assert first['summary'] == {'install': expected_skills, 'update': 0, 'unchanged': 0, 'conflict': 0}
    installed = target / 'ie-lab'
    assert installed.is_symlink()
    assert installed.resolve() == (REPO_ROOT / 'skills' / 'ie-lab').resolve()
    assert unrelated_marker.read_text() == '---\nname: my-custom-skill\ndescription: Custom.\n---\nKeep me.\n'

    second = cli.ok('install-skills', '--target', target).json
    assert second['summary'] == {'install': 0, 'update': 0, 'unchanged': expected_skills, 'conflict': 0}
    assert installed.is_symlink()
    assert unrelated_marker.read_text() == '---\nname: my-custom-skill\ndescription: Custom.\n---\nKeep me.\n'


def test_install_skills_copy_mode_updates_and_passes_validator(cli, tmp_path):
    """Catches --copy failing idempotency, missing updates on source edits, or leaking paths into managed markers."""
    src_root = tmp_path / 'src-skills'
    skill_dir = make_skill(src_root, 'ie-audit', body='Version one.\n')
    make_skill(src_root, 'ie-watch', body='Watch skill.\n')
    target = tmp_path / 'copied-target'

    first = cli.ok('install-skills', '--source', src_root, '--target', target, '--skills', 'ie-audit', '--copy').json
    assert first['mode'] == 'copy'
    assert first['skills'] == ['ie-audit']
    assert first['summary'] == {'install': 1, 'update': 0, 'unchanged': 0, 'conflict': 0}
    assert (target / 'ie-audit').is_dir() and not (target / 'ie-audit').is_symlink()
    assert not (target / 'ie-watch').exists()

    assert cli.ok('validate-skills', target).json['inspected'] == 1

    again = cli.ok('install-skills', '--source', src_root, '--target', target, '--skills', 'ie-audit', '--copy').json
    assert again['summary'] == {'install': 0, 'update': 0, 'unchanged': 1, 'conflict': 0}

    (skill_dir / 'SKILL.md').write_text('---\nname: ie-audit\ndescription: Updated.\n---\n\nVersion two.\n')
    updated = cli.ok('install-skills', '--source', src_root, '--target', target, '--skills', 'ie-audit', '--copy').json
    assert updated['summary'] == {'install': 0, 'update': 1, 'unchanged': 0, 'conflict': 0}
    assert 'Version two.' in (target / 'ie-audit' / 'SKILL.md').read_text()

    switched = cli.ok('install-skills', '--source', src_root, '--target', target, '--skills', 'ie-audit').json
    assert switched['summary'] == {'install': 0, 'update': 1, 'unchanged': 0, 'conflict': 0}
    assert (target / 'ie-audit').is_symlink()


def test_install_skills_defaults_conflicts_and_exit_codes(cli, tmp_path):
    """Catches wrong default targets, clobbering unmanaged dirs without --force, or exit-1 tracebacks."""
    default_run = cli.ok('install-skills').json
    expected_targets = [
        str((cli.home / '.agents' / 'skills').resolve()),
        str((cli.home / '.claude' / 'skills').resolve()),
    ]
    assert default_run['targets'] == expected_targets
    assert (cli.home / '.agents' / 'skills' / 'ie-lab').is_symlink()
    assert (cli.home / '.claude' / 'skills' / 'ie-lab').is_symlink()

    conflict_target = tmp_path / 'conflict-target'
    unmanaged = conflict_target / 'ie-lab'
    unmanaged.mkdir(parents=True)
    sentinel = unmanaged / 'custom.txt'
    sentinel.write_text('do not clobber')

    blocked = cli.run('install-skills', '--target', conflict_target)
    assert blocked.code == ExitCode.STORAGE
    assert 'Traceback' not in blocked.stderr
    assert blocked.json['summary']['conflict'] == 1
    assert sentinel.read_text() == 'do not clobber'

    forced = cli.ok('install-skills', '--target', conflict_target, '--force').json
    assert forced['summary']['update'] == 1
    assert (conflict_target / 'ie-lab').is_symlink()

    unknown = cli.run('install-skills', '--target', tmp_path / 't', '--skills', 'no-such-skill')
    assert unknown.code == ExitCode.USAGE
    assert 'Traceback' not in unknown.stderr

    empty_src = tmp_path / 'empty-skills'
    empty_src.mkdir()
    empty = cli.run('install-skills', '--source', empty_src, '--target', tmp_path / 't')
    assert empty.code == ExitCode.GATE
    assert 'Traceback' not in empty.stderr


def test_install_skills_protects_self_target_foreign_symlinks_and_bad_tilde(cli, tmp_path):
    """Catches --source == --target destroying source, clobbering foreign symlinks, or crashing on bad ~user."""
    target = tmp_path / 'self-target'
    cli.ok('install-skills', '--target', target, '--copy')
    same = cli.run('install-skills', '--source', target, '--target', target)
    assert same.code == ExitCode.USAGE
    assert (target / 'ie-lab' / 'SKILL.md').is_file()

    foreign_src = make_skill(tmp_path / 'foreign', 'ie-lab', body='Custom user skill.\n')
    link_target = tmp_path / 'link-target'
    link_target.mkdir()
    (link_target / 'ie-lab').symlink_to(foreign_src)
    blocked = cli.run('install-skills', '--target', link_target)
    assert blocked.code == ExitCode.STORAGE
    assert (link_target / 'ie-lab').resolve() == foreign_src.resolve()

    bad_user = cli.run('install-skills', '--target', '~jidoka-nonexistent-user-xyz/skills')
    assert bad_user.code == ExitCode.USAGE
    assert 'Traceback' not in bad_user.stderr
