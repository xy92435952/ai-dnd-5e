"""A hostile ally can protect a Confusion mover on its paid fall step."""
from copy import deepcopy

from fastapi import HTTPException

from schemas.ws_events import CombatUpdate
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)

STALE = '原混乱术移动的敌方羽落术、位置或回合已改变，请刷新。'


async def stage_enemy_confusion_fall(db, session, combat, target, frame, event, *, declined=()):
    from services.reaction_move_feather_fall_counterspell_service import KIND

    owner = event['target_id']
    origin = frame['after']['origin']
    previous = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, target, event,
            pending={'movement_owner_id': owner, 'target_id': owner},
            parent={'parent_kind': KIND, 'confusion_fall': True, 'movement_owner_id': owner,
                'movement_request_id': origin['key'], 'confusion_origin': deepcopy(origin),
                'countered_casters': list(declined), 'opening': True},
            allow_ally=True, declined=declined)
        if window is None:
            return previous, None
        frame['fall_wait'] = window.pending_spell_id
        save_movement_frame(combat, owner, frame)
        effect, prompt = await open_enemy_fall_counter(db, session, combat, target, window)
        if prompt:
            frame['prompt'] = prompt
            save_movement_frame(combat, owner, frame)
            return None, prompt
        if effect['outcome'] != 'countered':
            return effect, None
        previous = effect
        declined = (*declined, window.caster_id)


def enemy_confusion_fall_parent(combat, window):
    from services.combat_confusion_fall_service import matches_confusion_fall_step
    from services.combat_reaction_move_fall_service import _same_drop
    from services.reaction_move_feather_fall_counterspell_service import KIND

    cast = window.cast_state
    owner = cast.get('movement_owner_id')
    frame = movement_frame(combat, owner, 0) if combat is not None and owner else None
    if not frame or not matches_confusion_fall_step(combat, owner, frame):
        return None
    event = frame.get('fall_event') or {}
    origin = frame['after']['origin']
    if (cast.get('parent_kind') != KIND or not cast.get('automatic_enemy') or cast.get('confusion_fall') is not True
            or cast.get('confusion_origin') != origin or cast.get('movement_request_id') != origin['key']
            or window.pending_snapshot != {'movement_owner_id': owner, 'target_id': owner}
            or event.get('target_id') != owner or event.get('position') != frame['step']['point']
            or frame.get('fall_wait') != window.pending_spell_id
            or (combat.entity_positions or {}).get(owner) != event['position'] or not _same_drop(combat, event)
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True)):
        return None
    return frame


def require_enemy_confusion_fall_origin(session, combat, window):
    from services.move_feather_fall_counterspell_service import require_waiting_receipt

    frame = enemy_confusion_fall_parent(combat, window)
    if not frame or window.cast_state.get('opening'):
        raise HTTPException(409, STALE)
    origin = frame['after']['origin']
    row = require_waiting_receipt(session, window, origin['key'], origin['actor_id'], origin['payload'],
        waiting='pending_counterspell')
    prompt = row.response['reaction_prompt']
    hazard = row.response.get('turn_start_hazard') or {}
    if (hazard.get('target_id') != frame['fall_event']['target_id']
            or hazard.get('pending_reaction_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id):
        raise HTTPException(409, STALE)
    require_enemy_fall_payment(session, combat, window)


async def continue_enemy_confusion_fall(db, session, combat, window):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_confusion_fall_service import settle_confusion_fall_event
    from services.combat_confusion_opportunity_service import resume_confusion_movement_boundary
    from services.combat_reaction_move_fall_service import _target
    from services.combat_turn_start_hazard_service import _refresh_origin_receipts, turn_start_wait_fields
    from services.combat_turn_state_service import get_turn_state
    from services.move_feather_fall_counterspell_service import counter_prompt
    from services.state_revision_service import combat_revision_after_commit

    owner, effect = window.cast_state['movement_owner_id'], None
    if window.cast_state.get('closing_combat') or not session.combat_active:
        window.outcome = 'cancelled'
        effect = finish_enemy_fall_spell(db, session, combat, window, None)
        take_movement_frame(combat, owner, 0)
        root = {**turn_start_wait_fields(None), 'combat_over': True, 'turn_start_hazard': None,
            'outcome': None, 'ai_counter_complete': True, 'cancelled': True,
            'confusion_turn': get_turn_state(combat, owner).get('confusion_turn'),
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number}
    else:
        frame = enemy_confusion_fall_parent(combat, window)
        if not frame:
            raise HTTPException(409, STALE)
        event = frame['fall_event']
        if window.reactor_id:
            prompt = await counter_prompt(db, session, combat, window)
        else:
            target = await _target(db, session, owner)
            if not isinstance(target, dict):
                raise HTTPException(409, STALE)
            effect = finish_enemy_fall_spell(db, session, combat, window, target)
            prompt = None
            if effect['outcome'] == 'countered':
                declined = (*window.cast_state.get('countered_casters', ()), window.caster_id)
                backup, prompt = await stage_enemy_confusion_fall(db, session, combat, target, frame, event,
                    declined=declined)
                effect = backup or effect
            if not prompt:
                prompt = await settle_confusion_fall_event(db, session, combat, owner, frame, event, target, effect=effect)
        frame = movement_frame(combat, owner, 0)
        root = await resume_confusion_movement_boundary(db, session=session, combat=combat, owner_id=owner,
            frame=frame, pending=prompt)
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
        'target_id': owner, 'pending_counterspell': False, **root,
        'reaction_effect': effect, 'entity_positions': deepcopy(combat.entity_positions or {}),
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if root['combat_over'] else await _build_combat_snapshot(db, session, combat, viewer_character_id=set())}
    _refresh_origin_receipts(session, window.pending_spell_id, response, combat_id=window.combat_id)
    return response, CombatUpdate(**response)
