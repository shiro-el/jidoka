from pathlib import Path

from support.skills import assert_skill_contract

from jidoka import skill_validator

REPO_ROOT = Path(__file__).resolve().parents[1]
IE_LAB_DIR = REPO_ROOT / 'skills' / 'ie-lab'


def test_ie_lab_passes_contract_and_links_all_references(cli):
    """Catches ie-lab drifting over size budget, leaving orphan reference files, or breaking 1-hop links."""
    assert_skill_contract(IE_LAB_DIR)
    report = cli.ok('validate-skills', IE_LAB_DIR).json
    assert report['inspected'] == 1
    assert report['violations'] == []

    skill_md = IE_LAB_DIR / 'SKILL.md'
    raw = skill_md.read_bytes()
    assert len(raw) <= skill_validator.MAX_SKILL_BYTES

    parsed = skill_validator.split_frontmatter(raw.decode('utf-8'))
    assert parsed is not None
    front, body = parsed
    assert front['name'] == 'ie-lab'

    linked_refs = set(skill_validator.local_links(body))
    actual_refs = {
        f'references/{p.name}'
        for p in (IE_LAB_DIR / 'references').glob('*.md')
        if not p.name.endswith('.ko.md')
    }
    assert linked_refs == actual_refs, f'linked refs {linked_refs} != actual refs {actual_refs}'
