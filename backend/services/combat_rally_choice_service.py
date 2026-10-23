"""Recipient-owned temporary HP choice; the originating Rally is already paid."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_temporary_hp, grant_temporary_hp
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

KEY = 'pending_rally_choice'
FRAME = 'pending_rally_resolution'


def offer_rally_choice(combat, actor, target, amount, payload):
    before = get_temporary_hp(target)
    source = (target.class_resources or {}).get('temporary_hp_source', 'generic')
    source_name = {'armor_of_agathys': '艾嘉西斯之铠', 'rally': '振奋', 'generic': '临时生命'}.get(source, source)
    prompt = {'trigger': 'temporary_hp_choice', 'can_react': True,
        'pending_reaction_id': str(uuid4()), 'combat_id': str(combat.id),
        'reactor_character_id': str(target.id), 'reactor_name': target.name,
        'target_id': str(actor.id), 'old_temporary_hp': before, 'new_temporary_hp': amount,
        'old_source': source, 'old_source_name': source_name,
        'context': f'{actor.name}的振奋给予{amount}点临时生命。你已有{before}点（{source_name}）。两者不叠加；保留旧池会保留原来源效果，替换会结束旧池绑定效果。不消耗反应。',
        'options': [{'type': 'rally_replace', 'label': f'替换为振奋：{amount}点临时生命',
            'cost': '不消耗反应', 'character_id': str(target.id), 'target_id': str(actor.id)}]}
    state = get_turn_state(combat, target.id)
    state[KEY] = prompt
    state[FRAME] = {'source_id': str(actor.id), 'turn_token': turn_token(combat),
        'amount': amount, 'before': before, 'source': source, 'response': deepcopy(payload)}
    save_turn_state(combat, target.id, state)
    return prompt


def bind_rally_origin(combat, target_id, key, payload):
    state = get_turn_state(combat, target_id)
    if state.get(FRAME):
        state[FRAME] = {**state[FRAME], 'origin': {'key': key, 'payload': payload}}
        save_turn_state(combat, target_id, state)


async def resolve_rally_choice(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(KEY) or {}, state.get(FRAME) or {}
    if (not prompt or not frame or req.combat_id != str(combat.id)
            or req.pending_reaction_id != prompt.get('pending_reaction_id')
            or turn_token(combat) != frame['turn_token'] or req.pending_spell_id
            or req.reaction_type not in {'rally_replace', 'decline'}
            or req.target_id not in {None, frame['source_id']}):
        raise HTTPException(409, '临时生命选择已变化，请刷新。')
    replace = req.reaction_type == 'rally_replace'
    before = get_temporary_hp(character)
    if replace and (before != frame['before'] or (character.class_resources or {}).get(
            'temporary_hp_source', 'generic') != frame['source']):
        raise HTTPException(409, '原临时生命池已变化，请保留当前生命池后继续。')
    if replace:
        grant_temporary_hp(character, frame['amount'], source='rally', replace_if_higher=False)
        flag_modified(character, 'class_resources')
        flag_modified(character, 'condition_durations')
    state.pop(KEY)
    state.pop(FRAME)
    save_turn_state(combat, character.id, state)
    target_state = {**build_character_target_state(character), 'temporary_hp_before': before,
        'temporary_hp_after': get_temporary_hp(character), 'temporary_hp_granted': frame['amount'] if replace else 0,
        'temporary_hp_rule': 'recipient_choice', 'temporary_hp_choice': 'replace' if replace else 'keep'}
    narration = f'{character.name}' + (f'选择替换为振奋的{frame["amount"]}点临时生命。' if replace else '保留原有临时生命及其来源效果。')
    revision = combat_revision_after_commit(db, session)
    response = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'reaction_resolved': True, 'pending_reaction_id': req.pending_reaction_id,
        'combat_id': str(combat.id), 'combat_revision': revision, 'reaction_prompt': None,
        'target_state': target_state, 'actor_state': target_state, 'turn_state': state,
        'narration': narration, 'reaction_effect': {'temporary_hp_choice': target_state},
        'dice_result': {'type': 'temporary_hp_choice', 'target_state': target_state}}
    origin = frame.get('origin')
    if origin:
        original = {**frame['response'], 'target_state': target_state, 'pending_maneuver': False,
            'reaction_prompt': None, 'combat_id': str(combat.id), 'combat_revision': revision, 'narration': narration}
        original['special_action'] = original['dice_result'] = {**original['dice_result'], 'target_state': target_state}
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=frame['source_id'], payload=origin['payload'], response=original)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        target_id=str(character.id), target_state=target_state, narration=narration,
        reaction_type=req.reaction_type, reaction_resolved=True, reaction_prompt=None), db=db)
    return response
