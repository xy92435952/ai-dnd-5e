"""Select only learnable entries from the same catalog used at creation."""
from functools import lru_cache
from itertools import islice

from services.artificer_spell_list_service import artificer_spell_entry, preparable_artificer_spells
from services.bard_spell_learning_service import bard_spell_details
from services.character_spell_service import _max_prepared_spells
from services.character_starting_spell_service import _max_leveled_spell_rank, starting_spell_counts
from services.dnd_rules import apply_racial_bonuses, get_spell_slots
from services.magical_secrets_learning_service import available_grants, choice_catalog
from services.spell_reference_service import SpellReferenceIndex
from services.spell_service import spell_service
from services.spell_source_policy_service import learning_source_error
from services.subclass_spell_service import cleric_domain_choices, ranger_bonus_choices
from services.third_caster_learning_service import assign_unrestricted_spells, school_is_allowed
from services.third_caster_service import is_third_caster, spell_list_class, third_caster_slots


@lru_cache(maxsize=1)
def _reviewed_choices():
    return tuple(spell for spell in choice_catalog()['spells'] if not spell['unavailable'])


def _secrets(cls, subclass, level, used, policy):
    grants = available_grants({'char_class': cls, 'subclass': subclass, 'level': level})
    selected = {}
    for key, grant in grants.items():
        choices = (s['name'] for s in _reviewed_choices() if s['name'] not in used
                   and 0 < s['level'] <= grant.max_spell_level and not learning_source_error([s['name']], policy))
        selected[key] = list(islice(choices, 2))
        used.update(selected[key])
    return selected or None


def starting_spells(cls, subclass, level, race, scores, policy):
    third = is_third_caster(cls, subclass, level)
    slots = third_caster_slots(level) if third else get_spell_slots(cls, level)
    rank = _max_leveled_spell_rank(slots)
    cantrip_count, spell_count = starting_spell_counts(cls, subclass, level)
    spell_cls = spell_list_class(cls, subclass, level)
    catalog = bard_spell_details(spell_service) if cls == 'Bard' else spell_service.get_for_class(spell_cls, rank)
    allowed = [s for s in catalog if s['level'] <= rank and not learning_source_error([s['name']], policy)]
    index = SpellReferenceIndex()
    if cls == 'Artificer':
        allowed = [s for s in allowed if artificer_spell_entry(s['name'], s).book in policy.allowed_books]
    # Prefer spells with implemented components. Arcane Tricksters always learn Mage Hand.
    allowed.sort(key=lambda s: (s.get('name_en') != 'Mage Hand' if third and cls == 'Rogue' else False,
                                not s.get('component_definition'), s['level']))
    cantrips = [s['name'] for s in allowed if s['level'] == 0][:cantrip_count]
    automatic = cleric_domain_choices(cls, subclass, level, index) | ranger_bonus_choices(cls, subclass, level, index)
    leveled = [s for s in allowed if s['level'] and s['name'] not in automatic]
    if third:
        leveled.sort(key=lambda s: not school_is_allowed(cls, s))
    known = [s['name'] for s in leveled[:spell_count]]
    result = {'cantrips': cantrips, 'known_spells': known}
    if third:
        result['unrestricted_spells'] = assign_unrestricted_spells(cls, level, known, catalog)
    if cls == 'Artificer':
        modifier = (apply_racial_bonuses(scores, race)['int'] - 10) // 2
        count = _max_prepared_spells(level=level, spell_modifier=modifier, cls_key=cls, preparation_type='prepared')
        prepared = preparable_artificer_spells(spell_service, level, policy)
        result.update(artificer_tool='smith', prepared_spells=prepared[:count], known_spells=[])

    used = set(cantrips + known)
    if race == '精灵' or subclass == 'Illusion':
        extra = [s['name'] for s in spell_service.get_cantrips_for_class('Wizard')
                 if s['name'] not in used and s.get('identity') and s.get('component_definition')
                 and not learning_source_error([s['name']], policy)]
        if race == '精灵':
            result['racial_cantrip'] = extra.pop(0)
            used.add(result['racial_cantrip'])
        if subclass == 'Illusion' and index.canonical('Minor Illusion') in used:
            result['illusion_cantrip'] = extra[0]
    if cls == 'Warlock' and level >= 3:
        result['tome_cantrips'] = [s['name'] for s in _reviewed_choices()
                                   if not s['level'] and s['name'] not in used
                                   and not learning_source_error([s['name']], policy)][:3]
    if cls == 'Bard':
        result['magical_secrets'] = _secrets(cls, subclass, level, used, policy)
    return result
