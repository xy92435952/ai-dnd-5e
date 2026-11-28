"""Defer initiative across a Legendary Action at the end of another turn."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_legendary_action_service import (
    build_lair_action_prompt, build_legendary_action_prompt, should_prompt_lair_action_for_turn_advance,
)
from services.combat_turn_start_effect_service import save_turn_start_effects, turn_start_effects
from services.state_revision_service import combat_revision_after_commit

BOUNDARY = 'next_turn_after_legendary'


async def stage_legendary_turn_boundary(db, session, combat, *, next_index, round_started, origin,
        lair_order=None, lair_next_index=None, preserve_turn_states=None):
    from api.combat._shared import _set_active_ai_control_prompt
    from api.deps import entity_snapshot
    from services.character_roster import CharacterRoster

    turn_order = combat.turn_order
    if not turn_order:
        return None
    current_index = combat.current_turn_index or 0
    current = turn_order[current_index]
    state = session.game_state or {}
    enemies = deepcopy(state.get('enemies') or [])
    if not any(enemy.get('legendary_actions') for enemy in enemies):
        return None
    candidates = [
        entity_snapshot(character, is_enemy=False) for character in await CharacterRoster(db, session).party()
        if character and int(character.hp_current or 0) > 0
    ]
    if not candidates:
        return None
    # Keep an existing initiative-20 window from being replaced by a legendary one.
    target_round = int(combat.round_number or 1) + int(round_started)
    if (should_prompt_lair_action_for_turn_advance(lair_order or turn_order, current_index=current_index,
            next_index=lair_next_index if lair_next_index is not None else next_index, round_started=round_started)
            and target_round not in (int(state.get('lair_action_prompted_round') or 0),
                int(state.get('lair_action_used_round') or 0))
            and build_lair_action_prompt(state, enemies, round_number=target_round,
                trigger_entity_id=current['character_id'], trigger_entity_name=current.get('name'),
                positions=combat.entity_positions, target_candidates=candidates)):
        return None
    prompt = build_legendary_action_prompt(enemies, trigger_entity_id=current['character_id'],
        trigger_entity_name=current.get('name'), positions=combat.entity_positions, target_candidates=candidates)
    if not prompt:
        return None
    session.game_state = {**state, 'enemies': enemies}
    _set_active_ai_control_prompt(session, combat=combat, legendary_action_prompt=prompt)
    save_turn_start_effects(combat, **{BOUNDARY: {
        'window_id': prompt['window_id'], 'combat_id': str(combat.id), 'previous_turn_token': turn_token(combat),
        'next_index': next_index, 'next_actor': str(turn_order[next_index]['character_id']),
        'round_started': bool(round_started), 'origin': deepcopy(origin),
        'preserve_turn_states': deepcopy(preserve_turn_states),
    }})
    return prompt


async def finish_legendary_turn_boundary(db, session, combat, window_id, *, waiting=False):
    """Run the deferred start only when the precise boss window has finished."""
    saved = turn_start_effects(combat).get(BOUNDARY)
    if waiting or not saved or not session.combat_active or saved['window_id'] != window_id:
        return {}
    order = combat.turn_order or []
    index = saved['next_index']
    if (str(combat.id) != saved['combat_id'] or turn_token(combat) != saved['previous_turn_token']
            or not 0 <= index < len(order) or str(order[index]['character_id']) != saved['next_actor']):
        raise HTTPException(409, '传奇动作后的原先攻顺序已变化，请刷新。')
    origin = saved['origin']
    record = combat_receipt(session, origin['key']) if origin else None
    if record and (record.combat_id != str(combat.id) or record.actor_character_id != origin['actor_id']
            or record.fingerprint != combat_command_fingerprint(origin['payload'])):
        raise HTTPException(409, '传奇动作后的原回合回执已经改变，请刷新。')
    from api.combat.ai_turn_utils import advance_ai_turn

    save_turn_start_effects(combat, **{BOUNDARY: None})
    start = await advance_ai_turn(combat, session, db, order, index, include_lair_prompt=False,
        preserve_turn_states=saved['preserve_turn_states'], origin=saved['origin'], finish_current_turn=False,
        planned_round_started=saved['round_started'])
    over, outcome = False, None
    if not start.get('reaction_prompt'):
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        from services.combat_service import CombatService

        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []),
            check_combat_over=CombatService().check_combat_over)
    result = {**start, 'next_turn_index': index, 'round_number': combat.round_number,
        'combat_over': over, 'outcome': outcome}
    if record and record.response is not None:
        previous = deepcopy(record.response)
        previous.update(result, combat_revision=combat_revision_after_commit(db, session))
        remember_combat_response(session, key=origin['key'], actor_id=origin['actor_id'],
            combat_id=str(combat.id), payload=origin['payload'], response=previous)
    return result


async def refresh_legendary_boundary_target(db, session, response):
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_temporary_hp_service import build_character_target_state

    target_id = response.get('target_id')
    previous = response.get('target_state') or {}
    target = await db.get(Character, target_id) if target_id else None
    if target and str(target.session_id) == str(session.id):
        current = build_character_target_state(target)
    elif previous.get('is_enemy') and previous.get('target_id') == target_id:
        enemy = next((row for row in (session.game_state or {}).get('enemies', [])
            if str(row.get('id')) == str(target_id)), None)
        if enemy is None:
            return
        current = enemy_target_state(enemy)
    else:
        return
    response['target_state'] = {**previous, **current}
    response['target_new_hp'] = current['hp_current']
