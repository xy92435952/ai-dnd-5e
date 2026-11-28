"""Paid action spells delayed to the caster's next combat turn."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.combat_action_rules_service import action_blocking_reasons, is_slowed
from services.combat_death_save_service import turn_token
from services.combat_spell_roll_service import CombatSpellRollError, spell_requires_attack_roll, validate_spell_turn_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import roll_dice

DELAYED_SPELL = '_slow_delayed_spell'


def requires_slow_spell_roll(actor, pending, spell):
    return (is_slowed(actor) and pending.get('action_cost') == 'action'
        and str(spell.get('casting_time') or '1 action').strip().lower() in {'action', '1 action'}
        and not pending.get('cast_costs_paid') and not pending.get('slot_already_consumed'))


def roll_slow_spell(db, session_id, caster, spell_name):
    result = roll_dice('1d20')
    db.add(GameLog(session_id=session_id, role='system', log_type='combat',
        content=f"{caster.name}受迟缓影响，{spell_name}的施法检定掷出{result['total']}。",
        dice_result={'slow_spell_delay_check': True, **result}))
    return result['total']


def delay_paid_spell(combat, caster_id, pending, cast_state):
    state = get_turn_state(combat, caster_id)
    state.pop('pending_spell', None)
    stored = deepcopy(pending)
    stored.pop('hit_resolution', None)
    frame = {'completion_id': str(uuid4()), 'ready': False, 'pending': stored, 'cast': deepcopy(cast_state)}
    state[DELAYED_SPELL] = [*state.get(DELAYED_SPELL, []), frame]
    save_turn_state(combat, caster_id, state)
    return state


def find_delayed_spell(combat, completion_id):
    for caster_id, state in (combat.turn_states or {}).items():
        for frame in (state or {}).get(DELAYED_SPELL, []):
            if frame['completion_id'] == completion_id:
                return caster_id, frame
    return None, None


def activate_delayed_spell(combat, caster, frame):
    state = get_turn_state(combat, caster.id)
    pending = deepcopy(frame['pending'])
    saved = frame['cast']
    token = turn_token(combat)
    if not frame['ready'] or token == pending['turn_token']:
        raise HTTPException(409, '要到你的下一个回合才能完成迟缓延后的法术。')
    reasons = action_blocking_reasons(caster)
    if reasons:
        raise HTTPException(400, f"Character cannot act while {', '.join(reasons)}")
    try:
        validate_spell_turn_state(state, is_cantrip=pending['is_cantrip'], actor=caster,
            makes_attack=spell_requires_attack_roll(pending['spell_name'], saved['spell']))
    except CombatSpellRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    pending['_slow_spell_proposal'] = {'id': pending['pending_spell_id'], 'turn_token': pending['turn_token']}
    pending['_slow_spell_resume'] = deepcopy(saved)
    pending.update(pending_spell_id=frame['completion_id'], turn_token=token, pending_counterspell=False)
    state[DELAYED_SPELL] = [item for item in state[DELAYED_SPELL] if item['completion_id'] != frame['completion_id']]
    state.update(pending_spell=pending, action_used=True)
    if not pending['is_cantrip']:
        state['leveled_action_spell_cast'] = True
    save_turn_state(combat, caster.id, state)
    return pending


def expire_delayed_spell(db, session, combat, caster_id):
    state = get_turn_state(combat, caster_id)
    frames = state.get(DELAYED_SPELL) or []
    expired = [frame for frame in frames if frame['ready']]
    if not expired:
        return
    state[DELAYED_SPELL] = [frame for frame in frames if not frame['ready']]
    save_turn_state(combat, caster_id, state)
    for frame in expired:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=f"回合结束，未能完成延后的{frame['pending']['spell_name']}，已付资源保留。"))


def delayed_spell_choices(frames):
    return [{'pending_spell_id': frame['completion_id'], 'spell_name': frame['pending']['spell_name'],
        'available': frame['ready']} for frame in frames or []]
