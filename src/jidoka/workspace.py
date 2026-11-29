import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from jidoka.errors import StorageError, UsageError

IN_REPO_DIR = '.jidoka'
IN_REPO_MARKER = 'workspace.json'


def jidoka_home() -> Path:
    return Path(os.environ.get('JIDOKA_HOME') or Path.home() / '.jidoka')


def repo_root(path: Path) -> Path:
    path = path.resolve()
    if not path.is_dir():
        raise UsageError(f'{path}: not a directory')
    r = subprocess.run(['git', '-C', str(path), 'rev-parse', '--show-toplevel'],
                       capture_output=True, text=True)
    return Path(r.stdout.strip()) if r.returncode == 0 else path


def repo_slug(root: Path) -> str:
    name = re.sub(r'[^a-z0-9]+', '-', root.name.lower()).strip('-') or 'repo'
    return f'{name}-{hashlib.sha1(str(root).encode()).hexdigest()[:8]}'


@dataclass(frozen=True)
class Workspace:
    repo: Path
    path: Path
    mode: str

    def as_json(self) -> dict:
        return {'repo': str(self.repo), 'path': str(self.path), 'mode': self.mode}


def resolve_workspace(root: Path) -> Workspace:
    in_repo = root / IN_REPO_DIR
    if (in_repo / IN_REPO_MARKER).is_file():
        return Workspace(root, in_repo, 'in-repo')
    return Workspace(root, jidoka_home() / 'projects' / repo_slug(root), 'external')


def ensure_workspace(root: Path) -> Workspace:
    ws = resolve_workspace(root)
    try:
        ws.path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise StorageError(f'cannot create workspace {ws.path}: {e}') from e
    return ws


def init_in_repo(root: Path) -> Workspace:
    marker = root / IN_REPO_DIR / IN_REPO_MARKER
    try:
        marker.parent.mkdir(exist_ok=True)
        if not marker.is_file():
            marker.write_text(json.dumps({'mode': 'in-repo'}) + '\n')
    except OSError as e:
        raise StorageError(f'cannot opt {root} into {IN_REPO_DIR}/: {e}') from e
    return resolve_workspace(root)
