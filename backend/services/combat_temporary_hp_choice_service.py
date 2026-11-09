"""Recipient decisions for a paid temporary-HP grant; parent owns its transaction.

This service does not spend resources, consume a reaction, commit, broadcast or
resume a cast. Only the parent may finish and clear its own continuation.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_to_character, build_character_target_state,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_temporary_hp

KEY = 'pending_temporary_hp_choice'
FRAME = 'pending_temporary_hp_resolution'
REPLACE = 'temporary_hp_replace'
_POOL_FIELDS = ('temporary_hp', 'temp_hp', 'temporary_hp_source',
    'armor_of_agathys_active', 'armor_of_agathys_damage', 'armor_of_agathys_spell_level')
_SOURCE_NAMES = {'armor_of_agathys': '艾嘉西斯之铠', 'rally': '振奋', 'generic': '临时生命'}


def _conflict():
    raise HTTPException(409, '临时生命选择已变化，请刷新。')


def _grant(value):
    fields = {'version', 'kind', 'amount', 'retaliation_damage', 'spell_level', 'duration_rounds'}
    if (not isinstance(value, dict) or set(value) != fields
            or type(value['version']) is not int or value['version'] != 1
            or value['kind'] != 'armor_of_agathys'
            or any(type(value[key]) is not int or value[key] <= 0
                   for key in ('amount', 'retaliation_damage', 'spell_level', 'duration_rounds'))
            or value['spell_level'] > 9
            or value['amount'] != 5 * value['spell_level']
            or value['retaliation_damage'] != value['amount']):
        _conflict()
    return deepcopy(value)


def armor_of_agathys_grant(*, spell_level, duration_rounds=600):
    """Capture the current implemented bundle once, before its recipient chooses."""
    if type(spell_level) is not int:
        _conflict()
    return _grant({'version': 1, 'kind': 'armor_of_agathys', 'spell_level': spell_level,
        'amount': 5 * spell_level, 'retaliation_damage': 5 * spell_level,
        'duration_rounds': duration_rounds})


def _pool(character):
    resources = character.class_resources or {}
    durations = character.condition_durations or {}
    return {'resources': deepcopy({key: resources[key] for key in _POOL_FIELDS if key in resources}),
        'conditions': [value for value in (character.conditions or []) if value == 'armor_of_agathys'],
        'durations': deepcopy({key: durations[key] for key in ('armor_of_agathys',) if key in durations})}


def offer_temporary_hp_choice(combat, *, source_id, source_name, target, grant):
    """Stage a paid human grant; leave the old pool and all parent fields intact."""
    grant = _grant(grant)
    before = get_temporary_hp(target)
    state = get_turn_state(combat, target.id)
    if before <= 0 or not source_id or state.get(KEY) or state.get(FRAME):
        _conflict()
    source = (target.class_resources or {}).get('temporary_hp_source', 'generic')
    old_name = _SOURCE_NAMES.get(source, source)
    new_name = _SOURCE_NAMES[grant['kind']]
    pending_id = str(uuid4())
    prompt = {'trigger': 'temporary_hp_choice', 'can_react': True,
        'pending_reaction_id': pending_id, 'combat_id': str(combat.id),
        'reactor_character_id': str(target.id), 'reactor_name': target.name,
        'target_id': str(source_id), 'old_temporary_hp': before,
        'new_temporary_hp': grant['amount'], 'old_source': source, 'old_source_name': old_name,
        'context': f'{source_name}的{new_name}给予{grant["amount"]}点临时生命。你已有{before}点（{old_name}）。两者不叠加；保留旧池会保留原来源效果，替换会结束旧池绑定效果。不消耗反应。',
        'options': [{'type': REPLACE, 'label': f'替换为{new_name}：{grant["amount"]}点临时生命',
            'cost': '不消耗反应', 'character_id': str(target.id), 'target_id': str(source_id)}]}
    state[KEY] = deepcopy(prompt)
    state[FRAME] = {'version': 1, 'combat_id': str(combat.id), 'recipient_id': str(target.id),
        'source_id': str(source_id), 'pending_reaction_id': pending_id,
        'turn_token': turn_token(combat), 'before': before, 'old_pool': _pool(target), 'grant': grant}
    save_turn_state(combat, target.id, state)
    return prompt


def bind_temporary_hp_origin(combat, target_id, origin):
    state = get_turn_state(combat, target_id)
    if not state.get(KEY) or not state.get(FRAME) or not isinstance(origin, dict) or not origin:
        _conflict()
    state[FRAME] = {**state[FRAME], 'origin': deepcopy(origin)}
    save_turn_state(combat, target_id, state)


def accept_temporary_hp_choice(combat, character, req):
    """Validate and return a decision, without applying HP or removing any frame."""
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(KEY) or {}, state.get(FRAME) or {}
    if (not isinstance(frame, dict) or not isinstance(prompt, dict)
            or type(frame.get('version')) is not int or frame.get('version') != 1
            or frame.get('recipient_id') != str(character.id)
            or str(getattr(req, 'character_id', '')) != str(character.id)
            or frame.get('combat_id') != str(combat.id) or req.combat_id != str(combat.id)
            or not frame.get('pending_reaction_id')
            or req.pending_reaction_id != frame.get('pending_reaction_id')
            or prompt.get('pending_reaction_id') != frame.get('pending_reaction_id')
            or prompt.get('reactor_character_id') != str(character.id)
            or turn_token(combat) != frame.get('turn_token')
            or getattr(req, 'pending_spell_id', None)
            or req.reaction_type not in {REPLACE, 'decline'}
            or req.target_id not in {None, frame.get('source_id')}
            or not isinstance(frame.get('origin'), dict) or not frame['origin']):
        _conflict()
    grant = _grant(frame.get('grant'))
    replace = req.reaction_type == REPLACE
    if replace and _pool(character) != frame.get('old_pool'):
        raise HTTPException(409, '原临时生命池已变化，请保留当前生命池后继续。')
    return {'choice': 'replace' if replace else 'keep', 'grant': grant,
        'origin': deepcopy(frame['origin']), 'source_id': frame['source_id'],
        'recipient_id': str(character.id), 'pending_reaction_id': frame['pending_reaction_id'],
        'before': get_temporary_hp(character), 'old_pool': deepcopy(frame['old_pool'])}


def apply_temporary_hp_choice(character, decision):
    """Apply the accepted bundle inside the original parent's transaction."""
    grant = _grant(decision.get('grant'))
    if decision.get('recipient_id') != str(character.id) or decision.get('choice') not in {'keep', 'replace'}:
        _conflict()
    before = get_temporary_hp(character)
    replace = decision['choice'] == 'replace'
    if replace:
        if _pool(character) != decision.get('old_pool'):
            raise HTTPException(409, '原临时生命池已变化，请保留当前生命池后继续。')
        state = apply_armor_of_agathys_to_character(character,
            spell_level=grant['spell_level'], duration_rounds=grant['duration_rounds'],
            replace_if_higher=False)
    else:
        state = build_character_target_state(character)
    return {**state, 'temporary_hp_before': before, 'temporary_hp_after': get_temporary_hp(character),
        'temporary_hp_granted': grant['amount'] if replace else 0,
        'temporary_hp_rule': 'recipient_choice', 'temporary_hp_choice': decision['choice']}


def complete_temporary_hp_choice(combat, target_id, pending_reaction_id):
    """Parent calls this only after its original cast has successfully finished."""
    state = get_turn_state(combat, target_id)
    if (state.get(KEY) or {}).get('pending_reaction_id') != pending_reaction_id:
        _conflict()
    if (state.get(FRAME) or {}).get('pending_reaction_id') != pending_reaction_id:
        _conflict()
    state.pop(KEY)
    state.pop(FRAME)
    save_turn_state(combat, target_id, state)
