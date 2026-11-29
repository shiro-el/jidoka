import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

SKILL_FILE = 'SKILL.md'
MAX_SKILL_BYTES = 20_000
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_COMPATIBILITY = 500
ALLOWED_FIELDS = frozenset({'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'})
NAME_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
LINK_RE = re.compile(r'\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+"[^"]*")?\)')
REF_DEF_RE = re.compile(r'^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)', re.M)
TEXT_SUFFIXES = {'.md', '.txt', '.yaml', '.yml', '.json', '.toml', '.py', '.sh'}
LOCAL_ROOTS = 'home|Users|opt|root|srv|mnt|var|tmp|etc|usr|private|Volumes|workspace|workspaces'
PRICE_UNIT = r'(?:MTok|M(?![a-z])|1M|million|mil|K(?![a-z])|1K|thousand|k\s?tokens|tokens?)'
FORBIDDEN = {
    'absolute-path': re.compile(rf'(?<![\w.~/-])(?:/(?:{LOCAL_ROOTS})/[\w.-]+|[A-Za-z]:\\[\w.-]+)'),
    'hardcoded-model': re.compile(
        r'(?<![\w.-])(?:claude-(?:opus|sonnet|haiku|fable|instant|\d)[\w.-]*|gpt-\d[\w.-]*'
        r'|gemini-(?:\d|pro|flash|ultra|nano|exp|neon|hydrogen|carbon)[\w.-]*'
        r'|o[1345](?:-(?:mini|pro|preview)[\w.-]*)?)(?![\w-])', re.I),
    'hardcoded-price': re.compile(
        rf'(?:\$|USD\s?|US\$)\s?\d+(?:\.\d+)?\s*(?:/|per)\s*{PRICE_UNIT}'
        rf'|\d+(?:\.\d+)?\s*(?:USD|dollars)\s*(?:/|per)\s*{PRICE_UNIT}', re.I),
}


@dataclass(frozen=True)
class Violation:
    path: str
    rule: str
    message: str


@dataclass(frozen=True)
class Report:
    inspected: int
    skills: list[str]
    violations: list[Violation]

    def as_json(self) -> dict:
        return {'inspected': self.inspected, 'skills': self.skills,
                'violations': [asdict(v) for v in self.violations]}


def _scalar(text: str):
    text = text.strip()
    if text.startswith('"'):
        try:
            value, end = json.JSONDecoder().raw_decode(text)
        except ValueError as e:
            raise ValueError(f'bad double-quoted string: {text}') from e
        rest = text[end:].strip()
        if rest and not rest.startswith('#'):
            raise ValueError(f'trailing characters after double-quoted string: {text}')
        return value
    if text.startswith("'"):
        i = 1
        chars = []
        while i < len(text):
            if text[i] == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    chars.append("'")
                    i += 2
                    continue
                rest = text[i + 1:].strip()
                if rest and not rest.startswith('#'):
                    raise ValueError(f'trailing characters after single-quoted string: {text}')
                return ''.join(chars)
            chars.append(text[i])
            i += 1
        raise ValueError(f'unclosed single quote: {text}')
    text = re.split(r'\s+#', text, maxsplit=1)[0].strip()
    if text.startswith(('[', '{', '&', '*', '!', '|', '>')):
        raise ValueError(f'unsupported YAML value: {text}')
    lowered = text.lower()
    if lowered in ('true', 'false'):
        return lowered == 'true'
    if lowered in ('null', '~', ''):
        return None
    if re.fullmatch(r'-?\d+', text):
        return int(text)
    return text


def parse_yaml_subset(text: str):
    """Parse block mappings, block lists, scalars, and block scalars: what frontmatter and openai.yaml use."""
    raw = [r for r in text.splitlines() if r.strip() and not r.lstrip().startswith('#')]
    if any('\t' in r[:len(r) - len(r.lstrip())] for r in raw):
        raise ValueError('tabs are not allowed for indentation')
    lines = [(len(r) - len(r.lstrip(' ')), r.strip()) for r in raw]
    value, i = _block(lines, 0, lines[0][0] if lines else 0)
    if i != len(lines):
        raise ValueError(f'unexpected indentation at {lines[i][1]!r}')
    return value


def _is_item(line: str) -> bool:
    return line == '-' or line.startswith('- ')


def _block(lines, i, indent):
    if i < len(lines) and lines[i][0] == indent and _is_item(lines[i][1]):
        items = []
        while i < len(lines) and lines[i][0] == indent and _is_item(lines[i][1]):
            rest = lines[i][1][1:].strip()
            if not rest:
                i += 1
                nested = i < len(lines) and lines[i][0] > indent
                value, i = _block(lines, i, lines[i][0]) if nested else (None, i)
                items.append(value)
            elif re.match(r'^[\w.-]+\s*:(\s|$)', rest):
                lines[i] = (indent + 2, rest)
                value, i = _block(lines, i, indent + 2)
                items.append(value)
            else:
                items.append(_scalar(rest))
                i += 1
        return items, i
    mapping = {}
    while i < len(lines) and lines[i][0] == indent:
        m = re.match(r'^([\w.-]+)\s*:(?:\s+(.*))?$', lines[i][1])
        if not m:
            raise ValueError(f'unsupported YAML line: {lines[i][1]!r}')
        key, value = m.group(1), (m.group(2) or '').strip()
        if key in mapping:
            raise ValueError(f'duplicate key {key!r}')
        i += 1
        if value in ('>', '|', '>-', '|-'):
            block = []
            while i < len(lines) and lines[i][0] > indent:
                block.append(lines[i][1])
                i += 1
            mapping[key] = (' ' if value.startswith('>') else '\n').join(block)
        elif value:
            mapping[key] = _scalar(value)
        elif i < len(lines) and (lines[i][0] > indent or (lines[i][0] == indent and _is_item(lines[i][1]))):
            mapping[key], i = _block(lines, i, lines[i][0])
        else:
            mapping[key] = None
    return mapping, i


def split_frontmatter(text: str) -> tuple[dict, str] | None:
    if not text.startswith('---\n'):
        return None
    end = text.find('\n---', 4)
    if end < 0:
        return None
    front = parse_yaml_subset(text[4:end])
    if front is None:
        front = {}
    if not isinstance(front, dict):
        raise ValueError('frontmatter must be a mapping')
    return front, text[end + 4:]


def local_links(text: str) -> list[str]:
    out = []
    for target in LINK_RE.findall(text) + REF_DEF_RE.findall(text):
        target = target.split('#', 1)[0]
        if target and not re.match(r'^[a-z][a-z0-9+.-]*:', target, re.I):
            out.append(target)
    return out


def _check_skill(skill_dir: Path) -> list[Violation]:
    out: list[Violation] = []
    skill_md = skill_dir / SKILL_FILE

    def add(path: Path, rule: str, message: str) -> None:
        out.append(Violation(str(path), rule, message))

    data = skill_md.read_bytes()
    if len(data) > MAX_SKILL_BYTES:
        add(skill_md, 'size', f'{len(data)} bytes exceeds {MAX_SKILL_BYTES}')
    text = data.decode('utf-8', 'replace')
    error = 'missing YAML frontmatter delimited by ---'
    try:
        parsed = split_frontmatter(text)
    except ValueError as e:
        parsed, error = None, str(e)
    if parsed is None:
        add(skill_md, 'frontmatter', error)
        front, body = {}, text
    else:
        front, body = parsed
    for key in sorted(set(front) - ALLOWED_FIELDS):
        add(skill_md, 'frontmatter-field', f'field {key!r} is not allowed')
    name = front.get('name')
    if not isinstance(name, str) or not name:
        add(skill_md, 'name', 'name is required')
    else:
        if len(name) > MAX_NAME or not NAME_RE.match(name):
            add(skill_md, 'name', f'name {name!r} must be lowercase kebab-case, at most {MAX_NAME} chars')
        if name != skill_dir.name:
            add(skill_md, 'name-directory', f'name {name!r} does not match directory {skill_dir.name!r}')
    description = front.get('description')
    if not isinstance(description, str) or not description.strip():
        add(skill_md, 'description', 'description is required')
    elif len(description) > MAX_DESCRIPTION:
        add(skill_md, 'description', f'description exceeds {MAX_DESCRIPTION} chars')
    compat = front.get('compatibility')
    if isinstance(compat, str) and len(compat) > MAX_COMPATIBILITY:
        add(skill_md, 'compatibility', f'compatibility exceeds {MAX_COMPATIBILITY} chars')

    root = skill_dir.resolve()
    for target in local_links(body):
        ref = (skill_dir / target).resolve()
        if not ref.is_relative_to(root):
            add(skill_md, 'reference', f'{target} points outside the skill directory')
        elif not ref.is_file():
            add(skill_md, 'reference', f'{target} does not exist')
        elif ref.suffix == '.md':
            for chained in local_links(ref.read_text(errors='replace')):
                if (ref.parent / chained).resolve().suffix == '.md':
                    add(ref, 'reference-depth', f'links to {chained}; references must be one level deep')

    for f in sorted(p for p in skill_dir.rglob('*') if p.is_file() and p.suffix in TEXT_SUFFIXES):
        content = f.read_text(errors='replace')
        for rule, pattern in FORBIDDEN.items():
            m = pattern.search(content)
            if m:
                add(f, rule, f'contains {m.group(0)!r}; read it from operator config at runtime')

    openai = skill_dir / 'agents' / 'openai.yaml'
    if openai.is_file():
        try:
            problems = codex_manifest_problems(parse_yaml_subset(openai.read_text()))
        except ValueError as e:
            problems = [str(e)]
        for problem in problems:
            add(openai, 'codex-manifest', problem)
    return out


CODEX_SECTIONS = {
    'interface': {'display_name', 'short_description', 'icon_small', 'icon_large', 'brand_color', 'default_prompt'},
    'dependencies': {'tools'},
    'policy': {'allow_implicit_invocation'},
}


def codex_manifest_problems(doc) -> list[str]:
    if not isinstance(doc, dict):
        return ['openai.yaml must be a mapping']
    out = [f'unknown top-level key {k!r}' for k in doc if k not in CODEX_SECTIONS]
    for section, fields in CODEX_SECTIONS.items():
        body = doc.get(section)
        if body is None:
            continue
        if not isinstance(body, dict):
            out.append(f'{section} must be a mapping')
            continue
        out += [f'unknown key {section}.{k}' for k in body if k not in fields]
    interface = doc.get('interface') if isinstance(doc.get('interface'), dict) else {}
    out += [f'interface.{k} must be a string' for k, v in interface.items() if not isinstance(v, str)]
    policy = doc.get('policy') if isinstance(doc.get('policy'), dict) else {}
    if 'allow_implicit_invocation' in policy and not isinstance(policy['allow_implicit_invocation'], bool):
        out.append('policy.allow_implicit_invocation must be true or false')
    deps = doc.get('dependencies') if isinstance(doc.get('dependencies'), dict) else {}
    tools = deps.get('tools', [])
    if not isinstance(tools, list):
        return out + ['dependencies.tools must be a list']
    for n, tool in enumerate(tools):
        if not isinstance(tool, dict) or tool.get('type') != 'mcp' or not isinstance(tool.get('value'), str):
            out.append(f'dependencies.tools[{n}] needs type "mcp" and a string value')
    return out


def _check_plugin(manifest: Path) -> list[Violation]:
    try:
        data = json.loads(manifest.read_text())
    except ValueError as e:
        return [Violation(str(manifest), 'plugin-manifest', f'invalid JSON: {e}')]
    if not isinstance(data, dict):
        return [Violation(str(manifest), 'plugin-manifest', 'must be a JSON object')]
    out = []
    name = data.get('name')
    if not isinstance(name, str) or not NAME_RE.match(name):
        out.append(Violation(str(manifest), 'plugin-manifest', 'name must be lowercase kebab-case'))
    skills = data.get('skills')
    for entry in [skills] if isinstance(skills, str) else (skills or []):
        if not (manifest.parent.parent / entry).exists():
            out.append(Violation(str(manifest), 'plugin-manifest', f'skills path {entry} does not exist'))
    return out


def find_skills(path: Path) -> list[Path]:
    if (path / SKILL_FILE).is_file():
        return [path]
    base = path / 'skills' if (path / 'skills').is_dir() else path
    return sorted(p.parent for p in base.glob(f'*/{SKILL_FILE}'))


def validate(paths: list[Path]) -> Report:
    skills: list[Path] = []
    violations: list[Violation] = []
    for path in paths:
        skills += find_skills(path)
        manifest = path / '.claude-plugin' / 'plugin.json'
        if manifest.is_file():
            violations += _check_plugin(manifest)
    for skill in skills:
        violations += _check_skill(skill)
    return Report(len(skills), [str(s) for s in skills], violations)
