from pathlib import Path

from jidoka import skill_validator


def make_skill(root: Path, dirname: str, *, name: str | None = None, body: str = 'Do the thing.\n',
               extra_frontmatter: str = '', files: dict[str, str] | None = None) -> Path:
    skill = root / dirname
    skill.mkdir(parents=True, exist_ok=True)
    front = f'name: {name or dirname}\ndescription: Use when testing the skill contract.\n{extra_frontmatter}'
    (skill / skill_validator.SKILL_FILE).write_text(f'---\n{front}---\n\n{body}')
    for rel, content in (files or {}).items():
        (skill / rel).parent.mkdir(parents=True, exist_ok=True)
        (skill / rel).write_text(content)
    return skill


def violations(*paths: Path) -> set[str]:
    return {v.rule for v in skill_validator.validate(list(paths)).violations}


def assert_skill_contract(*paths: Path) -> None:
    """Seam 2: fail unless at least one skill was inspected and none violate the contract."""
    report = skill_validator.validate(list(paths))
    assert report.inspected > 0, f'zero skills inspected under {paths}'
    assert not report.violations, '\n'.join(f'{v.path}: {v.rule}: {v.message}' for v in report.violations)
