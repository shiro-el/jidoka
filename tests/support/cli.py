import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

BIN = Path(sys.executable).parent
ISOLATED_VARS = ('JIDOKA_HOME', 'JIDOKA_DATA_DIR', 'SESSION_DB_DIR')


@dataclass
class Result:
    code: int
    stdout: str
    stderr: str

    @property
    def json(self):
        return json.loads(self.stdout)


class CliRunner:
    """Drive the installed console script inside an isolated HOME and ~/.jidoka tree."""

    def __init__(self, root: Path):
        self.home = root / 'home'
        self.jidoka_home = self.home / '.jidoka'
        self.home.mkdir(parents=True, exist_ok=True)
        self.env = {k: v for k, v in os.environ.items() if k not in ISOLATED_VARS}
        self.env.update(HOME=str(self.home), JIDOKA_HOME=str(self.jidoka_home))

    def write_config(self, text: str) -> Path:
        path = self.jidoka_home / 'config.toml'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run(self, *args: str, prog: str = 'jidoka', cwd: Path | None = None, env: dict | None = None) -> Result:
        r = subprocess.run([str(BIN / prog), *map(str, args)], capture_output=True, text=True,
                           cwd=cwd or self.home, env={**self.env, **(env or {})}, timeout=120)
        return Result(r.returncode, r.stdout, r.stderr)

    def ok(self, *args: str, **kw) -> Result:
        r = self.run(*args, **kw)
        assert r.code == 0, f'exit {r.code}\nstdout: {r.stdout}\nstderr: {r.stderr}'
        return r
