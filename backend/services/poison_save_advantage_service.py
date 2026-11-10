"""Verified 2014 poison defenses from actual identity or a paid antitoxin dose.

Callers supply an explicit poison-save context; CON alone is not sufficient.
Item duration uses the existing six-second condition clock. It is not a spell
source, cannot be dispelled, and does not cure an existing poisoned condition.
"""
from copy import deepcopy


CONDITION = 'antitoxin'
_DWARVES = {'dwarf', 'hill dwarf', 'mountain dwarf', '矮人', '丘陵矮人', '山地矮人'}
_STOUTS = {'stout halfling', 'strongheart halfling', '强魄半身人', '强心半身人'}


def _field(actor, name, default=None):
    return actor.get(name, default) if isinstance(actor, dict) else getattr(actor, name, default)


def racial_poison_resilience(actor):
    """Read saved race identity, never derived stats or an arbitrary trait claim."""
    race = str(_field(actor, 'race', '') or '').strip().casefold()
    if race in _DWARVES:
        return 'dwarven_resilience'
    if race in _STOUTS:
        return 'stout_resilience'
    return None


def _excluded_antitoxin_type(actor):
    from services.dnd_character_rules import _character_creature_type, _is_ordinary_healing_blocked_type
    from services.wild_shape_service import active_form
    # Supported current forms are beasts; ordinary equipment and old race stay
    # saved on the actor, so they cannot replace current creature-type facts.
    return not active_form(actor) and _is_ordinary_healing_blocked_type(_character_creature_type(actor))


def _duration(actor):
    if CONDITION not in (_field(actor, 'conditions', []) or []):
        return None
    value = (_field(actor, 'condition_durations', {}) or {}).get(CONDITION)
    if (not isinstance(value, dict) or type(value.get('version')) is not int
            or value['version'] != 1 or value.get('source_type') != 'item'
            or value.get('item_name') != 'Antitoxin'
            or type(value.get('rounds')) is not int or not 0 < value['rounds'] <= 600):
        return None
    return value


def poison_save_advantage_sources(actor):
    """A read-only list of reasons for an independently identified poison save."""
    racial = racial_poison_resilience(actor)
    sources = [racial] if racial else []
    if _duration(actor) and not _excluded_antitoxin_type(actor):
        sources.append(CONDITION)
    return sources


def apply_antitoxin(actor):
    from services.combat_concentration_effect_service import _conditions, _durations, _set_conditions, _set_durations
    if _excluded_antitoxin_type(actor):
        return {'benefit_applied': False, 'description': '解毒剂对亡灵和构装生物无益'}
    conditions, durations = _conditions(actor), _durations(actor)
    if CONDITION not in conditions:
        conditions.append(CONDITION)
    durations[CONDITION] = {'version': 1, 'source_type': 'item',
        'item_name': 'Antitoxin', 'rounds': 600}
    _set_conditions(actor, conditions)
    _set_durations(actor, durations)
    return {'benefit_applied': True, 'added_condition': CONDITION,
        'conditions': conditions, 'duration_rounds': 600,
        'description': '对毒素的豁免检定获得优势，持续1小时；不解除已有中毒'}


def advance_antitoxin_boundary(actor, *, elapsed_rounds, period=None, legacy=False):
    """Fill a missed actor tick at a shared round/final boundary exactly once.

Ordinary character end-turn/world ticks already age this item timer and record
their private period bookmark. A fresh verified dose is not an unknown legacy
source, even when the enclosing encounter predates period tracking.
"""
    from services.combat_concentration_effect_service import _conditions, _durations, _set_conditions, _set_durations
    from services.condition_period_service import previous_period, remember_period
    value = _duration(actor)
    if not value or elapsed_rounds <= 0:
        return []
    if period is not None and previous_period(actor, CONDITION, value, []) == period:
        return []
    updated = deepcopy(value)
    updated['rounds'] -= elapsed_rounds
    durations = _durations(actor)
    removed = []
    if updated['rounds'] <= 0:
        durations.pop(CONDITION, None)
        _set_conditions(actor, [value for value in _conditions(actor) if value != CONDITION])
        removed.append(CONDITION)
    else:
        durations[CONDITION] = updated
    _set_durations(actor, durations)
    remember_period(actor, CONDITION, durations.get(CONDITION), period)
    return removed
