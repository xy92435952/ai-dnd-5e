"""Limited 2014 metamagic: validate at proposal, spend once at confirmation."""
from fastapi import HTTPException

from services.spell_component_service import field

ROLL_ORIGINS = {'subtle': 'subtle_roll_origin', 'distant': 'distant_roll_origin', 'twinned': 'twinned_roll_origin'}
TWINNED_CURE_WOUNDS = '_twinned_cure_wounds'
DISTANT_TOUCH_RANGE_FT = 30

EXTENDED_SPELLS = {'Guidance', 'Resistance', 'Bless', 'Hold Person', 'Entangle', 'Web',
                   'Faerie Fire', 'Blindness/Deafness', 'Fear', 'Silence', 'Hex', "Hunter's Mark", 'Divine Favor', 'Bane', 'Disguise Self'}


def points(character):
    resources = field(character, 'class_resources') or {}
    level = int(field(character, 'level', 1) or 1)
    default = level if not isinstance(character, dict) and level >= 2 else 0
    return max(0, int(resources.get('sorcery_points', default)))


def metamagic_cost(option, spell_level=None):
    if option == 'twinned':
        if type(spell_level) is not int or not 0 <= spell_level <= 9:
            raise HTTPException(400, '孪生法术需要有效的施法环级。')
        return max(1, spell_level)
    return 2 if option == 'quickened' else 1


def require_metamagic_choice(character, option, *, spell_level=None):
    from services.dnd_rules import _normalize_class
    resources = field(character, 'class_resources') or {}
    level = int(field(character, 'level', 1) or 1)
    if resources.get('wild_shape_active') and level < 18:
        raise HTTPException(400, '野性变身中不能施法，请先恢复原形。')
    if not option:
        return
    char_class = field(character, 'char_class', '')
    if _normalize_class(char_class) != 'Sorcerer' or level < 3:
        raise HTTPException(400, '超魔需要术士 3 级。')
    if option not in {'quickened', 'extended', 'subtle', 'distant', 'twinned'}:
        raise HTTPException(400, '此超魔选项尚未支持。')
    from services.metamagic_learning_service import known_options
    if (isinstance(character, dict) and 'metamagic_known' not in resources
            or option not in known_options(char_class, level, resources)):
        raise HTTPException(400, '尚未学习此超魔，请检查角色的已学选项。')
    cost = metamagic_cost(option, spell_level)
    if points(character) < cost:
        raise HTTPException(400, f'需要 {cost} 点术法点。')


def distant_touch_spell(spell):
    from services.combat_core_spell_service import is_cure_wounds

    if not is_cure_wounds(spell):
        raise HTTPException(400, '此动作法术尚未接入远程超魔。')
    return {**spell, 'range': DISTANT_TOUCH_RANGE_FT // 5}


def twinned_cure_wounds(spell):
    from services.combat_core_spell_service import is_cure_wounds

    if not is_cure_wounds(spell):
        raise HTTPException(400, '此法术尚未接入孪生超魔。')
    return {**spell, 'range': 1, TWINNED_CURE_WOUNDS: True}


def tune_spell(character, spell, option=None, *, spell_level=None):
    require_metamagic_choice(character, option, spell_level=spell_level)
    if not option:
        return spell
    if option == 'distant':
        return distant_touch_spell(spell)
    if option == 'twinned':
        return twinned_cure_wounds(spell)
    if option == 'subtle':
        from services.spell_component_service import subtle_spell_components
        subtle_spell_components(spell)
        return spell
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


def require_metamagic_roll_receipt(session, combat, caster_id, pending):
    """A persisted proposal can resolve only its originally declared metamagic."""
    modes = [name for name, key in ROLL_ORIGINS.items() if key in pending or pending.get('metamagic') == name]
    if not modes:
        return
    option = modes[0]
    origin = pending.get(ROLL_ORIGINS[option])
    from services.combat_command_service import combat_command_fingerprint, combat_receipt
    from services.combat_pending_spell_service import spell_proposal_id
    try:
        key, payload = origin['key'], origin['payload']
        record = combat_receipt(session, key)
        valid = (len(modes) == 1 and pending.get('metamagic') == payload.get('metamagic') == option
            and key == f"spell-roll:{payload['request_id']}"
            and record is not None and record.response is not None
            and record.combat_id == str(combat.id) and record.actor_character_id == str(caster_id)
            and record.fingerprint == combat_command_fingerprint(payload)
            and record.response.get('pending_spell_id') == spell_proposal_id(pending)
            and record.response.get('spell_level') == pending['spell_level'])
        if valid and option == 'twinned':
            valid = ((record.response.get('dice_result') or {}).get('spell_name') == pending['spell_name']
                and pending.get('target_ids') == payload.get('target_ids')
                and pending.get('artificer_action_source') == payload.get('spell_resource'))
    except (TypeError, KeyError, AttributeError):
        valid = False
    if not valid:
        label = {'subtle': '精妙', 'distant': '远程', 'twinned': '孪生'}[option]
        raise HTTPException(409, f'原{label}施法提议或超魔选择已改变，请刷新。')


def spend_metamagic(character, option, *, spell_level=None):
    if not option:
        return
    resources = dict(field(character, 'class_resources') or {})
    resources['sorcery_points'] = points(character) - metamagic_cost(option, spell_level)
    if isinstance(character, dict):
        character['class_resources'] = resources
    else:
        character.class_resources = resources
