"""Bind a dragged enemy's Feather Fall to a paid Maneuvering Attack step."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.move_feather_fall_counterspell_service import counter_prompt, require_waiting_receipt
from services.reaction_move_feather_fall_counterspell_service import FLAG, KIND
from services.ready_weapon_shield_counterspell_service import _maneuver_parent_receipts


STALE = '原机动攻击的拖带、坠落或回执已改变，请刷新。'
_PROGRESS = ('from', 'to', 'path', 'requested_path', 'distance_ft', 'cost_ft', 'hazards')
_ATTACK = ('d20', 'attack_result', 'total_damage', 'raw_damage', 'damage_roll', 'damage_rolls',
    'maneuver_damage', 'target_id', 'actor_id')


def _step_stamp(frame):
    step = frame['step']
    return combat_command_fingerprint({
        'source': frame['source'], 'plan': frame['plan'], 'cursor': frame['cursor'],
        'step': {key: step[key] for key in ('old', 'point', 'triggers', 'grapple_targets')},
        'progress': {key: frame['result'][key] for key in _PROGRESS},
    })


async def stage_enemy_fall(db, session, combat, enemy, event, *, owner, participant, movement):
    if not movement or owner not in grapple_sources(enemy.get('condition_durations')):
        return None, None
    step = movement['step']
    target = event['target_id']
    if target not in step.get('grapple_targets', ()):
        return None, None
    source = movement['source']
    attack = source['prompt']['pending_attack_id']
    original = combat_receipt(session, f'damage:{attack}')
    if not original or not original.response:
        raise HTTPException(409, STALE)
    pending = {'movement_owner_id': owner, 'target_id': target, 'participant_index': participant,
        'resume_index': movement['ready_trigger_index']}
    parent = {'parent_kind': KIND, 'movement_owner_id': owner, 'opening': True, 'attack_id': attack,
        'movement_request_id': source['request']['pending_reaction_id'],
        'step_stamp': _step_stamp(movement), 'attack_stamp': _attack_stamp(original.response)}
    window = await begin_enemy_fall_window(db, session, combat, enemy, event, pending=pending, parent=parent)
    if window is None:
        return None, None
    return await open_enemy_fall_counter(db, session, combat, enemy, window)


def _attack_stamp(response):
    return combat_command_fingerprint({key: response.get(key) for key in _ATTACK})


def _parent(combat, window):
    from services.combat_reaction_move_fall_service import GROUP, _same_drop
    from services.combat_reaction_movement_service import is_active_maneuver_move

    cast, pending = window.cast_state, window.pending_snapshot
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    owner, target = cast.get('movement_owner_id'), window.caster_id
    if (not owner or owner == target or pending.get('movement_owner_id') != owner
            or pending.get('target_id') != target or not enemy_fall_window_matches(combat, window, event)
            or not _same_drop(combat, event)
            or (combat.entity_positions or {}).get(target) != event['position']):
        return None
    if cast.get('opening') is True:
        return owner, None
    frame = movement_frame(combat, owner, 0)
    if not frame:
        return None
    try:
        source, step = frame['source'], frame['step']
        participant, resume = pending['participant_index'], pending['resume_index']
        triggers = step['triggers']
        if (frame['kind'] != 'reaction' or frame['phase'] != 'hazard' or frame['depth'] != 0
                or frame['turn_token'] != window.turn_token or frame['fall_wait'] != window.pending_spell_id
                or frame['fall_event'] != event or not step['fall_stops_route']
                or not is_active_maneuver_move(source)
                or source['prompt']['pending_attack_id'] != cast['attack_id']
                or source['request']['pending_reaction_id'] != cast['movement_request_id']
                or not movement_origin_matches(combat, owner, frame)
                or not get_turn_state(combat, owner).get('reaction_used')
                or type(participant) is not int or not 0 < participant < len(triggers)
                or type(resume) is not int or not 0 <= resume <= participant
                or frame['ready_trigger_index'] != resume or frame['ready_triggers'] != triggers
                or triggers[0]['target_id'] != owner or triggers[0]['to'] != frame['origin']
                or triggers[participant]['target_id'] != target or triggers[participant]['to'] != event['position']
                or triggers[participant]['from'] == event['position'] or target not in step['grapple_targets']
                or _step_stamp(frame) != cast['step_stamp']):
            return None
        group = step.get(GROUP)
        if group:
            member = next((row for row in group['members'] if row['participant'] == participant), None)
            if group['phase'] != 'enemy' or not member or member['stage'] != 'falling' or member['event'] != event:
                return None
        elif participant != resume:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return owner, frame


def parent_matches(combat, window):
    return _parent(combat, window) is not None


async def require_origin_receipt(db, session, combat, window):
    parent = _parent(combat, window)
    if not parent or parent[1] is None:
        raise HTTPException(409, STALE)
    owner, frame = parent
    carrier = await db.get(Character, owner)
    enemy = next((row for row in (session.game_state or {}).get('enemies', [])
        if str(row.get('id')) == window.caster_id), None)
    if (not carrier or str(carrier.session_id) != str(session.id) or not enemy
            or owner not in grapple_sources(enemy.get('condition_durations'))):
        raise HTTPException(409, STALE)
    origins = _maneuver_parent_receipts(combat, owner, frame)
    attack, move = [require_waiting_receipt(session, window, origin['key'], origin['actor_id'], origin['payload']).response
        for origin in origins]
    for receipt in (attack, move):
        prompt = receipt['reaction_prompt']
        if (prompt.get('pending_reaction_id') != window.reaction_id
                or prompt.get('reactor_character_id') != window.reactor_id):
            raise HTTPException(409, STALE)
    movement = move.get('reaction_effect') or {}
    points = move.get('entity_positions') or {}
    if (_attack_stamp(attack) != window.cast_state['attack_stamp'] or move.get('actor_id') != owner
            or points.get(owner) != frame['origin']
            or points.get(window.caster_id) != window.cast_state['fall_snapshot']['event']['position']
            or any(movement.get(key) != frame['result'].get(key) for key in _PROGRESS)):
        raise HTTPException(409, STALE)
    require_enemy_fall_payment(session, combat, window)


def _closed_receipts(session, combat, window, response):
    owner = window.cast_state['movement_owner_id']
    current = movement_frame(combat, owner, 0)
    if not current or current.get('fall_wait') != window.pending_spell_id:
        return response
    origins = _maneuver_parent_receipts(combat, owner, current)
    movement = {**current['result'], 'pending_movement': False, 'reaction_prompt': None, 'stop_reason': 'combat_ended'}
    end = {'reaction_prompt': None, 'pending_movement': False, 'pending_counterspell': False,
        'pending_defense': False, 'pending_damage': False, 'pending_save': False, 'combat': None,
        'combat_over': True, 'cancelled': True, 'reaction_movement_result': movement,
        'combat_revision': response['combat_revision'], 'entity_positions': response['entity_positions']}
    take_movement_frame(combat, owner, 0)
    for origin in [*origins, *current.get('child_receipts', [])]:
        row = combat_receipt(session, origin['key'])
        if (not row or not row.response or row.combat_id != window.combat_id or row.actor_character_id != origin['actor_id']
                or row.fingerprint != combat_command_fingerprint(origin['payload'])):
            continue
        updated = {**row.response, **end}
        if origin['key'] == origins[1]['key']:
            updated.update(reaction_effect=movement, reaction_resolved=True)
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated,
            follow_spell_receipt=row.follow_spell_receipt)
    return {**response, **end}


async def continue_enemy_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_reaction_move_continuation_service import finish_reaction_move_child
    from services.combat_reaction_move_fall_service import (
        GROUP, _land, _prompt_parent, _save_outcome, _target, record_enemy_group_fall,
    )
    from services.combat_fall_move_service import offer_fall_reaction
    from services.enemy_move_feather_fall_service import protected_enemy_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
    from services.instant_counterspell_service import matches
    from services.state_revision_service import combat_revision_after_commit

    cast, pending = window.cast_state, window.pending_snapshot
    event, target = cast['fall_snapshot']['event'], window.caster_id
    response = {'action': 'reaction', 'target_id': target, 'actor_id': target,
        'combat_revision': combat_revision_after_commit(db, session),
        'entity_positions': deepcopy(combat.entity_positions or {})}
    if cast.get('closing_combat') or window.outcome == 'cancelled':
        window.outcome = 'cancelled'
        response.update(reaction_effect=finish_enemy_fall_spell(db, session, combat, window, None),
            cancelled=True, narration='原敌方羽落术已失效，保留已支付的法术位和反应。')
        response = _closed_receipts(session, combat, window, response)
        return response, CombatUpdate(**response)
    parent = _parent(combat, window)
    if not parent or parent[1] is None or not matches(session, combat, window) or not window.choices:
        raise HTTPException(409, STALE)
    owner, frame = parent
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        refresh_waiting_receipts(session, window, public)
        move_key = f"reaction:{cast['movement_request_id']}"
        movement = deepcopy(combat_receipt(session, move_key).response['reaction_effect'])
        movement['reaction_prompt'] = public
        response.update(reaction_prompt=public, reaction_movement_result=movement, pending_movement=True,
            pending_counterspell=True, pending_damage=True, pending_defense=True,
            narration='敌方已支付羽落术费用，等待反制。')
        return response, CombatUpdate(**response)

    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    enemy = await _target(db, session, target)
    if observer is None or enemy is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    effect = finish_enemy_fall_spell(db, session, combat, window, enemy)
    response.update(reaction_effect=effect, narration=(f"{cast['actor_name']}的羽落术被反制。"
        if effect.get('counterspelled') else f"{cast['actor_name']}施放羽落术，开始缓慢下降。"))
    group = frame['step'].get(GROUP)
    if group:
        record_enemy_group_fall(group, pending['participant_index'], effect)
        frame.pop('fall_wait', None)
        frame.pop('fall_event', None)
        save_movement_frame(combat, owner, frame)
    else:
        prompt = None
        if effect.get('counterspelled'):
            enemy = await _target(db, session, target)
            prompt = await offer_fall_reaction(db, session, combat, event, enemy, parent=_prompt_parent(owner, 0))
            hazard = None
            if not prompt:
                hazard, prompt = await _land(db, session, combat, enemy, event,
                    owner_id=owner, depth=0, participant=pending['participant_index'])
                hazard['feather_fall'] = deepcopy(effect)
                effect['hazard'] = deepcopy(hazard)
                response['dice_result'] = {'hazard': deepcopy(hazard)}
            else:
                frame['step']['enemy_fall_effect'] = deepcopy(effect)
        else:
            hazard = protected_enemy_fall(event, effect)
        _save_outcome(combat, frame, owner_id=owner, target_id=target, hazard=hazard, prompt=prompt)

    async def settled(_session_id, _req, _db, _user_id):
        return response

    operator = await character_operator(db, session, observer)
    result = await finish_reaction_move_child(db, session=session, combat=combat, frame=frame, owner_id=owner,
        req=req, user_id=operator or session.host_user_id or session.user_id, resolve_reaction=settled, publish=False)
    return result, CombatUpdate(**result)
