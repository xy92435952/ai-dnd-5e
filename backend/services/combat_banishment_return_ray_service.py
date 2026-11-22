"""Pause a paid human ray at its concentration/aftermath boundary for arrivals."""
from copy import deepcopy

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_banishment_return_hazard_service import has_unfinished_returns
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state


class RayReturnPending(Exception):
    def __init__(self, response):
        self.response = response
        super().__init__('The paid ray has transferred to its return continuation')


def ray_return_event(caster, response):
    return CombatUpdate(**{**deepcopy(response), 'actor_id': str(caster.id), 'actor_name': caster.name})


def single_return_application(pending):
    """Project the already-applied one-hit checkpoint, without ray progress."""
    application = (pending.get('single_damage') or {}).get('application') or {}
    target = application.get('target_state')
    return ([deepcopy(target)] if target else []), deepcopy(application.get('dice_detail') or {})


async def stage_ray_returns(db, *, session, combat, caster, pending, spell, origin):
    if (origin or {}).get('source') == 'ready_spell':
        from services.combat_banishment_return_ready_spell_service import stage_ready_ray_return
        return await stage_ready_ray_return(db, session=session, combat=combat,
            caster_id=str(caster.id), caster_name=caster.name, ready=origin['ready_action'], spell=spell,
            context={'pending': pending, 'cast_state': pending.get('area_cast_state') or pending.get('single_cast_state') or pending.get('missile_cast_state') or pending.get('acid_cast_state') or pending.get('ray_cast_state') or {'origin': origin}}, engine='character')
    if (origin or {}).get('source') not in {'spell_confirm', 'ready_wild_magic'} or not has_unfinished_returns(combat):
        return
    from services.combat_banishment_return_command_service import start_return_command, save_command_frame, finish_return_command
    from services.combat_ray_concentration_service import visible_ray_results
    from services.combat_ray_spell_service import ray_target_results
    from services.combat_spell_confirm_service import _build_caster_state
    from services.combat_move_continuation_service import public_move_state
    from services.gameplay_domain import read_gameplay_state
    area = bool(pending.get('area_sequence'))
    acid = bool(pending.get('acid_sequence'))
    darts = bool(pending.get('missile_sequence'))
    single = bool(pending.get('single_attack'))
    prefix = 'area' if area else 'single' if single else 'missile' if darts else 'acid' if acid else 'ray'
    seq = pending['single_attack' if single else f'{prefix}_sequence']
    if area or acid or darts or single:
        if area:
            from services.combat_area_spell_service import area_results, public_area_objects
            rows = area_results(pending)
            targets = rows
        elif single:
            from services.combat_single_spell_service import refresh_single_results
            await refresh_single_results(db, session=session, pending=pending,
                enemies=list((session.game_state or {}).get('enemies') or []))
            targets, single_dice = single_return_application(pending)
        elif darts:
            from services.combat_magic_missile_service import missile_results, refresh_missile_results
            await refresh_missile_results(db, session=session, pending=pending,
                enemies=list((session.game_state or {}).get('enemies') or []))
            targets = missile_results(pending)
        else:
            from services.combat_acid_splash_service import acid_results
            targets = acid_results(pending)
        results = [{'target_id': row['target_id'], 'target_state': row,
            'damage': row['damage'], 'raw_damage': row['damage']} for row in targets]
    else:
        results = visible_ray_results(seq, pending.get('ray_damage'), pending.get('attack_roll'))
    actor_state = _build_caster_state(caster, caster_entity_id=str(caster.id), spell_slots=dict(caster.spell_slots or {}))
    state = get_turn_state(combat, caster.id)
    state.pop('pending_spell_hit', None)
    pending.update(pending_defense=False, pending_concentration=False, pending_after_damage=False)
    state['pending_spell'] = deepcopy(pending)
    save_turn_state(combat, caster.id, state)
    response = {'combat_id': str(combat.id), 'return_spell': True, 'pending_spell_id': pending['pending_spell_id'],
        'pending_defense': False, 'pending_concentration': False, 'pending_after_damage': False,
        'narration': f"{caster.name}的{pending['spell_name'] if area or single else '魔法飞弹' if darts else '酸液飞溅' if acid else '射线'}已结算伤害，先处理放逐返场后果。",
        'damage': sum(row['raw_damage'] for row in results), 'target_results': ray_target_results(results),
        'dice_detail': ({**single_dice, 'target_results': deepcopy(targets)} if single else
            {'target_results' if area or acid or darts else 'rays': deepcopy(targets if area or acid or darts else results), 'total': sum(row['raw_damage'] for row in results)}),
        'actor_state': actor_state, 'caster_state': actor_state, 'class_resources': actor_state['class_resources'],
        'remaining_slots': dict(caster.spell_slots or {}), 'turn_state': public_move_state(state),
        **({} if area or acid or darts or single else {'ray_progress': {'current': min(seq['index'] + 1, len(seq['targets'])), 'total': len(seq['targets'])}})}
    if area:
        objects = public_area_objects(pending)
        response['object_results'] = objects
        response['damage'] += sum(row.get('damage', 0) for row in objects)
        response['dice_detail'] = {**deepcopy(seq['shared_damage']['dice']),
            'target_results': targets, 'object_results': objects}
    old = combat_receipt(session, origin['receipt_key'])
    frame = start_return_command(combat, kind=f'{prefix}_spell', actor_id=str(caster.id),
        key=origin['receipt_key'], payload=origin['payload'], response=response)
    frame.update({f'{prefix}_pending': deepcopy(pending), f'{prefix}_spell': deepcopy(spell),
        f'{prefix}_origin': deepcopy(origin),
        'previous_returns': deepcopy((old.response or {}).get('banishment_return') or {}) if old else {}})
    frame['spell_receipt_keys'] = [key for key, record in read_gameplay_state(session).adjudication.combat_commands.items()
        if key.startswith(('reaction:', 'spell-reaction:')) and record.combat_id == str(combat.id)
        and (record.response or {}).get('pending_spell_id') == pending['pending_spell_id']]
    save_command_frame(combat, frame)
    raise RayReturnPending(await finish_return_command(db, session=session, combat=combat))


async def decorate_ray_return(db, session, combat, pending, response, *, prompt=None):
    """Keep the cast's original arrivals attached after handoff to another ray choice."""
    from services.combat_banishment_return_command_service import refresh_return_command_receipts, command_frame
    from services.combat_banishment_return_spell_service import refresh_spell_return_state
    receipt_key = (((pending.get('wild_magic_parent') or {}).get('cast_state') or {}).get('origin') or {}).get('receipt_key') or f"spell-confirm:{pending['pending_spell_id']}"
    old = combat_receipt(session, receipt_key)
    previous = (old.response or {}).get('banishment_return') if old else None
    if not response.get('banishment_return') and previous:
        response.update(return_spell=True, banishment_return={**deepcopy(previous), 'pending_reaction_id': None})
    if not response.get('return_spell'):
        return response
    if prompt:
        response.update(reaction_prompt=deepcopy(prompt), player_can_react=True)
    from services.combat_turn_start_hazard_service import turn_start_wait_fields
    from services.state_revision_service import combat_revision_after_commit
    from api.combat._shared import _build_combat_snapshot
    for key, value in turn_start_wait_fields(response.get('reaction_prompt')).items():
        response.setdefault(key, value)
    response.setdefault('pending_return_placement', False)
    response.setdefault('combat_over', False)
    response.setdefault('outcome', None)
    response.update(combat_revision=combat_revision_after_commit(db, session),
        entity_positions=deepcopy(combat.entity_positions),
        combat=None if response.get('combat_over') else await _build_combat_snapshot(db, session, combat,
            viewer_character_id=pending['caster_id']))
    await refresh_spell_return_state(db, session, combat, response, pending['caster_id'])
    await refresh_return_command_receipts(db, session, combat, response['banishment_return']['command_id'], response)
    # A new return can be waiting already. Its saved pending cast must include
    # any choice receipt appended before this handoff.
    frame = command_frame(combat)
    if frame and frame['kind'] in {'ray_spell', 'acid_spell', 'missile_spell', 'single_spell', 'area_spell'} and frame['key'] == receipt_key:
        from services.combat_banishment_return_command_service import save_command_frame
        prefix = 'area' if frame['kind'] == 'area_spell' else 'single' if frame['kind'] == 'single_spell' else 'missile' if frame['kind'] == 'missile_spell' else 'acid' if frame['kind'] == 'acid_spell' else 'ray'
        sequence_key = 'single_attack' if prefix == 'single' else f'{prefix}_sequence'
        frame[f'{prefix}_pending'][sequence_key]['reactions'] = deepcopy(pending[sequence_key]['reactions'])
        save_command_frame(combat, frame)
    return response


async def resume_ray_after_return(db, session, combat, frame):
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_banishment_return_spell_service import begin_spell_return
    prefix = 'area' if frame['kind'] == 'area_spell' else 'single' if frame['kind'] == 'single_spell' else 'missile' if frame['kind'] == 'missile_spell' else 'acid' if frame['kind'] == 'acid_spell' else 'ray'
    pending = deepcopy(frame[f'{prefix}_pending'])
    caster = await db.get(Character, frame['actor_id'])
    try:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session, combat_obj=combat,
            caster=caster, caster_entity_id=str(caster.id), pending=pending, spell=frame[f'{prefix}_spell'],
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, save_origin=frame[f'{prefix}_origin'], check_combat_outcome_func=check_and_cleanup_combat_outcome)
        response, event = build_confirmed_spell_response(db, session=session, combat=combat, caster=caster, confirmed=confirmed)
        response.update(action='ready_action' if frame[f'{prefix}_origin'].get('source') == 'ready_wild_magic' else 'spell',
            pending_save=False, pending_defense=False, pending_concentration=False,
            pending_after_damage=False, reaction_prompt=None, pending_spell_id=pending['pending_spell_id'])
        response, _ = await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=frame[f'{prefix}_origin'], response=response, event=event)
    except SpellHitPending as waiting:
        response, _ = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=waiting.prompt)
        # Leave authorization to HTTP/WS projection, including a human who
        # controls both the caster and a different reactor.
        response.update(reaction_prompt=waiting.prompt, player_can_react=True)
    except RayReturnPending as waiting:
        response = waiting.response
    response = await decorate_ray_return(db, session, combat, pending, response)
    remember_combat_response(session, key=frame['key'], combat_id=str(combat.id), actor_id=frame['actor_id'],
        payload=frame['payload'], response=response)
    from services.combat_ray_spell_service import sync_ray_choice_receipts
    await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
        sequence=pending['single_attack' if prefix == 'single' else f'{prefix}_sequence'],
        response=response)
    return response
