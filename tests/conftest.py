import pytest
from support.cli import CliRunner
from support.repo import make_git_repo


@pytest.fixture
def cli(tmp_path):
    return CliRunner(tmp_path / 'env')


@pytest.fixture
def git_repo(tmp_path):
    return make_git_repo(tmp_path / 'target-repo')
