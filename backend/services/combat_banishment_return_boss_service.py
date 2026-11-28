"""Keep paid boss windows attached to their defenses and arrival consequences."""
from copy import deepcopy
from contextlib import nullcontext

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState
from services.combat_boss_command_service import boss_command_key, boss_command_payload
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned, COMBAT_BATCH_KEY

FRAME = '_boss_return_resolution'


def save_frame(combat, frame):
    grid = deepcopy(combat.grid_data or {})
    if frame:
        grid[FRAME] = deepcopy(frame)
    else:
        grid.pop(FRAME, None)
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')


async def prompts_for(db, combat):
    states = await project_pending_reactions(db, combat)
    return [value for state in states.values() for value in state.values()
        if isinstance(value, dict) and value.get('pending_reaction_id')]


def boss_return_fields(root):
    kind = root.get('return_boss')
    if not kind:
        return {}
    fields = ('return_boss', 'banishment_return', 'pending_return_placement', 'pending_save', 'pending_counterspell',
        'pending_movement', 'awaiting_attack', 'awaiting_reaction', 'reaction_prompt',
        'player_can_react', 'combat_over', 'outcome', 'combat', 'combat_revision', 'entity_positions')
    flags = {'pending_return_placement', 'pending_save', 'pending_counterspell', 'pending_movement', 'awaiting_attack',
        'awaiting_reaction', 'player_can_react', 'combat_over'}
    turn_start = ('turn_start_hazard', 'turn_start_hazard_log', 'pending_damage', 'pending_defense',
        'pending_concentration') if root.get('turn_start_hazard') else ()
    return {**{name: bool(root.get(name)) if name in flags else deepcopy(root.get(name)) for name in fields},
        **{name: deepcopy(root[name]) for name in turn_start if name in root},
        f'{kind}_action': deepcopy(root.get(f'{kind}_action'))}


def refresh_boss_return_prompt(response):
    kind = response['return_boss']
    pending = bool(response.get('reaction_prompt'))
    response['awaiting_reaction'] = pending
    response['pending_counterspell'] = bool((response.get('reaction_prompt') or {}).get('instant_spell_id'))
    summary = deepcopy(response.get(f'{kind}_action') or {})
    summary['awaiting_reaction'] = pending
    response[f'{kind}_action'] = summary
    if response.get('action') == f'{kind}_action' and not response.get('reaction_type'):
        response['dice_result'] = deepcopy(summary)
        response['special_action'] = deepcopy(summary)
    else:
        for field in ('dice_result', 'special_action'):
            card = response.get(field)
            if isinstance(card, dict) and card.get('type') == f'{kind}_action':
                response[field] = {**card, 'awaiting_reaction': pending}


async def refresh_boss_return_state(db, session, response):
    refresh_boss_return_prompt(response)
    if response.get('action') != f"{response['return_boss']}_action":
        return  # A child owns its own dice and target; only its boss summary advances.
    target = await db.get(Character, response.get('target_id')) if response.get('target_id') else None
    if target and str(target.session_id) == str(session.id):
        response['target_state'] = {**(response.get('target_state') or {}), **build_character_target_state(target)}
        response['target_new_hp'] = target.hp_current
    actor = next((row for row in (session.game_state or {}).get('enemies', [])
        if str(row.get('id')) == str(response.get('actor_id'))), None)
    if actor:
        from api.combat.legendary_actions import _enemy_target_state
        response['actor_state'] = {**(response.get('actor_state') or {}), **_enemy_target_state(actor)}


async def advance_boss_return(db, session, combat, frame, response):
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    from services.combat_banishment_return_command_service import start_return_command, finish_return_command
    prompts = await prompts_for(db, combat)
    if prompts:
        frame['children'] = [item['pending_reaction_id'] for item in prompts]
        save_frame(combat, frame)
        response.update(reaction_prompt=prompts[0], pending_save=True, player_can_react=True)
    else:
        save_frame(combat, None)
        response.update(reaction_prompt=None, pending_save=False, player_can_react=False)
        if has_unfinished_returns(combat):
            start_return_command(combat, kind='boss_action', actor_id=frame['actor_id'],
                key=frame['key'], payload=frame['payload'], response=response)
            response = await finish_return_command(db, session=session, combat=combat)
        elif frame['kind'] == 'legendary' and not response.get('combat_over'):
            # The last saved choice may have completed the return without another return command.
            from api.combat._shared import _build_combat_snapshot
            from services.combat_legendary_turn_boundary_service import (
                finish_legendary_turn_boundary, refresh_legendary_boundary_target,
            )
            from services.state_revision_service import combat_revision_after_commit

            start = await finish_legendary_turn_boundary(db, session, combat, frame['payload']['window_id'])
            if start:
                revision = combat_revision_after_commit(db, session)
                snapshot = (None if start['combat_over'] else
                    await _build_combat_snapshot(db, session, combat, viewer_character_id=set()))
                if snapshot is not None:
                    snapshot['combat_revision'] = revision
                response.update(start, combat=snapshot, combat_revision=revision,
                    entity_positions=deepcopy(combat.entity_positions or {}),
                    player_can_react=bool(start.get('reaction_prompt')))
                await refresh_legendary_boundary_target(db, session, response)
    await refresh_boss_return_state(db, session, response)
    return response


async def begin_boss_return(db, *, session, combat, req, kind, actor_id, response):
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    from services.combat_banishment_service import LEDGER_KEY
    casts = ((combat.grid_data or {}).get(LEDGER_KEY) or {}).get('casts', {}).values()
    may_return = any(target.get('status') in {'active', 'return_pending'}
        for cast in casts for target in cast['targets'].values())
    if not may_return and not has_unfinished_returns(combat):
        return response
    if not await prompts_for(db, combat) and not has_unfinished_returns(combat):
        return response
    frame = {'key': boss_command_key(req, kind), 'payload': boss_command_payload(req, kind=kind, skip=False),
        'actor_id': actor_id, 'kind': kind, 'combat_id': str(combat.id), 'turn': turn_token(combat), 'receipts': []}
    return await advance_boss_return(db, session, combat, frame, {**response, 'return_boss': kind})


async def finish_boss_return_reaction(db, *, session_id, req, user_id, resolve_reaction, saved_defense=False):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    from services.legendary_defense_counterspell_service import owns_defense_request
    from services.combat_turn_state_service import get_turn_state
    if not saved_defense and await owns_defense_request(db, session, combat,
            get_turn_state(combat, req.character_id) if combat else {}, req):
        return await resolve_reaction(session_id, req, db, user_id)
    frame = deepcopy((combat.grid_data or {}).get(FRAME)) if combat else None
    if not frame:
        return await resolve_reaction(session_id, req, db, user_id)
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    replay = None if saved_defense else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return replay
    if (req.combat_id != frame['combat_id'] or turn_token(combat) != frame['turn']
            or (not saved_defense and req.pending_reaction_id not in frame['children'])):
        raise HTTPException(409, '请先完成原传奇／巢穴动作的选择。')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await resolve_reaction(session_id, req, db, user_id)
        root = deepcopy(combat_receipt(session, frame['key']).response)
        root['return_boss'] = frame['kind']
        root.update({key: deepcopy(response[key]) for key in ('combat', 'combat_revision', 'combat_over', 'outcome')
            if key in response})
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        if settled and (settled.get('target_state') or {}).get('target_id') == root.get('target_id'):
            root.update(damage=settled['damage'], total_damage=settled['damage'], incoming_attack=deepcopy(settled),
                concentration_check=deepcopy(settled.get('concentration_check')))
            root['dice_result']['total_damage'] = settled['damage']
            if settled.get('hit_blocked'):
                root['hit'] = False
                root['dice_result']['hit_blocked'] = True
            if settled.get('cancelled'):
                root['resolution'] = 'interrupted'
                root['dice_result'].update(resolution='interrupted', cancelled=True)
            root[f'{frame["kind"]}_action'] = deepcopy(root['dice_result'])
        if not any(origin['key'] == key for origin in frame['receipts']):
            frame['receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        root = await advance_boss_return(db, session, combat, frame, root)
        remember_combat_response(session, key=frame['key'], combat_id=frame['combat_id'],
            actor_id=frame['actor_id'], payload=frame['payload'], response=root)
        for origin in frame['receipts']:
            record = combat_receipt(session, origin['key'])
            child = deepcopy(record.response) if record else deepcopy(response)
            child.update(boss_return_fields(root))
            remember_combat_response(session, key=origin['key'], combat_id=frame['combat_id'],
                actor_id=origin['actor_id'], payload=origin['payload'], response=child)
            if origin['key'] == key:
                response = child
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(**response), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
