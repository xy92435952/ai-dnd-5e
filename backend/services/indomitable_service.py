"""2014 Fighter failed-save rerolls; a choice, without an action/reaction cost."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.class_resource_rules import get_indomitable_uses
from services.dnd_rules import _normalize_class

PENDING_INDOMITABLE = 'pending_indomitable'


def indomitable_remaining(character):
    read = character.get if isinstance(character, dict) else lambda k, d=None: getattr(character, k, d)
    maximum = get_indomitable_uses(int(read('level', 1))) if _normalize_class(read('char_class', '')) == 'Fighter' else 0
    value = (read('class_resources', {}) or {}).get('indomitable_remaining', maximum)
    try:
        return max(0, min(maximum, int(value)))
    except (TypeError, ValueError):
        return 0


def can_reroll_save(character, save, *, death_save=False):
    failed = (save.get('d20') == 1 or not save.get('success')) if death_save else not save.get('success')
    has_two = bool(save.get('advantage')) != bool(save.get('disadvantage'))
    recorded_other = isinstance(save.get('other_roll'), int) and 1 <= save['other_roll'] <= 20
    return bool(failed and not save.get('auto_fail') and not save.get('indomitable')
        and (not has_two or recorded_other) and indomitable_remaining(character))


def maybe_auto_reroll_save(character, save, *, session=None, is_enemy=False, roller=None):
    """Only AI-controlled defenders choose automatically; human saves need a prompt."""
    if not can_reroll_save(character, save):
        return save
    if not is_enemy:
        if session is None or isinstance(character, dict):
            return save
        from services.character_control_service import is_ai_controlled
        if not is_ai_controlled(session, character):
            return save
    return reroll_failed_save(character, save, roller=roller)


def validate_reroll_die(save, reroll_die):
    has_two = bool(save.get('advantage')) != bool(save.get('disadvantage'))
    if reroll_die not in {None, 'used', 'other'} or (reroll_die == 'other' and not has_two):
        raise HTTPException(400, '请选择这次豁免实际掷出的d20。')


def reroll_failed_save(character, save, *, roller=None, death_save=False, reroll_die=None):
    from services.dnd_rules import roll_dice
    if not can_reroll_save(character, save, death_save=death_save):
        raise HTTPException(400, '本次豁免无法使用不屈，或剩余次数不足。')
    advantage, disadvantage = bool(save.get('advantage')), bool(save.get('disadvantage'))
    has_two = advantage != disadvantage
    validate_reroll_die(save, reroll_die)
    # AI and older clients choose the lower original die, which never reduces
    # the chance of success relative to replacing the higher one. New UI lets
    # the player explicitly select either die. Only ONE new d20 is rolled.
    selected = reroll_die or ('other' if has_two and save['other_roll'] < save['d20'] else 'used')
    retained = (save['other_roll'] if selected == 'used' else save['d20']) if has_two else None
    roller = roller or roll_dice
    rolls = [int(roller('1d20')['total'])]
    pair = [rolls[0], retained] if has_two else rolls
    d20 = (max(pair) if advantage else min(pair)) if has_two else rolls[0]
    other = (retained if d20 == rolls[0] else rolls[0]) if has_two else None
    total = d20 + int(save.get('total', save['d20'])) - int(save['d20'])
    succeeded = total >= int(save.get('dc', 10))
    if death_save:
        succeeded = d20 != 1 and (d20 == 20 or succeeded)
    remaining = indomitable_remaining(character) - 1
    resources = dict(character.get('class_resources', {}) if isinstance(character, dict) else character.class_resources or {})
    resources['indomitable_remaining'] = remaining
    if isinstance(character, dict):
        character['class_resources'] = resources
    else:
        character.class_resources = resources
        if hasattr(character, '_sa_instance_state'):
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(character, 'class_resources')
    result = {**deepcopy(save), 'd20': d20, 'total': total, 'success': succeeded,
        'other_roll': other,
        'indomitable': {'original_d20': save['d20'], 'original_total': save.get('total'),
            'original_other_roll': save.get('other_roll'), 'rerolled_die': selected,
            'retained_roll': retained, 'rolled_result': rolls[0], 'rolls': rolls, 'uses_remaining': remaining}}
    if result.get('bardic_inspiration'):
        result['bardic_inspiration'] = {**result['bardic_inspiration'],
            'total_before': total - result['bardic_inspiration']['roll'], 'total_after': total}
    return result


def build_indomitable_prompt(character, combat, save, *, context, continuation):
    remaining = indomitable_remaining(character)
    cost = f'消耗1次不屈（剩余{remaining}次）；不消耗动作或反应'
    options = [{'type': 'indomitable', 'label': '不屈：重掷豁免', 'character_id': str(character.id), 'cost': cost}]
    detail = '可以使用不屈重掷，必须采用新结果。'
    if bool(save.get('advantage')) != bool(save.get('disadvantage')):
        choices = [('used', save['d20']), ('other', save['other_roll'])]
        recommended = min(choices, key=lambda pair: pair[1])[0]
        options = [{'type': 'indomitable', 'indomitable_die': which,
            'label': f'重掷{"采用的" if which == "used" else "另一颗"}d20（{value}）' + (' · 建议' if which == recommended else ''),
            'character_id': str(character.id), 'cost': cost} for which, value in choices]
        detail = f'本次有{"优势" if save.get("advantage") else "劣势"}，两颗d20为{save["d20"]}、{save["other_roll"]}；选一颗重掷，保留另一颗，再按原优势或劣势取结果。'
    return {'pending_reaction_id': f'save_{uuid4().hex}', 'combat_id': str(combat.id),
        'trigger': 'failed_saving_throw', 'resolution_stage': 'before_save_effect', 'can_react': True,
        'reactor_character_id': str(character.id), 'reactor_name': character.name,
        'target_id': str(character.id), 'save_result': deepcopy(save), 'continuation': continuation,
        'context': f'{context}失败（d20={save["d20"]}，总值{save["total"]}）。{detail}', 'options': options}
