from pathlib import Path

from support.repo import dirty_files, make_git_repo


def test_uninitialized_repo_stays_clean(cli, git_repo):
    """Catches audit artifacts being written into a target repo that never opted in."""
    sub = git_repo / 'pkg'
    sub.mkdir()
    (sub / 'x').write_text('x')
    before = dirty_files(git_repo)
    ws = cli.ok('workspace', cwd=sub).json
    assert ws['mode'] == 'external'
    assert ws['repo'] == str(git_repo.resolve())
    assert Path(ws['path']).is_dir()
    assert Path(ws['path']).is_relative_to(cli.jidoka_home / 'projects')
    assert dirty_files(git_repo) == before


def test_init_in_repo_switches_storage(cli, git_repo):
    """Catches --in-repo not taking effect for later commands, or init being non-idempotent."""
    first = cli.ok('init', '--in-repo', '--repo', git_repo).json
    again = cli.ok('init', '--in-repo', '--repo', git_repo).json
    later = cli.ok('workspace', '--repo', git_repo).json
    assert first == again == later
    assert later == {'repo': str(git_repo.resolve()), 'path': str(git_repo.resolve() / '.jidoka'),
                     'mode': 'in-repo'}


def test_same_named_repos_get_distinct_workspaces(cli, tmp_path):
    """Catches two checkouts named alike sharing one ledger."""
    a = make_git_repo(tmp_path / 'a' / 'app')
    b = make_git_repo(tmp_path / 'b' / 'app')
    assert cli.ok('workspace', '--repo', a).json['path'] != cli.ok('workspace', '--repo', b).json['path']


def test_repo_config_alone_does_not_opt_in(cli, git_repo):
    """Catches a per-repo config override silently moving audit artifacts into the repo."""
    (git_repo / '.jidoka').mkdir()
    (git_repo / '.jidoka' / 'config.toml').write_text('')
    assert cli.ok('workspace', '--repo', git_repo).json['mode'] == 'external'
