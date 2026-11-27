"""Pay Shield on an authoritative exploration attack without settling its injury."""

from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from services.banishment_world_service import present_in_scene
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_command_fingerprint
from services.combat_reaction_component_service import (
    reaction_component_error, subtle_reaction_error, subtle_reaction_option,
)
from services.combat_reaction_service import (
    available_shield_feat, available_shield_slots, calculate_shield_prevention, pay_shield_spell,
)
from services.exploration_counter_context import budget, save_budget
from services.exploration_reaction_service import pending_exploration_reaction, persist_pending_exploration_reaction
from services.exploration_trap_absorb_service import _anchor, _operator
from services.long_casting_clock_service import world_tick


PARENT = '_exploration_trap_shield'


def _conflict():
    return HTTPException(409, '原陷阱攻击或护盾术选择已改变，请刷新。')


def _trusted_hit(resolution, target_id):
    attack = resolution.get('attack')
    return (isinstance(attack, dict) and attack.get('hit') is True and resolution.get('hit') is True
        and not attack.get('is_fumble') and resolution.get('target_id') == target_id
        and bool(resolution.get('trap_id')) and resolution.get('mutates_hp') is False
        and all(type(attack.get(key)) is int for key in ('d20', 'target_ac', 'attack_total'))
        and 2 <= attack['d20'] <= 20)


def _attack_effect(marker, *, resolved):
    resolution = marker['resolution']
    attack = resolution['attack']
    bonus = 5 if resolved and not marker['shield_active_before'] else 0
    old_ac = attack['target_ac']
    blocked = False
    if bonus:
        # The trap uses the same attack-roll format as combat. Normal rolls omit selected_d20.
        event = {**attack, 'selected_d20': attack.get('selected_d20', attack['d20']),
            'damage': resolution['final_damage']}
        blocked = bool(calculate_shield_prevention({'events': [event]})['blocked_attacks'])
    return {'old_ac': old_ac, 'new_ac': old_ac + bonus, 'ac_bonus': bonus,
        'attack_total': attack['attack_total'], 'blocked_attack': blocked}


def _options(session, target, marker, component_others):
    if (session.combat_active or not present_in_scene(target, session) or not can_take_reaction(target)
            or str(target.id) in budget(session).used):
        return []
    preview = _attack_effect(marker, resolved=True)
    preview['effect'] = '触发攻击将落空。' if preview['blocked_attack'] else '本次攻击仍会命中。'
    shared = {'type': 'shield', **preview}
    options = [{**shared, 'label': f'护盾术 · {level}环', 'spell_slot_level': level,
        'slot_level': key, 'slots_remaining': int(target.spell_slots[key]), 'cost': f'反应 + {level}环法术位'}
        for key, level in available_shield_slots(target)]
    if feat := available_shield_feat(target):
        uses = feat['uses_remaining']
        options.append({**shared, 'label': '护盾术 · 魔法学徒', 'shield_source': feat['resource_source'],
            'resource_source': feat['resource_source'], 'uses_remaining': uses,
            'cost': f'反应 + 魔法学徒次数（剩余{uses}，长休恢复）'})
    if not options:
        return []
    ordinary = [] if reaction_component_error(target, 'shield', others=component_others) else options
    if subtle_reaction_error(session, target, 'shield'):
        return ordinary
    return [*ordinary, *(subtle_reaction_option(option) for option in options)]


def offer_trap_shield(session, target, trap, resolution, *, source_action_id, operator_user_id,
                      actor_user_id=None, component_others=()):
    """Capture only a genuine hit and leave its damage and riders with the original action."""
    target_id = str(target.id)
    if not source_action_id or not _trusted_hit(resolution, target_id) or pending_exploration_reaction(session):
        return None
    operator = _operator(session, target, operator_user_id)
    if not operator:
        return None
    prompt_id = f'explore:trap-shield:{uuid4()}'
    origin = {'version': 1, 'session_id': str(session.id), 'source_action_id': str(source_action_id),
        'prompt_id': prompt_id, 'target_id': target_id, 'world_tick': world_tick(session),
        'source_kind': 'trap_attack', 'anchor': _anchor(session), 'trap': deepcopy(trap),
        'resolution': deepcopy(resolution), 'shield_active_before': 'shield_spell' in (target.conditions or [])}
    options = _options(session, target, origin, component_others)
    if not options:
        return None
    roll = resolution['attack']
    prompt = {'id': prompt_id, 'type': 'shield', 'trigger': 'trap_attack',
        'reactor_character_id': target_id, 'reactor_character_name': target.name,
        'reactor_user_id': operator, 'trigger_actor_user_id': actor_user_id,
        'target_character_id': target_id, 'target_character_name': target.name,
        'trap_name': resolution['name'], 'trap': deepcopy(trap),
        'target_ac': roll['target_ac'], 'attack_total': roll['attack_total'],
        'options': options, 'available_reactions': deepcopy(options), 'can_decline': True,
        'context': '陷阱攻击已命中，原攻击和伤害骰已保存。选择护盾术或放弃反应。',
        PARENT: {**origin, 'fingerprint': combat_command_fingerprint(origin)}}
    persist_pending_exploration_reaction(session, prompt)
    return prompt


def require_trap_shield_origin(session, target, pending, *, require_live=True):
    marker = pending.get(PARENT)
    if not isinstance(marker, dict):
        raise _conflict()
    origin = {key: value for key, value in marker.items() if key not in {'fingerprint', 'payment'}}
    target_id = str(target.id)
    if (marker.get('version') != 1 or marker.get('session_id') != str(session.id)
            or marker.get('source_kind') != 'trap_attack' or not marker.get('source_action_id')
            or marker.get('fingerprint') != combat_command_fingerprint(origin)
            or pending.get('type') != 'shield' or pending.get('trigger') != 'trap_attack'
            or marker.get('prompt_id') != pending.get('id') or marker.get('trap') != pending.get('trap')
            or marker.get('target_id') != target_id or target_id != pending.get('target_character_id')
            or target_id != pending.get('reactor_character_id')
            or not _trusted_hit(marker.get('resolution') or {}, target_id)):
        raise _conflict()
    if require_live and (session.combat_active or marker.get('world_tick') != world_tick(session)
            or marker.get('anchor') != _anchor(session) or not present_in_scene(target, session)):
        raise _conflict()
    return marker


def project_trap_shield_options(session, target, pending, *, component_others=()):
    try:
        marker = require_trap_shield_origin(session, target, pending)
    except HTTPException:
        return []
    if marker.get('payment') or not _operator(session, target, pending.get('reactor_user_id')):
        return []
    return _options(session, target, marker, component_others)


def _effect(marker, payment, outcome):
    return {**deepcopy(payment['resource']), **_attack_effect(marker, resolved=outcome == 'resolved'),
        'reaction_used': True, 'reaction_spent': True, 'outcome': outcome,
        'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled',
        'remaining_slots': deepcopy(payment['remaining_slots'])}


def resolve_trap_shield(session, target, pending, req, *, user_id, operator_user_id, component_others=()):
    """Validate the command and reserve exactly one Shield and world reaction."""
    marker = require_trap_shield_origin(session, target, pending)
    if (pending_exploration_reaction(session) != pending or req.prompt_id != pending['id']
            or req.character_id not in (None, str(target.id))
            or req.reaction_type not in {'shield', 'decline'} or marker.get('payment')):
        raise _conflict()
    operator = _operator(session, target, operator_user_id)
    if not operator or str(user_id) != operator:
        raise HTTPException(403, '只有受击角色的当前操作者可以选择护盾术。')
    if req.reaction_type == 'decline':
        return {'declined': True, 'reaction_used': False, 'reaction_spent': False}
    source, level, mode = req.shield_source, req.spell_slot_level, req.metamagic
    options = _options(session, target, marker, component_others)
    if source is None and level is None and mode is None:
        level = next((option['spell_slot_level'] for option in options
            if option.get('spell_slot_level') is not None and option.get('metamagic') is None), None)
    if not any(option.get('shield_source') == source and option.get('spell_slot_level') == level
            and option.get('metamagic') == mode for option in options):
        raise HTTPException(409, '当前不能使用所选护盾术资源，可放弃原选择。')
    resource = pay_shield_spell(target, slot_level=level, shield_source=source, metamagic=mode,
        component_others=component_others, session=session)
    clock = budget(session)
    clock.used.append(str(target.id))
    save_budget(session, clock)
    payment = {'origin_fingerprint': marker['fingerprint'], 'request': req.model_dump(),
        'resource': resource, 'remaining_slots': deepcopy(target.spell_slots)}
    marker['payment'] = {**payment, 'fingerprint': combat_command_fingerprint(payment)}
    persist_pending_exploration_reaction(session, pending)
    return _effect(marker, payment, 'pending')


def require_trap_shield_payment(session, target, pending, *, require_live=True):
    marker = require_trap_shield_origin(session, target, pending, require_live=require_live)
    payment = marker.get('payment')
    if not isinstance(payment, dict):
        raise _conflict()
    frozen = {key: value for key, value in payment.items() if key not in {'fingerprint', 'settled_effect'}}
    if (payment.get('origin_fingerprint') != marker['fingerprint']
            or payment.get('fingerprint') != combat_command_fingerprint(frozen)
            or require_live and str(target.id) not in budget(session).used):
        raise _conflict()
    return payment


def settle_trap_shield(session, target, pending, *, outcome):
    """Return paid AC/hit changes while the caller owns the effect timer and the original injury."""
    if outcome not in {'resolved', 'countered', 'cancelled'}:
        raise _conflict()
    payment = require_trap_shield_payment(session, target, pending, require_live=outcome != 'cancelled')
    if effect := payment.get('settled_effect'):
        if effect.get('outcome') != outcome:
            raise _conflict()
        return deepcopy(effect)
    effect = _effect(pending[PARENT], payment, outcome)
    payment['settled_effect'] = deepcopy(effect)
    if (pending_exploration_reaction(session) or {}).get('id') == pending['id']:
        persist_pending_exploration_reaction(session, pending)
    return effect
