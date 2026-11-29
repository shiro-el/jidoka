import hashlib
import json
import os
import shutil
import time
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from jidoka import skill_validator
from jidoka.errors import GateError, LintError, StorageError, UsageError

MANAGED_MARKER = '.jidoka-managed.json'


@dataclass(frozen=True)
class InstallAction:
    skill: str
    target_dir: str
    destination: str
    source: str
    mode: str
    action: str
    reason: str

    def as_json(self) -> dict:
        return asdict(self)


def default_targets() -> list[Path]:
    home = Path.home()
    return [home / '.agents' / 'skills', home / '.claude' / 'skills']


def _expand_path(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except RuntimeError as e:
        raise UsageError(f'{path}: {e}') from e


def _is_jidoka_pyproject(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        data = tomllib.loads(path.read_text(encoding='utf-8'))
    except (OSError, tomllib.TOMLDecodeError):
        return False
    project = data.get('project')
    return isinstance(project, dict) and project.get('name') == 'jidoka'


def resolve_source_dir(source: Path | None = None) -> Path:
    if source is not None:
        resolved = _expand_path(source)
        if not resolved.is_dir():
            raise UsageError(f'{source}: skills source directory not found')
        if not (resolved / skill_validator.SKILL_FILE).is_file() and (resolved / 'skills').is_dir():
            return resolved / 'skills'
        return resolved

    pkg_dir = Path(__file__).resolve().parent
    repo_root = pkg_dir.parent.parent
    repo_skills = repo_root / 'skills'
    if _is_jidoka_pyproject(repo_root / 'pyproject.toml') and repo_skills.is_dir():
        return repo_skills

    bundled = pkg_dir / '_bundled_skills'
    if bundled.is_dir():
        return bundled

    raise GateError('no skills source directory found', {'inspected': 0, 'actions': []})


def _parse_skill_filter(raw: list[str] | None) -> list[str]:
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        for part in item.split(','):
            name = part.strip()
            if not name:
                continue
            if name not in seen:
                seen.add(name)
                out.append(name)
    return out


def discover_skills(source_dir: Path, names: list[str] | None = None) -> list[Path]:
    found = skill_validator.find_skills(source_dir)
    if not found:
        raise GateError(
            f'zero skills found under {source_dir}',
            {'source': str(source_dir), 'inspected': 0, 'actions': []},
        )
    by_name = {p.name: p.resolve() for p in found}
    requested = _parse_skill_filter(names)
    if not requested:
        return [by_name[k] for k in sorted(by_name)]
    missing = [name for name in requested if name not in by_name]
    if missing:
        raise UsageError(
            f'unknown skill(s): {", ".join(missing)}; available: {", ".join(sorted(by_name))}'
        )
    return [by_name[name] for name in requested]


def tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    files = sorted(
        p for p in root.rglob('*')
        if p.is_file() and p.name != MANAGED_MARKER and '__pycache__' not in p.parts
    )
    for path in files:
        rel = path.relative_to(root).as_posix()
        h.update(rel.encode('utf-8'))
        h.update(b'\0')
        h.update(path.read_bytes())
        h.update(b'\0')
    return h.hexdigest()


def _read_managed_marker(directory: Path) -> dict | None:
    marker = directory / MANAGED_MARKER
    if not marker.is_file():
        return None
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get('managed_by') == 'jidoka':
        return data
    return None


def _plan_one(src: Path, target_dir: Path, mode: str, force: bool, src_digest: str) -> InstallAction:
    dst = target_dir / src.name
    src_resolved = src.resolve()

    def make(action: str, reason: str) -> InstallAction:
        return InstallAction(
            skill=src.name,
            target_dir=str(target_dir),
            destination=str(dst),
            source=str(src),
            mode=mode,
            action=action,
            reason=reason,
        )

    is_link = dst.is_symlink()
    exists = dst.exists()

    if not is_link and exists and dst.resolve() == src_resolved:
        raise UsageError(f'{dst}: destination matches source directory; choose a separate --target')

    if not is_link and not exists:
        return make('install', 'new skill install')

    if is_link:
        target_resolved = dst.resolve() if exists else None
        if target_resolved == src_resolved:
            if mode == 'symlink':
                return make('unchanged', 'symlink already points to source')
            return make('update', 'replace symlink with managed copy')
        if not exists or force:
            reason = 'replace broken symlink' if not exists else 'replace unmanaged symlink (--force)'
            return make('update', reason)
        return make('conflict', 'existing symlink points elsewhere; pass --force to overwrite')

    if dst.is_dir():
        marker = _read_managed_marker(dst)
        is_managed = marker is not None and marker.get('skill') == src.name
        if mode == 'copy':
            if is_managed:
                if marker.get('digest') == src_digest and tree_digest(dst) == src_digest:
                    return make('unchanged', 'managed copy is up to date')
                return make('update', 'managed copy differs from source')
            if force:
                return make('update', 'overwrite unmanaged directory (--force)')
            return make('conflict', 'unmanaged directory exists at destination; pass --force to overwrite')
        if is_managed:
            return make('update', 'replace managed copy with symlink')
        if force:
            return make('update', 'replace unmanaged directory with symlink (--force)')
        return make('conflict', 'unmanaged directory exists at destination; pass --force to overwrite')

    if force:
        return make('update', 'replace existing file (--force)')
    return make('conflict', 'existing file blocks destination; pass --force to overwrite')


def _temp_sibling(target_dir: Path, skill: str, tag: str) -> Path:
    return target_dir / f'.{skill}.jidoka-{tag}-{os.getpid()}-{time.time_ns()}'


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _swap_into_place(staged: Path, dst: Path, skill: str) -> None:
    if not dst.is_symlink() and not dst.exists():
        staged.rename(dst)
        return

    if (dst.is_symlink() or dst.is_file()) and staged.is_symlink():
        os.replace(staged, dst)
        return

    backup = _temp_sibling(dst.parent, skill, 'bak')
    dst.rename(backup)
    try:
        staged.rename(dst)
    except OSError:
        if backup.is_symlink() or backup.exists():
            backup.rename(dst)
        raise
    _remove_path(backup)


def _apply_one(item: InstallAction, src_digest: str) -> None:
    if item.action == 'unchanged':
        return
    target_dir = Path(item.target_dir)
    dst = Path(item.destination)
    src = Path(item.source)
    target_dir.mkdir(parents=True, exist_ok=True)
    staged = _temp_sibling(target_dir, item.skill, 'tmp')
    try:
        if item.mode == 'symlink':
            staged.symlink_to(src)
        else:
            shutil.copytree(src, staged)
            marker_payload = {'digest': src_digest, 'managed_by': 'jidoka', 'skill': item.skill}
            (staged / MANAGED_MARKER).write_text(
                json.dumps(marker_payload, sort_keys=True) + '\n',
                encoding='utf-8',
            )
        _swap_into_place(staged, dst, item.skill)
    except OSError as e:
        if staged.is_symlink() or staged.exists():
            _remove_path(staged)
        raise StorageError(f'cannot install {item.skill} into {target_dir}: {e}') from e


def install_skills(
    *,
    targets: list[Path] | None = None,
    source: Path | None = None,
    skills: list[str] | None = None,
    copy: bool = False,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    mode = 'copy' if copy else 'symlink'
    source_dir = resolve_source_dir(source)
    selected = discover_skills(source_dir, skills)

    validation = skill_validator.validate(selected)
    if validation.violations:
        raise LintError(
            f'{len(validation.violations)} skill contract violation(s) in source skills',
            validation.as_json(),
        )

    raw_targets = targets if targets else default_targets()
    resolved_targets: list[Path] = []
    seen_targets: set[Path] = set()
    for t in raw_targets:
        rt = _expand_path(t)
        if rt.exists() and not rt.is_dir():
            raise StorageError(f'{rt}: target exists and is not a directory')
        if rt not in seen_targets:
            seen_targets.add(rt)
            resolved_targets.append(rt)

    digests = {src.name: tree_digest(src) for src in selected}
    actions: list[InstallAction] = []
    for target_dir in resolved_targets:
        for src in selected:
            actions.append(_plan_one(src, target_dir, mode, force, digests[src.name]))

    summary = {'install': 0, 'update': 0, 'unchanged': 0, 'conflict': 0}
    for item in actions:
        summary[item.action] += 1

    result = {
        'source': str(source_dir),
        'mode': mode,
        'dry_run': dry_run,
        'targets': [str(t) for t in resolved_targets],
        'skills': [s.name for s in selected],
        'summary': summary,
        'actions': [a.as_json() for a in actions],
    }

    if summary['conflict'] > 0:
        raise StorageError(
            f'{summary["conflict"]} destination conflict(s); pass --force to overwrite unmanaged entries',
            result,
        )

    if not dry_run:
        for item in actions:
            _apply_one(item, digests[item.skill])

    return result
