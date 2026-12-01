"""Offer and settle Absorb Elements on a frozen exploration trap injury."""

from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.banishment_world_service import present_in_scene
from services.combat_absorb_elements_service import apply_world_absorb_elements_state
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_command_fingerprint
from services.combat_damage_service import normalize_damage_type
from services.combat_reaction_component_service import absorb_elements_component_options, pay_absorb_elements
from services.combat_reaction_service import (
    ABSORB_ELEMENTS_DAMAGE_TYPES, absorb_elements_resources, choose_absorb_elements_resource,
    absorb_elements_feat_offered, absorb_elements_paid_source_matches, artificer_absorb_offer,
    describe_absorb_elements_resource, matches_absorb_elements_option,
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
RESOURCE_FIELDS = ('metamagic', 'sorcery_points_paid', 'absorb_elements_source', 'resource_source',
                   'resource_key', 'uses_remaining')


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


def _options(session, target, resolution, component_others, *, origin=None):
    from services.exploration_rules_service import preview_trap_damage

    kind = normalize_damage_type(resolution.get('damage_type'))
    if (session.combat_active or kind not in ABSORB_ELEMENTS_DAMAGE_TYPES
            or not present_in_scene(target, session) or not can_take_reaction(target)
            or str(target.id) in budget(session).used):
        return []
    before = preview_trap_damage(target, resolution)['damage']
    if before <= 0:
        return []
    after = preview_trap_damage(target, resolution, assume_resistance=True)['damage']
    options = []
    for resource in absorb_elements_resources(target):
        level = resource['spell_slot_level']
        source = resource.get('absorb_elements_source')
        if origin is not None:
            offered = (absorb_elements_feat_offered(origin, source, level) if source
                else level in origin.get('initial_slot_levels', ()))
            if not offered:
                continue
        label, cost = describe_absorb_elements_resource(resource)
        options.append({**resource, 'type': 'absorb_elements', 'label': label, 'cost': cost,
            'damage_before': before, 'damage_after': after, 'extra_damage_dice': f'{level}d6',
            'effect': f'本次{kind}伤害 {before} → {after}；抗性保留到下一六秒时段。'})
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
        'initial_slot_levels': sorted({option['spell_slot_level'] for option in options
            if not option.get('absorb_elements_source')}),
    }
    if any(option.get('absorb_elements_source') == 'magic_initiate' for option in options):
        origin['initial_magic_initiate'] = True
    if artificer_choices := artificer_absorb_offer(options):
        origin['initial_artificer_choices'] = artificer_choices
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
            else '原陷阱的豁免和伤害骰已保存。') + ('选择吸收元素的施法资源，或放弃反应。'
                if any(option.get('absorb_elements_source') for option in options) else '选择吸收元素的环位，或放弃反应。'),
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
        **{key: payment[key] for key in RESOURCE_FIELDS if key in payment},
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
    source = getattr(req, 'absorb_elements_source', None)
    level = req.spell_slot_level
    mode = getattr(req, 'metamagic', None)
    options = _options(session, target, marker['resolution'], component_others, origin=marker)
    selected = choose_absorb_elements_resource(target, slot_level=level, absorb_elements_source=source)
    if not matches_absorb_elements_option(options, selected, mode):
        raise HTTPException(409, '当前不能使用所选吸收元素资源，可放弃原选择。')
    resource = pay_absorb_elements(target, slot_level=level, absorb_elements_source=source, metamagic=mode,
        session=session, component_others=component_others)
    clock = budget(session)
    clock.used.append(str(target.id))
    save_budget(session, clock)
    payment = {
        'origin_fingerprint': marker['fingerprint'], 'request': req.model_dump(),
        'remaining_slots': deepcopy(target.spell_slots),
        'damage_type': normalize_damage_type(marker['resolution']['damage_type']),
        **resource,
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
    source = payment.get('absorb_elements_source')
    if (payment.get('origin_fingerprint') != marker['fingerprint']
            or payment.get('fingerprint') != combat_command_fingerprint(frozen)
            or not absorb_elements_paid_source_matches(payment.get('request') or {}, payment)
            or (source and not absorb_elements_feat_offered(marker, source, payment.get('slot_level')))):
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
