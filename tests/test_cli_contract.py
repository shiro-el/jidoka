import json

from support.skills import make_skill

from jidoka.cli import build_parser
from jidoka.errors import ExitCode


def subcommands():
    action = next(a for a in build_parser()._actions if a.dest == 'command')
    return sorted(action.choices)


def test_help_documents_every_command_and_exit_code(cli):
    """Catches a command or exit code missing from --help, which agents read instead of the source."""
    out = cli.ok('--help').stdout
    for name in subcommands():
        assert name in out
    for code in ExitCode:
        assert f'  {int(code)}  ' in out


def test_misuse_exits_2_with_clean_stdout(cli):
    """Catches unknown commands or flags being accepted, or polluting the JSON stream."""
    for args in (['no-such-command'], ['workspace', '--no-such-flag']):
        r = cli.run(*args)
        assert r.code == ExitCode.USAGE
        assert r.stdout == ''
        assert r.stderr


def test_stdout_is_one_json_document(cli, git_repo):
    """Catches diagnostics leaking into stdout, which breaks callers that parse it."""
    r = cli.ok('workspace', '--repo', git_repo)
    assert isinstance(json.loads(r.stdout), dict)


def test_output_flag_and_oversized_results_land_in_a_file(cli, git_repo):
    """Catches large results being truncated or dumped into a harness that clips stdout."""
    full = cli.ok('config', '--repo', git_repo).json
    target = cli.home / 'out' / 'config.json'
    pointer = cli.ok('config', '--repo', git_repo, '--output', target).json
    assert pointer['output'] == str(target)
    assert json.loads(target.read_text()) == full

    spilled = cli.ok('config', '--repo', git_repo, '--max-output-bytes', '10')
    pointer = spilled.json
    assert set(pointer) == {'output', 'bytes'}
    assert json.loads(open(pointer['output']).read()) == full
    assert 'wrote' in spilled.stderr


def test_storage_failures_exit_5_without_traceback(cli, git_repo, tmp_path):
    """Catches filesystem errors escaping as exit 1 with a traceback."""
    blocker = tmp_path / 'a-file'
    blocker.write_text('x')
    make_skill(tmp_path / 'skills', 'ie-audit')
    runs = [cli.run('workspace', '--repo', git_repo, env={'JIDOKA_HOME': str(blocker)}),
            cli.run('validate-skills', tmp_path, '--output', blocker / 'out.json'),
            cli.run('config', '--repo', git_repo, '--output', blocker / 'out.json')]
    for r in runs:
        assert r.code == ExitCode.STORAGE, r.stderr
        assert 'Traceback' not in r.stderr
