import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "skills"
SKILLS = sorted(d for d in SRC.iterdir() if (d / "SKILL.md").exists())


def test_skills_exist():
    assert SKILLS


@pytest.mark.parametrize("skill", SKILLS, ids=lambda d: d.name)
def test_frontmatter(skill):
    text = (skill / "SKILL.md").read_text()
    assert re.search(r"^name: (.+)$", text, re.M).group(1) == skill.name
    assert re.search(r"^description: (.+)$", text, re.M).group(1).strip()


@pytest.mark.parametrize("skill", SKILLS, ids=lambda d: d.name)
def test_relative_links_resolve(skill):
    for md in skill.rglob("*.md"):
        text = md.read_text()
        targets = re.findall(r"\]\(([^)#]+)", text)
        targets += re.findall(r"`((?:scripts|clusters|references)/[^`<>* ]+)`", text)
        for target in targets:
            if "://" in target:
                continue
            assert (md.parent / target).exists() or (skill / target).exists(), (
                md,
                target,
            )
