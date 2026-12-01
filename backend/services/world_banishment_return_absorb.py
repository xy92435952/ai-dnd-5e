"""Absorb the saved world-return injury without inventing an initiative turn.

Caller validates original return authority, persists the event and owns commit.
Only original hazard/save facts are read; this module never rolls or injures.
"""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from services.combat_reaction_component_service import absorb_elements_component_options, pay_absorb_elements

from services.combat_command_service import combat_command_fingerprint
from services.combat_damage_service import normalize_damage_type
from services.combat_hazard_service import preview_hazard_damage
from services.combat_reaction_service import (
    ABSORB_ELEMENTS_DAMAGE_TYPES, absorb_elements_resources, choose_absorb_elements_resource,
    absorb_elements_feat_offered, absorb_elements_paid_source_matches, artificer_absorb_offer,
    describe_absorb_elements_resource, matches_absorb_elements_option,
)
from services.exploration_counter_context import budget, save_budget
from services.exploration_trap_absorb_service import RESOURCE_FIELDS
from services.long_casting_clock_service import world_tick

PARENT = '_world_banishment_return'


def _fingerprint(event):
    return combat_command_fingerprint({key: event.get(key) for key in
        ('id', 'key', 'target_id', 'hazard', 'save')})


def _paid_parent(event):
    return {key: deepcopy(event.get(key)) for key in
        ('id', 'key', 'target_id', 'actor_id', 'trigger_user_id', 'position', 'hazard', 'save')}


def _offer_fingerprint(event, offer):
    version = offer.get('version')
    if version in {3, 4}:
        selection = {key: offer.get(key) for key in ('version', 'world_tick', 'prompt_id', 'initial_magic_initiate')}
        if version == 4:
            selection['initial_artificer_choices'] = offer.get('initial_artificer_choices')
        return combat_command_fingerprint({'parent': _paid_parent(event), 'selection': selection})
    return combat_command_fingerprint(_paid_parent(event)) if version == 2 else _fingerprint(event)


def _offered_feat(event, offer, source, level):
    return (offer.get('version') in ({3, 4} if source == 'magic_initiate' else {4})
        and absorb_elements_feat_offered(offer, source, level)
        and offer.get('fingerprint') == _offer_fingerprint(event, offer))


def _payment_stamp(payment):
    return combat_command_fingerprint({key: payment.get(key) for key in
        ('version', 'parent', 'prompt', 'request', 'world_tick', 'target_id',
         'slot_used', 'slot_level', 'damage_type', 'remaining_slots',
         *(key for key in RESOURCE_FIELDS if key in payment))})


def require_world_return_absorb_payment(session, event, target):
    """Validate the immutable paid parent before another reaction or settlement."""
    payment = event.get('absorb_payment')
    if (not isinstance(payment, dict) or payment.get('version') != 1
            or payment.get('target_id') != str(target.id)
            or payment.get('parent') != _paid_parent(event)
            or payment.get('stamp') != _payment_stamp(payment)):
        raise HTTPException(409, '已付吸收元素的原返场、伤害或费用记录已改变。')
    source = payment.get('absorb_elements_source')
    if (not absorb_elements_paid_source_matches(payment.get('request') or {}, payment)
            or (source and not _offered_feat(event, event.get('absorb_offer') or {}, source, payment.get('slot_level')))):
        raise HTTPException(409, '已付吸收元素的原施法来源已改变。')
    return payment


def settle_world_return_absorb(session, event, target, *, outcome):
    """Activate only a resolved original spell; paid cancellations keep their cost."""
    payment = require_world_return_absorb_payment(session, event, target)
    if outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原吸收元素尚未完成反制结算。')
    if payment.get('settled_outcome'):
        if payment['settled_outcome'] != outcome:
            raise HTTPException(409, '原吸收元素的结算结果不能改变。')
        return deepcopy(payment['settled_effect'])
    if outcome == 'resolved' and payment['world_tick'] != world_tick(session):
        raise HTTPException(409, '原吸收元素的探索时段已改变。')
    effect = _effect(payment, outcome)
    if outcome == 'resolved':
        from services.combat_absorb_elements_service import apply_world_absorb_elements_state
        effect.update(apply_world_absorb_elements_state(target, payment['damage_type'],
            payment['slot_level'], session=session))
    payment.update(settled_outcome=outcome, settled_effect=deepcopy(effect))
    return effect


def _effect(payment, outcome):
    return {'slot_used': payment['slot_used'], 'slot_level': payment['slot_level'],
        'damage_type': payment['damage_type'], 'damage_dice': f'{payment["slot_level"]}d6',
        'reaction_used': True, 'reaction_spent': True, 'outcome': outcome,
        'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled',
        'remaining_slots': deepcopy(payment['remaining_slots']),
        **{key: payment[key] for key in RESOURCE_FIELDS if key in payment}}


async def _options(db, session, event, target, *, offer=None, component_others=None):
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_banishment_service import is_banished
    from services.spell_component_service import session_component_others
    kind = normalize_damage_type((event.get('hazard') or {}).get('damage_type'))
    if (session.combat_active or kind not in ABSORB_ELEMENTS_DAMAGE_TYPES
            or str(target.id) in budget(session).used or is_banished(target)
            or not can_take_reaction(target)):
        return [], None
    before = preview_hazard_damage(target, event['hazard'], event.get('save'))['resolution']['damage']
    if before <= 0:
        return [], None
    shadow = SimpleNamespace(**{key: deepcopy(getattr(target,key,None)) for key in
        ('char_class','subclass','level','derived','class_resources','conditions','race','ability_scores')})
    shadow.conditions = [*(shadow.conditions or []), f'{kind}_resistance']
    after = preview_hazard_damage(shadow,event['hazard'],event.get('save'))['resolution']['damage']
    options = []
    for resource in absorb_elements_resources(target):
        level = resource['spell_slot_level']
        source = resource.get('absorb_elements_source')
        if source and offer is not None and not _offered_feat(event, offer, source, level):
            continue
        label, cost = describe_absorb_elements_resource(resource)
        options.append({**resource, 'type': 'absorb_elements', 'label': label, 'cost': cost,
            'damage_before': before, 'damage_after': after, 'extra_damage_dice': f'{level}d6',
            'effect': f'本次{kind}伤害 {before} → {after}；抗性保留到下一六秒时段，未推进时保留。'})
    others = await session_component_others(db, session) if component_others is None else component_others
    return absorb_elements_component_options(session, target, options, others=others), kind


async def offer_world_return_absorb(db, session, event, target):
    if isinstance(target,dict) or event.get('absorb_resolved') or event.get('absorb_payment') or event.get('result'):
        return None
    from services.character_control_service import character_operator, is_ai_controlled
    from services.exploration_reaction_service import pending_exploration_reaction
    if is_ai_controlled(session,target):
        return None
    operator = await character_operator(db,session,target)
    if not operator:
        return None
    options,kind = await _options(db,session,event,target)
    if not options:
        return None
    existing=pending_exploration_reaction(session)
    if existing and existing.get('type')=='absorb_elements' and existing.get(PARENT)==event['id']:
        return deepcopy(existing)
    prompt_id=f'explore:world-absorb:{uuid4()}'
    magic_initiate = any(option.get('absorb_elements_source') == 'magic_initiate' for option in options)
    artificer = artificer_absorb_offer(options)
    offer = {'version': 4 if artificer else 3 if magic_initiate else 2,
        'world_tick': world_tick(session), 'prompt_id': prompt_id}
    if magic_initiate:
        offer['initial_magic_initiate'] = True
    if artificer:
        offer['initial_artificer_choices'] = artificer
    event['absorb_offer'] = {**offer, 'fingerprint': _offer_fingerprint(event, offer)}
    return {'id':prompt_id,'type':'absorb_elements','trigger':'world_return_damage',
        'reactor_character_id':str(target.id),'reactor_character_name':target.name,
        'reactor_user_id':operator,'target_character_id':str(target.id),
        'target_character_name':target.name,'trigger_actor_user_id':event['trigger_user_id'],
        'trap_name':event['hazard'].get('label') or '返场危险','damage_type':kind,
        'damage_before':options[0]['damage_before'],'damage_after':options[0]['damage_after'],
        'options':options,'available_reactions':deepcopy(options),'can_decline':True,
        'context': '原危险与豁免已保存，尚未扣除生命值。' + ('选择吸收元素的施法资源，或放弃反应。'
            if artificer or magic_initiate else '选择吸收元素的环位，或放弃反应。'),
        PARENT:event['id']}


async def resolve_world_return_absorb(db, session, event, target, pending, req):
    from services.spell_component_service import session_component_others

    marker=event.get('absorb_offer') or {}
    expected = _offer_fingerprint(event, marker)
    if (session.combat_active or event.get('absorb_resolved') or event.get('absorb_payment') or event.get('result')
            or marker.get('version') not in {1, 2, 3, 4} or marker.get('fingerprint') != expected
            or marker.get('prompt_id')!=pending.get('id') or req.prompt_id!=pending.get('id')
            or pending.get(PARENT)!=event.get('id') or event.get('target_id')!=str(target.id)
            or pending.get('reactor_character_id')!=str(target.id)
            or req.reaction_type not in {'absorb_elements','decline'}):
        raise HTTPException(409,'原返场伤害或吸收选择已改变，请恢复原选择。')
    if req.reaction_type=='decline':
        return {'declined':True,'reaction_used':False,'reaction_spent':False}
    source = getattr(req, 'absorb_elements_source', None)
    level = getattr(req, 'spell_slot_level', None)
    mode = getattr(req, 'metamagic', None)
    others = await session_component_others(db, session)
    options, kind = await _options(db, session, event, target, offer=marker, component_others=others)
    selected = choose_absorb_elements_resource(target, slot_level=level, absorb_elements_source=source)
    if marker.get('world_tick') != world_tick(session) or not matches_absorb_elements_option(options, selected, mode):
        raise HTTPException(409, '当前不能使用所选吸收元素资源，可放弃原选择。')
    resource = pay_absorb_elements(target, slot_level=level, absorb_elements_source=source, metamagic=mode,
        session=session, component_others=others)
    slots = dict(target.spell_slots or {})
    clock=budget(session)
    clock.used.append(str(target.id))
    save_budget(session,clock)
    payment = {'version': 1, 'parent': _paid_parent(event), 'prompt': deepcopy(pending),
        'request': {key: getattr(req, key, None) for key in
            ('prompt_id', 'character_id', 'reaction_type', 'spell_slot_level', 'indomitable_die',
                *(('metamagic',) if mode else ()), *(('absorb_elements_source',) if source else ()))},
        'world_tick': world_tick(session), 'target_id': str(target.id),
        'damage_type': kind, 'remaining_slots': deepcopy(slots), **resource}
    payment['stamp'] = _payment_stamp(payment)
    event['absorb_payment'] = payment
    return _effect(payment, 'pending')
