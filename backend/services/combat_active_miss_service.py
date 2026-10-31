"""Keep a missed active attack open until its Riposte and child choices finish."""
from copy import deepcopy
from contextlib import nullcontext

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned, combat_revision_after_commit

FRAME = 'pending_active_miss'


async def stage_active_miss(db, *, session, combat, character, pending, origin, receipts=()):
    if pending.get('hit') or pending.get('target_is_enemy') or pending.get('is_ranged'):
        return None
    target = await db.get(Character, pending['target_id'])
    if not target or str(target.session_id) != str(session.id):
        return None
    from services.combat_riposte_service import offer_riposte
    prompt = await offer_riposte(db, session, combat, target, attacker_id=character.id,
        attacker_name=character.name, attack=pending['attack_roll'], is_ranged=False,
        active_miss_owner_id=str(character.id))
    if not prompt:
        return None
    state = get_turn_state(combat, character.id)
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending': deepcopy(pending), 'origin': deepcopy(origin),
        'receipts': [{**deepcopy(item), 'actor_id': str(character.id)} for item in receipts]}
    save_turn_state(combat, character.id, state)
    return prompt


def public_miss_state(state):
    frame = state.get(FRAME)
    result = {key: value for key, value in state.items() if key not in {FRAME, 'ready_trigger_decision', 'opportunity_trigger_decision', 'movement_attack_continuation', 'movement_attack_aftermath', 'pending_movement_push', 'pending_movement_maneuvering'}}
    if frame:
        result['pending_attack_intent'] = deepcopy(frame['origin']['payload'])
        result['pending_attack'] = {**deepcopy(frame['pending']), 'pending_save': True, 'pending_riposte': True}
    return result


async def finish_active_miss(db, *, session_id, req, user_id, resolve_reaction, saved_defense=False):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_move_continuation_service import public_move_state
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.combat_riposte_service import refresh_riposte_receipt
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    if not saved_defense and combat:
        from services.riposte_defense_counterspell_service import owns_defense_request
        if await owns_defense_request(db, session, combat, get_turn_state(combat, req.character_id), req):
            return await resolve_reaction(session_id, req, db, user_id)
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME)] if combat else []
    if not frames:
        return await resolve_reaction(session_id, req, db, user_id)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = None if saved_defense else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    actor_id, frame = frames[0]
    if req.pending_spell_id or req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat):
        raise HTTPException(409, '原未命中攻击所属战斗或回合已改变，请刷新。')
    actor, target = await db.get(Character, actor_id), await db.get(Character, frame['pending']['target_id'])
    if any(entity is None or str(entity.session_id) != str(session.id) for entity in (actor, target)):
        raise HTTPException(409, '原攻击参与者已不属于当前战役。')
    saved_check = get_turn_state(combat, req.character_id).get('pending_indomitable') or {}
    check_origin = (((saved_check.get('continuation') or {}).get('pending_hit') or {}).get('riposte_origin') or {}).get('key')
    from services.state_revision_service import COMBAT_BATCH_KEY
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await resolve_reaction(session_id, req, db, user_id)
        frame = deepcopy(get_turn_state(combat, actor_id)[FRAME])
        frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        projected = await project_pending_reactions(db, combat)
        prompts = [state[name] for state in projected.values() for name in
            ('pending_riposte', 'pending_weapon_dice', 'pending_protection', 'pending_attack_reaction', 'pending_spell_reaction', 'pending_indomitable', 'pending_reaction_save')
            if state.get(name)]
        prompt = next((item for item in prompts if item.get('reactor_character_id') == req.character_id), None)
        prompt = prompt or next(iter(prompts), None)
        state = get_turn_state(combat, actor_id)
        if prompts:
            state[FRAME] = frame
        else:
            state.pop(FRAME, None)
        save_turn_state(combat, actor_id, state)
        over, outcome = False, None
        if not prompts:
            over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
                enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        waiting = {'pending_save': bool(prompts), 'pending_riposte': bool(prompts), 'reaction_prompt': prompt,
            'pending_counterspell': bool(prompt and prompt.get('instant_spell_id')),
            'attack_roll_resumed': True,
            'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
            'combat_over': over, 'outcome': outcome}
        origin = frame['origin']
        record = combat_receipt(session, origin['key'])
        root = {**deepcopy(record.response), **waiting, 'actor_state': build_character_target_state(actor),
            'target_state': build_character_target_state(target), 'turn_state': public_move_state(get_turn_state(combat, actor_id)),
            'class_resources': dict(actor.class_resources or {}), 'attacks_made': get_turn_state(combat, actor_id).get('attacks_made', 0)}
        root['pending_attack'] = root['turn_state'].get('pending_attack')
        if not prompts:
            root['narration'] = f'{actor.name}对{target.name}的原攻击未命中，反击及后续选择已完成。'
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=actor_id,
            payload=origin['payload'], response=root)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        for origin in frame['receipts']:
            record = combat_receipt(session, origin['key'])
            if not record or record.response is None:
                continue
            effect = record.response.get('reaction_effect') or {}
            if effect.get('reaction_type') == 'riposte':
                await refresh_riposte_receipt(db, session, combat,
                    {**origin, 'target_id': effect['target_id']}, reactor_id=req.character_id,
                    concentration_check=response.get('concentration_check') if check_origin == origin['key'] else None,
                    settled=settled)
                record = combat_receipt(session, origin['key'])
            child_actor = await db.get(Character, origin['actor_id'])
            child = {**deepcopy(record.response), **waiting,
                'turn_state': public_move_state(get_turn_state(combat, origin['actor_id'])),
                'actor_state': build_character_target_state(child_actor),
                'class_resources': dict(child_actor.class_resources or {})}
            if 'pending_attack' in child:
                child['pending_attack'] = child['turn_state'].get('pending_attack')
            if isinstance((child.get('reaction_effect') or {}).get('class_resources'), dict):
                child['reaction_effect']['class_resources'] = dict(child_actor.class_resources or {})
            saved_target = (child.get('target_state') or {}).get('target_id')
            if saved_target in {str(actor.id), str(target.id)}:
                entity = actor if saved_target == str(actor.id) else target
                child['target_state'] = {**child['target_state'], **build_character_target_state(entity)}
            if not prompts and (child.get('reaction_effect') or {}).get('reaction_type') == 'riposte':
                effect = child['reaction_effect']
                if effect.get('incoming_attack'):
                    child['narration'] = f'{child_actor.name}的反击已结算，造成{effect["damage"]}点伤害。'
            remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                actor_id=origin['actor_id'], payload=origin['payload'], response=child)
            if origin['key'] == key:
                response = child
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction', actor_id=req.character_id,
        narration=response.get('narration'), reaction_type=req.reaction_type, reaction_prompt=prompt,
        pending_save=bool(prompts), pending_riposte=bool(prompts), reaction_effect=response.get('reaction_effect'),
        dice_result=response.get('dice_result'), actor_state=response.get('actor_state'), target_state=response.get('target_state'),
        combat_over=over, outcome=outcome), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
