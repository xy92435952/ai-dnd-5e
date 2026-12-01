"""Completed human casts own their arrivals without replaying spell effects.

This is the cast-completion checkpoint. Per-ray interruptions before the next
ray are handled separately from this final, already-paid spell result.
"""
from copy import deepcopy

from models import Character
from services.combat_banishment_return_hazard_service import has_unfinished_returns


def spell_return_fields(response):
    return {key: deepcopy(response.get(key)) for key in (
        'return_spell', 'banishment_return', 'pending_return_placement', 'pending_save',
        'pending_movement', 'pending_defense', 'pending_concentration', 'pending_after_damage',
        'awaiting_attack', 'reaction_prompt', 'player_can_react',
        'combat_over', 'outcome', 'combat', 'combat_revision', 'entity_positions')}


async def begin_spell_return(db, *, session, combat, caster, origin, response, event, closing=False):
    from services.combat_wild_magic_ready_service import ai_ready_wild_turn, settle_ai_ready_wild
    if ai_ready_wild_turn(origin):
        return await settle_ai_ready_wild(db, session=session, combat=combat, caster=caster,
            origin=origin, response=response, event=event, closing=closing)
    if (origin or {}).get('source') not in {'spell_confirm', 'ready_wild_magic'} or not has_unfinished_returns(combat):
        return response, event
    from services.combat_banishment_return_command_service import start_return_command, finish_return_command, save_command_frame
    from services.combat_command_service import combat_receipt
    from services.gameplay_domain import read_gameplay_state
    previous = combat_receipt(session, origin['receipt_key'])
    frame = start_return_command(combat, kind='spell', actor_id=str(caster.id),
        key=origin['receipt_key'], payload=origin['payload'],
        response={**deepcopy(response), 'return_spell': True,
            'pending_spell_id': origin['pending_spell_id'], 'pending_defense': False,
            'pending_concentration': False, 'pending_after_damage': False})
    # A final kill can add cleanup arrivals after earlier rays already returned
    # other creatures. Keep the whole cast's public return history together.
    frame['previous_returns'] = deepcopy((previous.response or {}).get('banishment_return') or {}) if previous else {}
    frame['spell_receipt_keys'] = [key for key, record in read_gameplay_state(session).adjudication.combat_commands.items()
        if key.startswith(('reaction:', 'spell-reaction:')) and record.combat_id == str(combat.id)
        and (record.response or {}).get('pending_spell_id') == origin['pending_spell_id']]
    save_command_frame(combat, frame)
    response = await finish_return_command(db, session=session, combat=combat)
    if event is None:
        return response, None
    event = event.model_copy(update={**spell_return_fields(response), **{key: deepcopy(response.get(key))
        for key in ('target_state', 'target_new_hp', 'target_results', 'aoe_results', 'resurrection_results', 'actor_state', 'caster_state',
            'remaining_slots', 'concentration_effect_updates')}})
    return response, event


async def sync_spell_return_receipts(db, session, combat, frame, response):
    """Earlier target saves must stop advertising a finished spell's old wait."""
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    state = read_gameplay_state(session)
    changed = False
    for key in frame.get('spell_receipt_keys', []):
        record = state.adjudication.combat_commands.get(key)
        if not record or not record.response or record.combat_id != str(combat.id):
            continue
        previous = record.response
        answer = {**deepcopy(response), **{name: deepcopy(previous[name]) for name in (
            'reaction_type', 'pending_reaction_id', 'reaction_resolved', 'reaction_effect', 'dice_roll') if name in previous}}
        if str(record.actor_character_id) != frame['actor_id']:
            answer['caster_turn_state'] = deepcopy(response.get('turn_state'))
            answer['_caster_turn_state_owner_id'] = frame['actor_id']
            if 'remaining_slots' not in previous:
                answer.pop('remaining_slots', None)
        await refresh_spell_return_state(db, session, combat, answer, str(record.actor_character_id))
        record.response = answer
        changed = True
    if changed:
        write_gameplay_state(session, state)


async def finish_spell_return(db, *, session, combat, frame):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.combat_turn_start_hazard_service import _begin_return_consequences
    while True:
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies', [])),
            check_combat_over=CombatService().check_combat_over)
        if not has_unfinished_returns(combat):
            return {'combat_over': over, 'outcome': outcome}, None
        # Victory/objective cleanup can end a different Banishment. Its new
        # arrivals still belong to this cast and must finish before cleanup.
        prompt = await _begin_return_consequences(db, session=session, combat=combat,
            owner_id=frame['turn']['actor_id'],
            after={'kind': 'banishment_command', 'command_id': frame['id']})
        if prompt:
            return {}, prompt


async def refresh_spell_return_state(db, session, combat, response, actor_id):
    from services.combat_banishment_return_attack_service import refresh_attack_return_state
    from services.combat_banishment_return_command_service import refresh_actor_fields
    from services.combat_active_aftermath_service import live_target_state, public_state
    from services.concentration_identity_service import public_class_resources
    await refresh_attack_return_state(db, session, combat, response, actor_id)
    enemies = {str(row.get('id')): row for row in (session.game_state or {}).get('enemies', [])}
    for field in ('target_results', 'aoe_results', 'resurrection_results'):
        if field not in response:
            continue
        # These arrays also occur inside the original dice/log result. Detach
        # the live state patches so refreshing HP never rewrites history.
        rows = deepcopy(response[field] or [])
        for row in rows:
            identity = str(row.get('target_id') or row.get('entity_id') or '')
            entity = enemies.get(identity)
            if entity is None and identity:
                entity = await db.get(Character, identity)
            if entity is not None:
                row.update(live_target_state(entity))
        response[field] = rows
    caster_id = (response.get('caster_state') or {}).get('entity_id')
    caster = await db.get(Character, caster_id) if caster_id else None
    if caster:
        refresh_actor_fields(response, caster)
        for field in ('actor_state', 'caster_state'):
            previous = response.get(field) or {}
            if str(previous.get('target_id') or previous.get('entity_id')) == str(caster.id):
                previous.update(spell_slots=dict(caster.spell_slots or {}),
                    class_resources=public_class_resources(caster), concentration=caster.concentration)
        if 'caster_turn_state' in response:
            response['caster_turn_state'] = public_state(combat, caster_id)
            response['_caster_turn_state_owner_id'] = str(caster_id)
    actor = await db.get(Character, actor_id)
    if actor and 'remaining_slots' in response:
        response['remaining_slots'] = dict(actor.spell_slots or {})
