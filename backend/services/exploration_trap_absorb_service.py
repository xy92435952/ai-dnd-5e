"""Offer and settle Absorb Elements on a frozen exploration trap injury."""

from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.banishment_world_service import present_in_scene
from services.combat_absorb_elements_service import apply_world_absorb_elements_state
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_command_fingerprint
from services.combat_damage_service import normalize_damage_type
from services.combat_reaction_component_service import absorb_elements_component_options, spend_absorb_elements_slot
from services.combat_reaction_service import (
    ABSORB_ELEMENTS_DAMAGE_TYPES, SLOT_LEVELS, character_knows_absorb_elements,
    choose_absorb_elements_slot,
)
from services.exploration_counter_context import budget, save_budget
from services.exploration_reaction_service import (
    pending_exploration_reaction, persist_pending_exploration_reaction,
)
from services.gameplay_domain import controller_for
from services.long_casting_clock_service import world_tick
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id


PARENT = '_exploration_trap_absorb'


def _conflict():
    return HTTPException(409, '原陷阱伤害或吸收元素选择已改变，请刷新。')


def _anchor(session):
    return [session.current_scene, current_location_id(session), plane_of(None, session)]


def _operator(session, target, operator_user_id):
    controller = controller_for(session, target)
    if controller.kind != 'human' or not controller.user_id:
        return None
    if operator_user_id is None:
        # Legacy single-player character sheets can derive their owner from the session.
        return controller.user_id if not session.is_multiplayer else None
    return controller.user_id if str(operator_user_id) == controller.user_id else None


def _options(session, target, resolution, component_others):
    from services.exploration_rules_service import preview_trap_damage

    kind = normalize_damage_type(resolution.get('damage_type'))
    if (session.combat_active or kind not in ABSORB_ELEMENTS_DAMAGE_TYPES
            or not present_in_scene(target, session) or not can_take_reaction(target)
            or str(target.id) in budget(session).used or not character_knows_absorb_elements(target)):
        return []
    before = preview_trap_damage(target, resolution)['damage']
    if before <= 0:
        return []
    after = preview_trap_damage(target, resolution, assume_resistance=True)['damage']
    options = [
        {'type': 'absorb_elements', 'label': f'吸收元素 · {level}环',
         'spell_slot_level': level, 'slot_level': key, 'slots_remaining': int(target.spell_slots[key]),
         'damage_before': before, 'damage_after': after, 'extra_damage_dice': f'{level}d6',
         'cost': f'反应 + {level}环法术位',
         'effect': f'本次{kind}伤害 {before} → {after}；抗性保留到下一六秒时段。'}
        for key, level in SLOT_LEVELS.items() if choose_absorb_elements_slot(target.spell_slots, level)
    ]
    return absorb_elements_component_options(session, target, options, others=component_others)


def offer_trap_absorb(session, target, trap, resolution, *, source_action_id, operator_user_id,
                      actor_user_id=None, component_others=(), source_kind='trap_trigger'):
    """Save only the eligible target's authorized choice before the original damage."""
    if source_kind == 'trap_attack':
        has_roll = isinstance(resolution.get('attack'), dict) and resolution.get('hit') is True
    else:
        has_roll = source_kind in {'trap_trigger', 'trap_disarm'} and isinstance(resolution.get('save'), dict)
    if (not source_action_id or not has_roll
            or resolution.get('target_id') != str(target.id) or not resolution.get('trap_id')
            or resolution.get('mutates_hp') is not False or pending_exploration_reaction(session)):
        return None
    operator = _operator(session, target, operator_user_id)
    if not operator:
        return None
    options = _options(session, target, resolution, component_others)
    if not options:
        return None
    prompt_id = f'explore:trap-absorb:{uuid4()}'
    origin = {
        'version': 1, 'session_id': str(session.id), 'source_action_id': str(source_action_id),
        'prompt_id': prompt_id, 'target_id': str(target.id), 'world_tick': world_tick(session),
        'source_kind': source_kind,
        'anchor': _anchor(session), 'trap': deepcopy(trap), 'resolution': deepcopy(resolution),
        'initial_slot_levels': sorted({option['spell_slot_level'] for option in options}),
    }
    prompt = {
        'id': prompt_id, 'type': 'absorb_elements', 'trigger': 'trap_damage',
        'reactor_character_id': str(target.id), 'reactor_character_name': target.name,
        'reactor_user_id': operator, 'trigger_actor_user_id': actor_user_id,
        'target_character_id': str(target.id), 'target_character_name': target.name,
        'trap_name': resolution['name'], 'trap': deepcopy(trap),
        'damage_type': normalize_damage_type(resolution['damage_type']),
        'damage_before': options[0]['damage_before'], 'damage_after': options[0]['damage_after'],
        'options': options, 'available_reactions': deepcopy(options), 'can_decline': True,
        'context': ('原陷阱的攻击和伤害骰已保存。' if source_kind == 'trap_attack'
            else '原陷阱的豁免和伤害骰已保存。') + '选择吸收元素的环位，或放弃反应。',
        PARENT: {**origin, 'fingerprint': combat_command_fingerprint(origin)},
    }
    persist_pending_exploration_reaction(session, prompt)
    return prompt


def require_trap_absorb_origin(session, target, pending, *, require_live=True):
    marker = pending.get(PARENT)
    if not isinstance(marker, dict):
        raise _conflict()
    origin = {key: value for key, value in marker.items() if key not in {'fingerprint', 'payment'}}
    if (marker.get('version') != 1 or marker.get('session_id') != str(session.id)
            or not marker.get('source_action_id') or marker.get('fingerprint') != combat_command_fingerprint(origin)
            or pending.get('type') != 'absorb_elements' or pending.get('trigger') != 'trap_damage'
            or marker.get('prompt_id') != pending.get('id') or marker.get('trap') != pending.get('trap')
            or str(target.id) != marker.get('target_id')
            or marker['target_id'] != pending.get('target_character_id')
            or marker['target_id'] != pending.get('reactor_character_id')):
        raise _conflict()
    if require_live and (session.combat_active or marker.get('world_tick') != world_tick(session)
            or marker.get('anchor') != _anchor(session) or not present_in_scene(target, session)):
        raise _conflict()
    return marker


def _effect(payment, outcome):
    return {
        'slot_used': payment['slot_used'], 'slot_level': payment['slot_level'],
        'damage_type': payment['damage_type'], 'damage_dice': f"{payment['slot_level']}d6",
        'reaction_used': True, 'reaction_spent': True, 'outcome': outcome,
        'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled',
        'remaining_slots': deepcopy(payment['remaining_slots']),
    }


def resolve_trap_absorb(session, target, pending, req, *, user_id, operator_user_id, component_others=()):
    """Check the current operator and reserve the original spell once in this transaction."""
    marker = require_trap_absorb_origin(session, target, pending)
    current = pending_exploration_reaction(session)
    if (current != pending or req.prompt_id != pending['id'] or req.character_id not in (None, str(target.id))
            or req.reaction_type not in {'absorb_elements', 'decline'} or marker.get('payment')):
        raise _conflict()
    operator = _operator(session, target, operator_user_id)
    if not operator or str(user_id) != operator:
        raise HTTPException(403, '只有受伤角色的当前操作者可以决定是否施放吸收元素。')
    if req.reaction_type == 'decline':
        return {'declined': True, 'reaction_used': False, 'reaction_spent': False}
    selected = choose_absorb_elements_slot(target.spell_slots, req.spell_slot_level)
    options = _options(session, target, marker['resolution'], component_others)
    mode = getattr(req, 'metamagic', None)
    if (selected is None or selected[1] not in marker['initial_slot_levels']
            or not any(option['spell_slot_level'] == selected[1] and option.get('metamagic') == mode
                for option in options)):
        raise HTTPException(409, '当前不能施放所选环位的吸收元素，可放弃原选择。')
    key, level = selected
    metamagic_payment = spend_absorb_elements_slot(target, key, mode)
    clock = budget(session)
    clock.used.append(str(target.id))
    save_budget(session, clock)
    payment = {
        'origin_fingerprint': marker['fingerprint'], 'request': req.model_dump(),
        'slot_used': key, 'slot_level': level, 'remaining_slots': deepcopy(target.spell_slots),
        'damage_type': normalize_damage_type(marker['resolution']['damage_type']),
        **metamagic_payment,
    }
    marker['payment'] = {**payment, 'fingerprint': combat_command_fingerprint(payment)}
    persist_pending_exploration_reaction(session, pending)
    return _effect(payment, 'pending')


def require_trap_absorb_payment(session, target, pending, *, require_live=True):
    """Read the original paid slot and reaction without modifying the spell."""
    marker = require_trap_absorb_origin(session, target, pending, require_live=require_live)
    payment = marker.get('payment')
    if not isinstance(payment, dict):
        raise _conflict()
    frozen = {key: value for key, value in payment.items() if key not in {'fingerprint', 'settled_effect'}}
    if (payment.get('origin_fingerprint') != marker['fingerprint']
            or payment.get('fingerprint') != combat_command_fingerprint(frozen)):
        raise _conflict()
    return payment


def settle_trap_absorb(session, target, pending, *, outcome):
    """Activate the existing world resistance only when the paid spell takes effect."""
    if outcome not in {'resolved', 'countered', 'cancelled'}:
        raise _conflict()
    payment = require_trap_absorb_payment(session, target, pending, require_live=outcome != 'cancelled')
    if effect := payment.get('settled_effect'):
        if effect.get('outcome') != outcome:
            raise _conflict()
        return deepcopy(effect)
    effect = _effect(payment, outcome)
    if outcome == 'resolved':
        if str(target.id) not in budget(session).used:
            raise _conflict()
        effect.update(apply_world_absorb_elements_state(target, payment['damage_type'], payment['slot_level'],
            session=session))
    payment['settled_effect'] = deepcopy(effect)
    if (pending_exploration_reaction(session) or {}).get('id') == pending['id']:
        persist_pending_exploration_reaction(session, pending)
    return effect
