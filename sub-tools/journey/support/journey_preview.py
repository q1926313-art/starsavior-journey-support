"""Localized potential skills linked to the selected Savior and Arcana."""

from functools import cache
import json
from pathlib import Path


Skill = tuple[int, str]
SOURCE = Path(__file__).resolve().with_name('journey-skill-sources.json')


@cache
def _skill_sources():
    source = json.loads(SOURCE.read_bytes())
    names = source['names']

    def expand(group):
        return {
            int(source_id): tuple((skill, names[str(skill)]) for skill in skills)
            for source_id, skills in source[group].items()
        }

    return source['build'], expand('saviors'), expand('arcana')


def selected_skills(
    data, unit_id: int | None, deck: tuple[int | None, ...]
) -> tuple[tuple[Skill, ...], tuple[Skill, ...], dict[int, tuple[int, ...]]]:
    """Return the two lists plus overlapping sources (0=Savior, 1–5=physical slots).

    The catalog has no account level or resonance, so the Savior row is the
    unit's native resonance progression, not a claim of currently unlocked skills.

    Card offers can depend on event branches or prerequisites. The table's
    LevelUpRoleType gates learning, not whether an Arcana event can offer it.
    """
    build, saviors, arcana = _skill_sources()
    if build != data['build']:
        raise ValueError('여정 잠재스킬 데이터 버전이 일치하지 않아요.')

    hero = saviors.get(unit_id, ())
    sources = {skill: [0] for skill, _ in hero}
    offers = {}
    for slot, card in enumerate(deck, 1):
        for skill, name in arcana.get(card, ()):
            offers[skill] = name
            sources.setdefault(skill, []).append(slot)
    overlaps = {skill: tuple(slots) for skill, slots in sources.items() if len(slots) > 1}
    return hero, tuple(offers.items()), overlaps
