"""Limited 2014 metamagic: validate at proposal, spend once at confirmation."""
from fastapi import HTTPException

EXTENDED_SPELLS = {'Guidance', 'Resistance', 'Bless', 'Hold Person', 'Entangle', 'Web',
                   'Faerie Fire', 'Blindness/Deafness', 'Fear', 'Silence', 'Hex', "Hunter's Mark", 'Divine Favor', 'Bane'}


def points(character):
    resources = getattr(character, 'class_resources', None) or {}
    level = int(getattr(character, 'level', 1) or 1)
    return max(0, int(resources.get('sorcery_points', level if level >= 2 else 0)))


def tune_spell(character, spell, option=None):
    from services.dnd_rules import _normalize_class
    resources = getattr(character, 'class_resources', None) or {}
    if resources.get('wild_shape_active') and int(getattr(character, 'level', 1) or 1) < 18:
        raise HTTPException(400, '野性变身中不能施法，请先恢复原形。')
    if not option:
        return spell
    if _normalize_class(getattr(character, 'char_class', '')) != 'Sorcerer' or int(character.level) < 3:
        raise HTTPException(400, '超魔需要术士 3 级。')
    if option not in {'quickened', 'extended'}:
        raise HTTPException(400, '此超魔选项尚未支持。')
    from services.metamagic_learning_service import require_known
    require_known(character, option)
    cost = 2 if option == 'quickened' else 1
    if points(character) < cost:
        raise HTTPException(400, f'需要 {cost} 点术法点。')
    tuned = dict(spell)
    if option == 'quickened':
        from services.combat_spell_roll_service import spell_action_cost
        if spell_action_cost(spell) != 'action':
            raise HTTPException(400, '瞬发只适用于施法时间为一个动作的法术。')
        tuned['casting_time'] = 'bonus_action'
    else:
        from services.combat_spell_effect_service import resolve_spell_condition_duration
        if spell.get('name_en') not in EXTENDED_SPELLS:
            raise HTTPException(400, '此法术尚未接入延时超魔的持续效果。')
        rounds = resolve_spell_condition_duration(spell['name_en'], spell)
        if rounds is None or rounds < 10:
            raise HTTPException(400, '延时需要至少持续一分钟的法术。')
        tuned['_metamagic_duration'] = min(14400, rounds * 2)
    return tuned


def spend_metamagic(character, option):
    if not option:
        return
    resources = dict(character.class_resources or {})
    resources['sorcery_points'] = points(character) - (2 if option == 'quickened' else 1)
    character.class_resources = resources
