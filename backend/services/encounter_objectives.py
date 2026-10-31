"""Author-defined objectives. Reads stay pure; settlement runs inside a combat command."""
from copy import deepcopy
from pydantic import ValidationError
from schemas.encounter_objective import EncounterObjective
from services.module_content import get_module_content


def authored_objective(module, game_state, character_ids):
    current = (game_state.get('location_graph') or {}).get('current_location_id')
    for index, scene in enumerate(get_module_content(module).get('scenes', [])):
        if not isinstance(scene, dict) or (scene.get('id') or f'scene_{index}') != current:
            continue
        if not scene.get('objective'):
            return None
        try:
            objective = EncounterObjective.model_validate(scene['objective'])
        except (ValidationError, TypeError):
            return None
        content = get_module_content(module)
        return {'definition': objective.model_dump(mode='json'), 'participant_ids': list(character_ids),
                'scene_id': current or scene.get('id') or f'scene_{index}',
                'reward_content': deepcopy({key: content.get(key, []) for key in ('key_rewards', 'magic_items')})}
    return None


def objective_progress(combat, entities):
    raw = (combat.grid_data or {}).get('_authored_objective')
    if not isinstance(raw, dict):
        return None
    try:
        objective = EncounterObjective.model_validate(raw['definition'])
        ids = raw['participant_ids']
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in entities for i in ids):
            return None
    except (KeyError, ValidationError, TypeError):
        return None
    completed_rounds = max(0, (combat.round_number or 1) - 1)
    phase = 'hold' if objective.kind == 'hold_rounds' or (
        objective.kind == 'hold_then_reach' and completed_rounds < objective.rounds) else 'reach'
    if phase == 'hold':
        target = objective.rounds
        current = min(target, completed_rounds)
        from services.combat_banishment_service import is_banished
        condition_met = current >= target and any(entities[i].get('hp_current', 0) > 0 and not is_banished(entities[i]) for i in ids)
    else:
        cells = {(c.x, c.y) for c in objective.cells}
        positions = combat.entity_positions or {}
        target = len(ids)
        from services.combat_rescue_service import valid_rescue_link
        def safely_out(i):
            entity=entities[i]
            if (positions.get(i,{}).get('x'),positions.get(i,{}).get('y')) not in cells:return False
            if entity.get('hp_current',0)>0:return True
            carrier_id=(entity.get('class_resources') or {}).get('assisted_by')
            carrier=entities.get(carrier_id)
            return bool((entity.get('death_saves') or {}).get('stable') and carrier
                and (positions.get(carrier_id,{}).get('x'),positions.get(carrier_id,{}).get('y')) in cells
                and valid_rescue_link({**carrier,'id':carrier_id},{**entity,'id':i},positions))
        current = sum(safely_out(i) for i in ids)
        condition_met = current == target
    return {'id': objective.id, 'title': objective.title, 'kind': objective.kind,
            'current': current, 'target': target, 'condition_met': condition_met, 'scope': objective.resolution,
            'phase': phase, 'completed_rounds': completed_rounds, 'deadline_round': objective.deadline_round}


def automatic_objective(combat):
    raw = (getattr(combat, 'grid_data', None) or {}).get('_authored_objective')
    if not isinstance(raw, dict):
        return None
    try:
        objective = EncounterObjective.model_validate(raw.get('definition'))
    except (ValidationError, TypeError):
        return None
    return objective if objective.resolution == 'automatic' else None


async def settle_objective(db, session, combat, *, aborted=False):
    """Return a durable result, or None. No commit, deletion, dice or model calls.

    Caller owns the session lock and commits with the triggering action. The ledger
    is keyed by scene/objective so restarting an encounter cannot unlock rewards twice.
    Death-save windows are preserved: unconscious is not dead.
    """
    from fastapi import HTTPException
    from sqlalchemy.orm.attributes import flag_modified
    from models import Character, GameLog, Module
    from services.combat_command_service import assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.dnd_rules import get_life_state
    from services.loot_service import discover_loot_item

    objective = automatic_objective(combat)
    if objective is None:
        return None
    state = deepcopy(session.game_state or {})
    previous = state.get('last_encounter_result') or {}
    if previous.get('combat_id') == str(combat.id):
        return previous
    try:
        assert_no_pending_attack(combat)
        assert_no_pending_spell(combat)
        assert_no_pending_smite(combat)
        await assert_no_pending_reaction(db, combat)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return None
    raw = combat.grid_data['_authored_objective']
    ids = raw.get('participant_ids') or []
    if not ids or not all(isinstance(i, str) for i in ids):
        return None
    characters = [await db.get(Character, i) for i in ids]
    if any(c is None for c in characters):
        return None
    entities = {str(c.id): {'id':str(c.id),'hp_current':c.hp_current,'death_saves':c.death_saves,'conditions':c.conditions,'class_resources':c.class_resources} for c in characters}
    progress = objective_progress(combat, entities)
    if progress is None:
        return None
    dead = [get_life_state(c) == 'dead' for c in characters]
    # Failure is specific to the authored goal; it never kills or changes a sheet.
    party_lost = all(dead) if objective.kind == 'hold_rounds' else any(dead)
    expired = objective.deadline_round is not None and combat.round_number > objective.deadline_round
    status = ('aborted' if aborted else 'failed' if party_lost or expired
              else 'succeeded' if progress['condition_met'] else None)
    if status is None:
        return None
    from services.combat_banishment_service import finish_combat_banishments
    if not await finish_combat_banishments(db, session=session, combat=combat):
        return None
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    if has_unfinished_returns(combat):
        return None
    state = deepcopy(session.game_state or {})
    reason = ('aborted' if aborted else 'participant_dead' if party_lost
              else 'deadline' if expired else 'objective_met')
    outcome = {'succeeded': 'objective_success', 'failed': 'objective_failed', 'aborted': 'ended'}[status]
    rewards = []
    ledger = dict(state.get('encounter_objective_results') or {})
    key = f"{raw.get('scene_id', '')}:{objective.id}"
    if status == 'succeeded' and (ledger.get(key) or {}).get('status') != 'succeeded':
        module = await db.get(Module, session.module_id) if session.module_id else None
        content = raw.get('reward_content') or (get_module_content(module) if module else {})
        for loot_id in objective.reward_ids:
            # Missing author rewards fail the transaction instead of silently minting substitutes.
            state = discover_loot_item(state, content, loot_id=loot_id)
            rewards.append(loot_id)
    message = (objective.success_text if status == 'succeeded' else objective.failure_text) or {
        'succeeded': '目标达成，队伍可以继续冒险。',
        'failed': '未能完成本次遭遇目标，角色状态保留，请决定下一步。',
        'aborted': '已中止本次遭遇，不发放目标奖励。',
    }[status]
    if aborted:
        message = '已中止本次遭遇，不发放目标奖励。'
    result = {
        'combat_id': str(combat.id), 'objective_id': objective.id, 'scene_id': raw.get('scene_id'),
        'title': objective.title, 'status': status, 'outcome': outcome, 'reason': reason,
        'round_number': combat.round_number, 'summary': message, 'reward_ids': rewards,
        'participant_ids': list(ids),
    }
    # A later failed retry cannot erase the first success/reward receipt.
    if (ledger.get(key) or {}).get('status') != 'succeeded':
        ledger[key] = deepcopy(result)
    state['encounter_objective_results'] = ledger
    state['last_encounter_result'] = result
    for key in ('active_lair_action_prompt', 'active_legendary_action_prompt'):
        state.pop(key, None)
    session.game_state = state
    flag_modified(session, 'game_state')
    from services.long_casting_clock_service import leave_combat_clock
    await leave_combat_clock(db, session, combat)
    session.combat_active = False
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                   content=f"遭遇结算 · {objective.title}：{message}" + (' 奖励已解锁，等待队伍领取。' if rewards else ''),
                   dice_result={'encounter_result': result}))
    return result
