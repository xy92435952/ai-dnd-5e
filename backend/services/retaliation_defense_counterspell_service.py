"""Counter Absorb Elements while a settled attack's fixed retaliation waits."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException
from models import Character, GameLog
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import FRAME, refresh_aftermath, public_state
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def identity(frame):
    result = deepcopy(frame)
    if result is not None:
        result.pop('receipts', None)
    return result


def supports(incoming, combat):
    owner = incoming.get('active_aftermath_owner_id')
    frame = get_turn_state(combat, owner).get(FRAME) or {}
    pending = frame.get('pending') or {}
    return bool(owner and incoming.get('damage_source') == 'armor_of_agathys'
        and incoming.get('is_attack') is False and incoming.get('damage_basis') == 'raw_v1'
        and incoming.get('resolution_stage') == 'before_damage' and len(incoming.get('events', [])) == 1
        and incoming.get('target_id') == owner
        and incoming.get('attacker_id') == pending.get('target_id')
        and incoming.get('pending_attack_id') == pending.get('pending_attack_id')
        and frame.get('combat_id') == str(combat.id))


def capture_parent(combat, incoming, payload):
    if not supports(incoming, combat):
        raise HTTPException(409, '原反伤事件已变化，请刷新。')
    owner = incoming['active_aftermath_owner_id']
    return {'parent_kind': 'active_retaliation', 'parent_id': owner,
        'parent_frame': identity(get_turn_state(combat, owner)[FRAME]), 'request': deepcopy(payload)}


def parent_matches(combat, window):
    context = window.cast_state
    return identity(get_turn_state(combat, context['parent_id']).get(FRAME)) == context['parent_frame']


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_active_retaliation_service import settle_fixed_retaliation
    from services.combat_reaction_service import apply_absorb_elements_state
    from services.instant_counterspell_service import matches, project, prompt, record_resolution, save
    context, incoming = window.cast_state, window.pending_snapshot
    caster = await db.get(Character, window.caster_id)
    defender = await db.get(Character, incoming['attacker_id'])
    owned = bool(caster and str(caster.session_id) == str(session.id))
    valid = bool(owned and defender and str(defender.session_id) == str(session.id)
        and matches(session, combat, window) and not context.get('closing_combat'))
    waiting = bool(window.reactor_id)
    origin, payment = context['origin'], context['payment']
    effect = {key: value for key, value in payment.items() if key != 'absorption'}
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'actor_name': context['actor_name'],
        'combat_id': str(combat.id), 'reaction_type': 'absorb_elements',
        'pending_reaction_id': incoming['pending_reaction_id'], 'reaction_resolved': not waiting,
        'pending_counterspell': waiting, 'pending_save': waiting, 'reaction_prompt': None,
        'reaction_effect': effect, 'turn_state': public_state(combat, window.caster_id),
        'remaining_slots': dict(caster.spell_slots or {}) if owned else {},
        'actor_state': build_character_target_state(caster) if owned else None,
        'narration': '吸收元素已施放，等待反制；原武器伤害已结算，冷冻反伤仍在等待。'}
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if waiting:
            actor = await db.get(Character, window.reactor_id)
            response['reaction_prompt'] = await project(db, session, combat, actor, prompt(window, actor))
        else:
            save(session, window, remove=True)
            if not valid:
                window.outcome = 'cancelled'
            record_resolution(db, session, window)
            state = get_turn_state(combat, window.caster_id)
            if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
                state.pop('pending_defense_cast', None)
                save_turn_state(combat, window.caster_id, state)
            effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
                counterspell_events=deepcopy(window.events))
            response['narration'] = '吸收施法已结束，已付反应与法术位保留。'
        if valid:
            frame = deepcopy(get_turn_state(combat, window.caster_id)[FRAME])
            record = combat_receipt(session, f"damage:{frame['pending']['pending_attack_id']}")
            if not record or record.response is None:
                raise HTTPException(409, '原伤害回执不存在，请刷新。')
            req, root = ReactionRequest(**context['request']), deepcopy(record.response)
            if waiting:
                response = await refresh_aftermath(db, session=session, combat=combat, character=caster,
                    req=req, source=caster, target=defender, frame=frame, root=root, response=response)
            else:
                if window.outcome == 'resolved':
                    effect.update(payment['absorption'], **apply_absorb_elements_state(caster,
                        payment['absorption']['damage_type'], payment['slot_level'], combat=combat))
                response = await settle_fixed_retaliation(db, session=session, combat=combat,
                    character=caster, defender=defender, req=req, incoming=incoming, frame=frame, root=root, effect=effect)
        elif not waiting:
            response['dice_result'] = {'type': 'retaliation', 'reaction_type': 'absorb_elements', **effect}
            response['turn_state'] = public_state(combat, window.caster_id)
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=response['narration'], dice_result=response['dice_result']))
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=deepcopy(response))
    return response, CombatUpdate(**response)
