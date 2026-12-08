"""Optional author-controlled enemy motivations; no new mechanical powers."""
from typing import Literal
from pydantic import Field
from schemas.gameplay import DomainModel


class EnemyBehavior(DomainModel):
    archetype: Literal['auto', 'beast', 'raider', 'guard', 'mindless', 'leader'] = 'auto'
    retreat_threshold: float | None = Field(default=None, ge=0, le=1, strict=True)
    never_surrender: bool = Field(default=False, strict=True)
    guard_radius: int = Field(default=3, ge=0, le=20, strict=True)
    # An authored NPC choice, not a rule that allies are automatically willing.
    stoneskin_willingness: Literal['refuse', 'same_side', 'any_caster'] = 'refuse'


def behavior_profile(actor: dict) -> dict:
    # Legacy/model-generated content is not author-validated. Invalid hints must
    # not prevent a saved encounter from continuing.
    try:
        profile = EnemyBehavior.model_validate(actor.get('ai_behavior') or {}).model_dump()
    except (ValueError, TypeError):
        profile = EnemyBehavior().model_dump()
    kind = str(actor.get('type') or '').lower()
    if profile['archetype'] == 'auto':
        intelligence = (actor.get('ability_scores') or {}).get('int', 0)
        intelligent = bool(actor.get('known_spells') or actor.get('prepared_spells')) or (isinstance(intelligence, (int, float)) and intelligence >= 8)
        profile['archetype'] = ('mindless' if kind in {'undead', 'construct', '不死生物', '构装体'} and not intelligent
            else 'beast' if kind in {'beast', '野兽'}
            else 'guard' if actor.get('tactical_role') == 'defender' else 'raider')
    if profile['retreat_threshold'] is None:
        profile['retreat_threshold'] = {'beast': .3, 'raider': .3, 'guard': .15, 'mindless': 0, 'leader': .2}[profile['archetype']]
    hp_max = actor.get('hp_max') or (actor.get('derived') or {}).get('hp_max') or 1
    profile['phase'] = 'bloodied' if profile['archetype'] == 'leader' and actor.get('hp_current', hp_max) / hp_max <= .5 else 'steady'
    return profile
