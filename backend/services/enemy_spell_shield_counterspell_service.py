"""Suspend a character's paid spell while an enemy's defense can be countered."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _effect, _enemy
from services.instant_counterspell_service import advance, matches, prompt, record_resolution, save
from services.state_revision_service import mark_session_revision_changed


KIND = 'enemy_spell_shield'
EFFECTS = 'enemy_spell_shield_effects'
WAITING = 'pending_enemy_spell_shield'
ABSORB_KIND = 'enemy_spell_absorb'
ABSORB_EFFECTS = 'enemy_spell_absorb_effects'
ABSORB_WAITING = 'pending_enemy_spell_absorb'
ENEMY_SPELL_DEFENSE_KINDS = {KIND, ABSORB_KIND}


def parent_matches(combat, window):
    caster_id = window.cast_state['original_caster_id']
    return get_turn_state(combat, caster_id).get('pending_spell') == window.pending_snapshot


async def participants(db, session, window):
    caster = await db.get(Character, window.cast_state['original_caster_id'])
    enemy = _enemy(session, window.caster_id)
    present = (caster is not None and str(caster.session_id) == str(session.id)
        and present_in_scene(caster, session) and enemy is not None
        and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session))
    return caster, enemy, present


def _receipt(session, window):
    origin = window.cast_state['origin']
    row = combat_receipt(session, origin['receipt_key'])
    if (row and row.combat_id == window.combat_id
            and row.actor_character_id == window.cast_state['original_caster_id']
            and row.fingerprint == combat_command_fingerprint(origin['payload'])
            and (row.response or {}).get('pending_spell_id') == origin['pending_spell_id']):
        return row.response
    return None


def _require_ray_receipt(session, combat_id, actor_id, key, payload):
    row = combat_receipt(session, key)
    if (row is None or row.response is None or row.combat_id != combat_id
            or row.actor_character_id != actor_id or row.fingerprint != combat_command_fingerprint(payload)):
        raise HTTPException(409, '灼热射线的原施法或反应回执已改变，请刷新。')
    return row.response


def require_active_ray_roll_receipt(session, combat_id, caster_id, pending):
    origin = pending.get('ray_roll_origin')
    if origin is None:
        return  # A previously prepared spell may predate proposal provenance.
    payload, key = origin['payload'], origin['key']
    response = _require_ray_receipt(session, combat_id, caster_id, key, payload)
    if key != f"spell-roll:{payload.get('request_id')}" or response.get('pending_spell_id') != pending['pending_spell_id']:
        raise HTTPException(409, '灼热射线的原施法提议已改变，请刷新。')


def require_active_ray_parent_receipts(session, combat_id, caster_id, pending, origin):
    require_active_ray_roll_receipt(session, combat_id, caster_id, pending)
    spell_id = pending['pending_spell_id']
    key = origin['receipt_key']
    response = _require_ray_receipt(session, combat_id, caster_id, key, origin['payload'])
    if (key != f'spell-confirm:{spell_id}' or origin.get('source') != 'spell_confirm'
            or origin.get('pending_spell_id') != spell_id or response.get('pending_spell_id') != spell_id):
        raise HTTPException(409, '灼热射线的原施法确认已改变，请刷新。')
    for choice in pending['ray_sequence'].get('reactions', []):
        _require_ray_receipt(session, combat_id, str(choice['actor_id']), choice['key'], choice['payload'])
    for choice in pending.get('ray_defense_origins', []):
        _require_ray_receipt(session, combat_id, choice['actor_id'], choice['key'], choice['payload'])


def _area_roll_origin(pending):
    origin = pending.get('area_absorb_roll_origin')
    if origin is None and (pending.get('area_plan') or {}).get('kind') == 'thunderwave':
        origin = pending.get('area_roll_origin')
    return origin


def _require_saved_roll_receipt(session, combat_id, caster_id, pending, origin, label):
    payload = origin.get('payload') if isinstance(origin, dict) else None
    key = origin.get('key') if isinstance(origin, dict) else None
    if (not isinstance(payload, dict) or not payload.get('request_id')
            or key != f"spell-roll:{payload['request_id']}" or payload.get('caster_id') != caster_id
            or payload.get('combat_id') != combat_id or pending.get('combat_id') != combat_id
            or not pending.get('turn_token') or payload.get('expected_turn_token') != pending['turn_token']):
        raise HTTPException(409, f'原{label}的施法提议已改变，请刷新。')
    row = combat_receipt(session, key)
    if (row is None or row.combat_id != combat_id or row.actor_character_id != caster_id
            or row.fingerprint != combat_command_fingerprint(payload)
            or (row.response or {}).get('action') != 'spell_roll'
            or row.response.get('pending_spell_id') != pending.get('pending_spell_id')):
        raise HTTPException(409, f'原{label}的施法提议回执已改变，请刷新。')


def require_area_absorb_roll_receipt(session, combat_id, caster_id, pending):
    _require_saved_roll_receipt(session, combat_id, caster_id, pending, _area_roll_origin(pending), '范围法术')


def require_acid_absorb_roll_receipt(session, combat_id, caster_id, pending):
    _require_saved_roll_receipt(session, combat_id, caster_id, pending, pending.get('acid_absorb_roll_origin'), '酸液飞溅')


def _require_save_damage_absorb_ancestors(session, window, family):
    from services.combat_acid_splash_service import active_acid_damage_checkpoint

    cast, pending = window.cast_state, window.pending_snapshot
    area = family == 'area'
    verify_roll = require_area_absorb_roll_receipt if area else require_acid_absorb_roll_receipt
    active_damage = active_area_damage_checkpoint if area else active_acid_damage_checkpoint
    label = '范围法术' if area else '酸液飞溅'
    verify_roll(session, window.combat_id, cast['original_caster_id'], pending)
    checkpoint = pending.get(f'{family}_damage')
    if (pending.get('turn_token') != window.turn_token or not _save_damage_confirmation_matches(pending, cast['origin'])
            or cast[f'{family}_target_id'] != window.caster_id or not isinstance(checkpoint, dict)
            or not active_damage(pending, checkpoint, window.caster_id)):
        raise HTTPException(409, f'原{label}的施法确认已改变，请刷新。')
    sequence = pending[f'{family}_sequence']
    for choice in [*sequence.get('reactions', []), *pending.get(f'{family}_absorb_origins', [])]:
        key, actor_id, payload = choice.get('key'), str(choice.get('actor_id') or ''), choice.get('payload')
        row = combat_receipt(session, key) if isinstance(key, str) else None
        if (not isinstance(payload, dict) or not row or row.response is None
                or row.combat_id != window.combat_id or row.actor_character_id != actor_id
                or row.fingerprint != combat_command_fingerprint(payload)):
            raise HTTPException(409, f'原{label}的先前反应回执已改变，请刷新。')


def _save_damage_confirmation_matches(pending, origin):
    pending_id = pending.get('pending_spell_id')
    payload = origin.get('payload')
    return (bool(pending_id) and origin.get('source') == 'spell_confirm'
        and origin.get('pending_spell_id') == pending_id and origin.get('receipt_key') == f'spell-confirm:{pending_id}'
        and isinstance(payload, dict) and payload.get('pending_spell_id') == pending_id
        and pending.get('confirmation_payload') == payload)


def require_origin_receipt(session, window):
    saved = _receipt(session, window)
    waiting = (saved or {}).get('reaction_prompt') or {}
    if (not saved or not saved.get('pending_counterspell')
            or waiting.get('instant_spell_id') != window.pending_spell_id
            or waiting.get('pending_reaction_id') != window.reaction_id):
        defense = '吸收元素' if window.cast_state['parent_kind'] == ABSORB_KIND else '护盾术'
        raise HTTPException(409, f'原法术的敌方{defense}反制回执已改变，请刷新。')
    if window.cast_state.get('ray_index'):
        require_active_ray_parent_receipts(session, window.combat_id, window.cast_state['original_caster_id'],
            window.pending_snapshot, window.cast_state['origin'])
    if window.cast_state.get('area_target_id'):
        _require_save_damage_absorb_ancestors(session, window, 'area')
    if window.cast_state.get('acid_target_id'):
        _require_save_damage_absorb_ancestors(session, window, 'acid')


def _settle(db, session, combat, window, pending, enemy, outcome):
    save(session, window, remove=True)
    _clear_defense(combat, window)
    window.outcome = outcome
    record_resolution(db, session, window)
    for key in (WAITING, ABSORB_WAITING, 'pending_defense', 'pending_counterspell', 'pending_save'):
        pending.pop(key, None)
    if window.cast_state['parent_kind'] == ABSORB_KIND:
        return _settle_absorb(session, combat, window, pending, enemy, outcome)

    from services.enemy_shield_service import apply_enemy_shield

    effect = _effect(window, outcome=outcome)
    if window.cast_state.get('ray_index'):
        effect['ray_index'] = window.cast_state['ray_index']
    missile = window.cast_state['magic_missile']
    if outcome == 'resolved':
        apply_enemy_shield(session, combat, enemy, window.cast_state['payment']['slot_level'])
        if missile:
            effect['spell_blocked'] = True
        else:
            roll = pending['attack_roll']
            roll.update(target_ac=roll['target_ac'] + 5, hit=False, is_crit=False, forced_crit=None)
            pending.update(hit=False, is_crit=False)
            effect['new_ac'] = roll['target_ac']
    pending.setdefault(EFFECTS, []).append(effect)
    return effect


def _settle_absorb(session, combat, window, pending, enemy, outcome):
    from services.enemy_absorb_elements_service import apply_enemy_absorb

    cast = window.cast_state
    payment = cast['payment']
    effect = {'type': 'absorb_elements', 'source': 'enemy_spell', 'reactor_id': window.caster_id,
        'reactor_name': cast['actor_name'], 'spell_slot_level': payment['slot_level'],
        'slot_used': payment['slot_used'], 'damage_type': payment['damage_type'],
        'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled'}
    if cast.get('ray_index'):
        effect['ray_index'] = cast['ray_index']
    if cast.get('area_target_id'):
        effect['area_target_id'] = cast['area_target_id']
    if cast.get('acid_target_id'):
        effect['acid_target_id'] = cast['acid_target_id']
    if outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, payment))
    if 'original_damage' in payment:
        effect['original_damage'] = payment['original_damage']
        if outcome != 'cancelled':
            effect['reduced_damage'] = (payment.get('reduced_damage', payment['original_damage'])
                if outcome == 'resolved' else payment['original_damage'])
            effect['damage_prevented'] = effect['original_damage'] - effect['reduced_damage']
    pending[cast['damage_key']]['enemy_absorb_effect'] = effect
    pending.setdefault(ABSORB_EFFECTS, []).append(effect)
    return effect


async def _stage_paid_defense(db, *, session, combat, caster, enemy, pending, spell, cast_state,
        kind, payment, details):
    from services.combat_spell_hit_reaction_service import SpellHitPending

    absorb = kind == ABSORB_KIND
    waiting, title = (ABSORB_WAITING, '吸收元素') if absorb else (WAITING, '护盾术')
    mark_session_revision_changed(session)
    caster_id, defender_id, identity = str(caster.id), str(enemy['id']), str(uuid4())
    pending.update(pending_defense=True, pending_save=True, pending_counterspell=True,
        slot_already_consumed=True, cast_costs_paid=True, **{waiting: True})
    caster_state = get_turn_state(combat, caster_id)
    caster_state['pending_spell'] = deepcopy(pending)
    save_turn_state(combat, caster_id, caster_state)
    defender_state = get_turn_state(combat, defender_id)
    defender_state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, defender_id, defender_state)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=defender_id, pending_spell_id=identity, pending_snapshot=deepcopy(pending),
        cast_state={'origin': deepcopy(cast_state['origin']), 'parent_cast_state': deepcopy(cast_state),
            'spell': deepcopy(spell), 'parent_kind': kind, 'original_caster_id': caster_id,
            'actor_name': enemy['name'], 'payment': payment, **details},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=defender_id, side='enemy',
            spell_name=title, spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        raise SpellHitPending(prompt(window, actor))
    _settle(db, session, combat, window, pending, _enemy(session, defender_id), window.outcome)


async def stage_enemy_spell_shield(db, *, session, combat, caster, enemy_id, pending, spell, cast_state,
        magic_missile=False, ray_index=None):
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    if ray_index is not None:
        from services.combat_ray_spell_service import active_ray_shield_index
        if active_ray_shield_index(pending, enemy_id) != ray_index:
            return
    enemy = _enemy(session, enemy_id)
    if enemy is None or not character_knows_shield(enemy) or not present_in_scene(caster, session):
        return
    others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, enemy, pending.get('attack_roll'),
        component_others=others, magic_missile=magic_missile)
    if choice is None:
        return
    payment = pay_enemy_shield(session, combat, enemy, choice, component_others=others)
    await _stage_paid_defense(db, session=session, combat=combat, caster=caster, enemy=enemy, pending=pending,
        spell=spell, cast_state=cast_state, kind=KIND, payment=payment,
        details={'magic_missile': magic_missile, **({'ray_index': ray_index} if ray_index is not None else {})})


def active_area_damage_checkpoint(pending, checkpoint, target_id):
    plan, sequence = pending.get('area_plan') or {}, pending.get('area_sequence') or {}
    phase = (pending.get('save_resolution') or {}).get('phase') or {}
    targets, index = sequence.get('targets') or [], sequence.get('index')
    shared = sequence.get('shared_damage') or {}
    checkpoints = sequence.get('checkpoints') or {}
    return (sequence.get('phase') == 'defenses' and type(index) is int and 0 <= index < len(targets)
        and targets[index] == target_id and targets == plan.get('creature_ids') == pending.get('target_ids')
        and checkpoints.get(target_id) == checkpoint and not checkpoint.get('defense_offered')
        and not sequence.get('results') and checkpoint.get('shared_damage_roll') is True
        and bool(sequence.get('event_id')) and type(shared.get('raw')) is int and shared['raw'] > 0
        and checkpoint.get('raw_damage') == shared['raw'] and checkpoint.get('dice_detail') == shared.get('dice')
        and checkpoint.get('save_ability') == (phase.get('signature') or {}).get('save_ability')
        and not phase.get('remaining') and not phase.get('pending_target')
        and isinstance(checkpoint.get('save_result'), dict)
        and checkpoint['save_result'] == (phase.get('results') or {}).get(target_id)
        and isinstance(checkpoint.get('save_damage'), dict)
        and bool(checkpoint.get('components')))


async def stage_enemy_spell_absorb(db, *, session, combat, caster, enemy_id, pending, spell, cast_state,
        damage_checkpoint, ray_index=None, area_target_id=None, acid_target_id=None):
    """Stage a paid enemy defense after an authentic attack or damage save."""
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.spell_component_service import session_component_others

    area = area_target_id is not None
    acid = acid_target_id is not None
    damage_key = ('area_damage' if area else 'acid_damage' if acid
        else 'ray_damage' if ray_index is not None else 'single_damage')
    if (cast_state['origin'].get('source') != 'spell_confirm'
            or not pending.get('cast_costs_paid') or not pending.get('slot_already_consumed')
            or damage_checkpoint is not pending.get(damage_key) or not damage_checkpoint.get('rolled')
            or damage_checkpoint.get('application') or damage_checkpoint.get('resolved')
            or damage_checkpoint.get('enemy_absorb_effect')
            or bool(pending.get('ray_sequence')) != (ray_index is not None)):
        return
    if area:
        if (ray_index is not None or area_target_id != enemy_id or _area_roll_origin(pending) is None
                or not active_area_damage_checkpoint(pending, damage_checkpoint, area_target_id)):
            return
        require_area_absorb_roll_receipt(session, str(combat.id), str(caster.id), pending)
        if pending.get('turn_token') != turn_token(combat) or not _save_damage_confirmation_matches(pending, cast_state['origin']):
            raise HTTPException(409, '原范围法术的施法确认已改变，请刷新。')
    elif acid:
        from services.combat_acid_splash_service import active_acid_damage_checkpoint, is_acid_splash

        if (ray_index is not None or acid_target_id != enemy_id or not is_acid_splash(spell)
                or 'acid_absorb_roll_origin' not in pending
                or not active_acid_damage_checkpoint(pending, damage_checkpoint, acid_target_id)):
            return
        require_acid_absorb_roll_receipt(session, str(combat.id), str(caster.id), pending)
        if pending.get('turn_token') != turn_token(combat) or not _save_damage_confirmation_matches(pending, cast_state['origin']):
            raise HTTPException(409, '原酸液飞溅的施法确认已改变，请刷新。')
    elif pending.get('target_ids') != [enemy_id] or (pending.get('attack_roll') or {}).get('hit') is not True:
        return
    if ray_index is not None:
        from services.combat_ray_spell_service import active_ray_absorb_index, is_ray_spell

        if (type(ray_index) is not int or not is_ray_spell(spell)
                or active_ray_absorb_index(pending, enemy_id, damage_checkpoint) != ray_index):
            return
    enemy = _enemy(session, enemy_id)
    if enemy is None or not present_in_scene(caster, session):
        return
    others = await session_component_others(db, session)
    payment = enemy_absorb_payment_choice(session, combat, enemy, damage_checkpoint.get('components') or [],
        component_others=others)
    if payment is None:
        return
    payment = pay_enemy_absorb(session, combat, enemy, payment, component_others=others)
    await _stage_paid_defense(db, session=session, combat=combat, caster=caster, enemy=enemy, pending=pending,
        spell=spell, cast_state=cast_state, kind=ABSORB_KIND, payment=payment,
        details={'damage_key': damage_key,
            **({'ray_index': ray_index} if ray_index is not None else {}),
            **({'area_target_id': area_target_id} if area else {}),
            **({'acid_target_id': acid_target_id} if acid else {})})


def attach_settled_shields(confirmed, pending):
    if not pending.get(EFFECTS):
        return
    effects = deepcopy(pending[EFFECTS])
    confirmed.dice_detail['enemy_shields'] = effects
    confirmed.log_dice_result['enemy_shields'] = effects
    effect = effects[-1]
    confirmed.log_dice_result['reaction_effect'] = effect
    if effect['hit_blocked'] and 'new_ac' in effect and 'ray_index' not in effect:
        confirmed.dice_detail['spell_blocked'] = True
        confirmed.narration += '目标的护盾术挡下了原法术攻击。'


def attach_settled_absorptions(confirmed, pending):
    if pending.get(ABSORB_EFFECTS):
        effects = deepcopy(pending[ABSORB_EFFECTS])
        confirmed.dice_detail['enemy_absorptions'] = effects
        confirmed.log_dice_result['enemy_absorptions'] = effects
        confirmed.log_dice_result['reaction_effect'] = effects[-1]


async def _continue_parent(db, session, combat, window, caster, pending, outcome, root_intact,
        *, resume_after_target_loss=False):
    from services.combat_banishment_return_ray_service import RayReturnPending, ray_return_event
    from services.combat_banishment_return_spell_service import begin_spell_return
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending, _cancel_spell
    from services.combat_spell_save_phase_service import SpellSavePending

    cast = window.cast_state
    caster_id = cast['original_caster_id']
    if outcome == 'cancelled' and not resume_after_target_loss:
        previous = get_turn_state(combat, caster_id) if not root_intact else None
        confirmed = _cancel_spell(combat, caster_id, pending, caster=caster)
        if cast.get('ray_index'):
            from services.combat_ray_spell_service import retain_cancelled_ready_ray_results
            retain_cancelled_ready_ray_results(confirmed, pending['ray_sequence'])
        if previous is not None:
            save_turn_state(combat, caster_id, previous)
            confirmed.turn_state = previous
        message = '原法术参与者已离场，结束等待并保留已付施法资源。'
        confirmed.narration = confirmed.mechanical_narration = message
        confirmed.combat_over = bool(cast.get('closing_combat') or not session.combat_active)
    else:
        pending['hit_resolution'] = deepcopy(cast['parent_cast_state'])
        try:
            confirmed = await confirm_pending_spell(db, session_id=session.id, session=session,
                combat_obj=combat, caster=caster, caster_entity_id=caster_id, pending=pending,
                spell=cast['spell'], state=session.game_state or {},
                enemies=list((session.game_state or {}).get('enemies', [])), damage_values=None,
                check_combat_outcome_func=check_and_cleanup_combat_outcome)
        except (SpellHitPending, SpellSavePending) as waiting:
            return build_waiting_spell_response(session=session, combat=combat, caster=caster,
                pending=pending, prompt=waiting.prompt)
        except RayReturnPending as waiting:
            return waiting.response, ray_return_event(caster, waiting.response)

    attach_settled_shields(confirmed, pending)
    attach_settled_absorptions(confirmed, pending)
    response, event = build_confirmed_spell_response(db, session=session, combat=combat,
        caster=caster, confirmed=confirmed)
    response.update(pending_counterspell=False, pending_defense=False, pending_save=False,
        pending_spell_id=pending['pending_spell_id'], reaction_prompt=None)
    if outcome != 'cancelled' or resume_after_target_loss:
        return await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=cast['origin'], response=response, event=event)
    return response, event


async def continue_cast(db, session, combat, window):
    from services.combat_banishment_service import is_banished
    from services.combat_confirmed_spell_response_service import build_waiting_spell_response

    cast = window.cast_state
    caster, enemy, present = await participants(db, session, window)
    caster_present = caster is not None and str(caster.session_id) == str(session.id) and present_in_scene(caster, session)
    if caster is None or str(caster.session_id) != str(session.id):
        caster = SimpleNamespace(id=cast['original_caster_id'], name='原施法者',
            is_player=True, class_resources={}, spell_slots={}, concentration=None)
    pending = deepcopy(window.pending_snapshot)
    saved_targets = 'area' if cast.get('area_target_id') else 'acid' if cast.get('acid_target_id') else None
    receipt = _receipt(session, window)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=prompt(window, actor))
    else:
        intact = parent_matches(combat, window)
        outcome = window.outcome if present and matches(session, combat, window) and not cast.get('closing_combat') else 'cancelled'
        effect = _settle(db, session, combat, window, pending, enemy, outcome)
        resume_after_target_loss = False
        surviving_parent = (outcome == 'cancelled' and intact and caster_present
            and session.combat_active and not cast.get('closing_combat'))
        if cast.get('ray_index'):
            pending.setdefault('ray_defense_origins', []).extend(
                {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
                for choice in window.choices)
            resume_after_target_loss = surviving_parent and is_banished(enemy)
            if resume_after_target_loss:
                effect['cancelled_action'] = 'ray_spell'
        elif saved_targets:
            pending.setdefault(f'{saved_targets}_absorb_origins', []).extend(
                {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
                for choice in window.choices)
            resume_after_target_loss = surviving_parent and (enemy is None or not present_in_scene(enemy, session)
                or int(enemy.get('hp_current') or 0) <= 0)
            if resume_after_target_loss:
                pending[f'{saved_targets}_damage']['enemy_absorb_target_absent'] = True
        response, event = await _continue_parent(db, session, combat, window, caster, pending, outcome, intact,
            resume_after_target_loss=resume_after_target_loss)
        response['reaction_effect'] = effect
        event.reaction_effect = effect
    if receipt is not None:
        origin = cast['origin']
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=cast['original_caster_id'], payload=origin['payload'], response=response)
        from services.combat_spell_save_decision_service import remember_bardic_spell_response
        await remember_bardic_spell_response(db, session=session, combat=combat, origin=origin,
            caster_response=response, prompt=event.reaction_prompt)
        if cast.get('ray_index') and pending['ray_sequence'].get('reactions'):
            from services.combat_ray_spell_service import sync_ray_choice_receipts
            await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
                sequence=pending['ray_sequence'], response=response, prompt=event.reaction_prompt)
        if saved_targets and pending[f'{saved_targets}_sequence'].get('reactions'):
            from services.combat_ray_spell_service import sync_ray_choice_receipts

            await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
                sequence=pending[f'{saved_targets}_sequence'], response=response, prompt=event.reaction_prompt,
                retain_viewer_prompt=True)
    return response, event
