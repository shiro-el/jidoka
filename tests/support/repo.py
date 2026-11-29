import subprocess
from pathlib import Path


def git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, check=True).stdout


def make_git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, 'init', '-q')
    git(path, 'config', 'user.email', 't@example.invalid')
    git(path, 'config', 'user.name', 't')
    (path / 'README').write_text('x\n')
    git(path, 'add', '.')
    git(path, 'commit', '-qm', 'init')
    return path


def dirty_files(repo: Path) -> str:
    return git(repo, 'status', '--porcelain', '--ignored')
