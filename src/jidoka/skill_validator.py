import json
import re
import sqlite3
import tomllib
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path

SKILL_FILE = 'SKILL.md'
MAX_SKILL_BYTES = 20_000
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_COMPATIBILITY = 500
ALLOWED_FIELDS = frozenset({'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'})
SKILL_ADMIN_SUBCOMMANDS = frozenset({'install-skills', 'validate-skills'})
NAME_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
LINK_RE = re.compile(r'\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+"[^"]*")?\)(?:\s*§(\d+))?')
REF_DEF_RE = re.compile(r'^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?', re.M)
INLINE_REF_RE = re.compile(
    r'(?<![(/A-Za-z0-9_.-])'
    r'(references/[A-Za-z0-9_.-]+\.md)'
    r'(?:#([A-Za-z0-9_.-]+))?'
    r'(?:`?\s*§(\d+))?'
)
HEADING_RE = re.compile(r'^(#{1,6})\s+(.+?)\s*#*\s*$')
SECTION_NUM_RE = re.compile(r'^(\d+)\.(?:\s|$)')
FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})')
TOML_FENCE_RE = re.compile(r'```toml\s*\n(.*?)```', re.S)
TOML_SECTION_RE = re.compile(r'^\s*\[([a-z_][a-z0-9_]*)(?:\.|\])', re.M)
JIDOKA_BACKTICK_CMD_RE = re.compile(r'`jidoka\s+([a-z][a-z0-9-]+)(?:\s|`|$)')
JIDOKA_SHELL_CMD_RE = re.compile(r'^\s*jidoka\s+([a-z][a-z0-9-]+)(?:\s|$)', re.M)
SHELL_FENCE_RE = re.compile(r'```(?:sh|bash|shell)\s*\n(.*?)```', re.S)
CANONICAL_VIEW_RE = re.compile(r'\b(v_canonical_[a-z0-9_]+)\b')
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


def _strip_fenced_code(text: str) -> str:
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if fence_char is None:
                fence_char, fence_len = marker[0], len(marker)
                out.append('')
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and line[m.end():].strip() == '':
                fence_char, fence_len = None, 0
                out.append('')
                continue
        out.append('' if fence_char is not None else line)
    return '\n'.join(out)


def _slugify_heading(raw_title: str) -> str:
    title = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', raw_title)
    title = title.replace('`', '').replace('*', '')
    cleaned = re.sub(r'[^\w\s-]', '', title.lower()).strip()
    return cleaned.replace(' ', '-')


def heading_anchors_and_sections(text: str) -> tuple[set[str], set[int]]:
    anchors: set[str] = set()
    sections: set[int] = set()
    counts: dict[str, int] = {}
    for line in _strip_fenced_code(text).splitlines():
        m = HEADING_RE.match(line)
        if not m:
            continue
        title = m.group(2).strip()
        slug = _slugify_heading(title)
        if slug:
            seen = counts.get(slug, 0)
            counts[slug] = seen + 1
            anchors.add(slug if seen == 0 else f'{slug}-{seen}')
        sec = SECTION_NUM_RE.match(title)
        if sec:
            sections.add(int(sec.group(1)))
    return anchors, sections


def _split_target(raw_target: str) -> tuple[str, str | None]:
    if '#' in raw_target:
        path, anchor = raw_target.split('#', 1)
        return path, anchor or None
    return raw_target, None


def local_link_targets(text: str) -> list[tuple[str, str | None, int | None]]:
    out: list[tuple[str, str | None, int | None]] = []
    prose = _strip_fenced_code(text)
    for m in LINK_RE.finditer(prose):
        raw_target, sec = m.group(1), m.group(2)
        target, anchor = _split_target(raw_target)
        if target and not re.match(r'^[a-z][a-z0-9+.-]*:', target, re.I):
            out.append((target, anchor, int(sec) if sec else None))
    for m in REF_DEF_RE.finditer(prose):
        target, anchor = _split_target(m.group(1))
        if target and not re.match(r'^[a-z][a-z0-9+.-]*:', target, re.I):
            out.append((target, anchor, None))
    return out


def local_links(text: str) -> list[str]:
    return [target for target, _anchor, _sec in local_link_targets(text)]


def inline_reference_mentions(text: str) -> list[tuple[str, str | None, int | None]]:
    prose = _strip_fenced_code(text)
    masked = LINK_RE.sub(' ', prose)
    masked = REF_DEF_RE.sub(' ', masked)
    out: list[tuple[str, str | None, int | None]] = []
    for m in INLINE_REF_RE.finditer(masked):
        target, anchor, sec = m.group(1), m.group(2), m.group(3)
        out.append((target, anchor, int(sec) if sec else None))
    return out


def _registered_cli_subcommands() -> set[str]:
    from jidoka.cli import build_parser

    parser = build_parser()
    action = next(a for a in parser._actions if a.dest == 'command')
    return set(action.choices)


def _canonical_sql_symbols() -> tuple[dict[str, list[str]], set[str]]:
    telemetry_pkg = resources.files('jidoka.telemetry')
    schema_sql = telemetry_pkg.joinpath('schema.sql').read_text(encoding='utf-8')
    canonical_sql = telemetry_pkg.joinpath('canonical.sql').read_text(encoding='utf-8')
    conn = sqlite3.connect(':memory:')
    try:
        conn.execute("ATTACH DATABASE ':memory:' AS raw")
        conn.executescript(schema_sql)
        base_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        conn.executescript(canonical_sql)
        after_tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        canonical_tables = after_tables - base_tables
        views: dict[str, list[str]] = {}
        for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view' AND name LIKE 'v_canonical_%' ORDER BY name"
        ):
            cols = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
            views[name] = cols
        return views, canonical_tables
    finally:
        conn.close()


def _default_config_sections() -> set[str]:
    raw = resources.files('jidoka').joinpath('config.default.toml').read_text(encoding='utf-8')
    return set(tomllib.loads(raw).keys())


def _extract_jidoka_subcommands(text: str) -> set[str]:
    found = set(JIDOKA_BACKTICK_CMD_RE.findall(text))
    for blk in SHELL_FENCE_RE.findall(text):
        found.update(JIDOKA_SHELL_CMD_RE.findall(blk))
    return found


def _check_telemetry_schema_parity(ts_path: Path, text: str, registered_cmds: set[str],
                                   add) -> None:
    expected_cmds = registered_cmds - SKILL_ADMIN_SUBCOMMANDS
    doc_cmds = _extract_jidoka_subcommands(text)
    for cmd in sorted(expected_cmds - doc_cmds):
        add(ts_path, 'cli-drift', f'registered jidoka subcommand {cmd!r} is missing from telemetry-schema.md')

    views, canonical_tables = _canonical_sql_symbols()
    doc_views = set(CANONICAL_VIEW_RE.findall(text))
    for view in sorted(set(views) - doc_views):
        add(ts_path, 'schema-drift', f'canonical SQL view {view!r} is missing from telemetry-schema.md')
    for view in sorted(doc_views - set(views)):
        add(ts_path, 'schema-drift', f'documented view {view!r} does not exist in canonical.sql')

    lines = text.splitlines()
    for view, cols in sorted(views.items()):
        bullet = next((ln for ln in lines if f'**`{view}`**' in ln), None)
        if bullet is None:
            continue
        doc_cols = set(re.findall(r'`([a-z][a-z0-9_]*)`', bullet)) - {view}
        missing_cols = [c for c in cols if c not in doc_cols]
        if missing_cols:
            add(
                ts_path, 'schema-drift',
                f'view {view!r} is missing documented column(s): {", ".join(missing_cols)}',
            )

    for table in sorted(canonical_tables):
        if not re.search(rf'`{re.escape(table)}(?:\(|`)', text):
            add(ts_path, 'schema-drift', f'canonical SQL table {table!r} is missing from telemetry-schema.md')

    expected_sections = _default_config_sections()
    doc_sections: set[str] = set()
    for blk in TOML_FENCE_RE.findall(text):
        doc_sections.update(TOML_SECTION_RE.findall(blk))
    for sec in sorted(expected_sections - doc_sections):
        add(ts_path, 'config-drift', f'config section [{sec}] from config.default.toml is missing')
    for sec in sorted(doc_sections - expected_sections):
        add(ts_path, 'config-drift', f'documented config section [{sec}] does not exist in config.default.toml')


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
    heading_cache: dict[Path, tuple[set[str], set[int]]] = {}

    def get_headings(path: Path) -> tuple[set[str], set[int]]:
        resolved = path.resolve()
        if resolved not in heading_cache:
            heading_cache[resolved] = heading_anchors_and_sections(resolved.read_text(errors='replace'))
        return heading_cache[resolved]

    def verify_anchor_and_section(src: Path, target: str, ref: Path,
                                  anchor: str | None, sec: int | None) -> None:
        if ref.suffix != '.md':
            return
        if anchor is None and sec is None:
            return
        anchors, sections = get_headings(ref)
        if anchor is not None and anchor not in anchors:
            add(src, 'missing-anchor', f'{target}#{anchor} does not match any heading in {target}')
        if sec is not None and sec not in sections:
            add(src, 'missing-section', f'{target} §{sec} does not match any numbered section heading in {target}')

    linked_refs: set[Path] = set()
    checked_depth: set[Path] = set()
    for target, anchor, sec in local_link_targets(body):
        ref = (skill_dir / target).resolve()
        if not ref.is_relative_to(root):
            add(skill_md, 'reference', f'{target} points outside the skill directory')
        elif not ref.is_file():
            add(skill_md, 'reference', f'{target} does not exist')
        else:
            linked_refs.add(ref)
            verify_anchor_and_section(skill_md, target, ref, anchor, sec)
            if ref.suffix == '.md' and ref not in checked_depth:
                checked_depth.add(ref)
                for chained in local_links(ref.read_text(errors='replace')):
                    if (ref.parent / chained).resolve().suffix == '.md':
                        add(ref, 'reference-depth', f'links to {chained}; references must be one level deep')

    refs_dir = skill_dir / 'references'
    if refs_dir.is_dir():
        for ref_file in sorted(refs_dir.rglob('*.md')):
            if ref_file.resolve() not in linked_refs:
                rel = ref_file.relative_to(skill_dir).as_posix()
                add(ref_file, 'orphan-ref', f'{rel} is not linked from {SKILL_FILE}')

    registered_cmds = _registered_cli_subcommands()
    md_files = sorted(p for p in skill_dir.rglob('*.md') if p.is_file())
    for md_file in md_files:
        md_text = md_file.read_text(errors='replace')
        for target, anchor, sec in inline_reference_mentions(md_text):
            ref = (skill_dir / target).resolve()
            if not ref.is_relative_to(root):
                add(md_file, 'missing-ref', f'{target} points outside the skill directory')
            elif not ref.is_file():
                add(md_file, 'missing-ref', f'{target} does not exist')
            else:
                verify_anchor_and_section(md_file, target, ref, anchor, sec)

        for cmd in sorted(_extract_jidoka_subcommands(md_text) - registered_cmds):
            add(md_file, 'cli-drift', f'unknown jidoka subcommand {cmd!r}')

    ts_path = refs_dir / 'telemetry-schema.md'
    if ts_path.is_file():
        _check_telemetry_schema_parity(ts_path, ts_path.read_text(errors='replace'), registered_cmds, add)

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
