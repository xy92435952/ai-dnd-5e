"""Suspend a delegated ally's paid spell during an enemy's defense."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _effect, _enemy
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save, windows
from services.state_revision_service import mark_session_revision_changed

KIND = 'ai_ray_enemy_shield'
FLAG = 'ai_ray_enemy_shield_counterspell'
SPELL_KIND = 'ai_enemy_spell_shield'
SPELL_FLAG = 'ai_enemy_spell_shield_counterspell'
ABSORB_KIND = 'ai_enemy_spell_absorb'
ABSORB_FLAG = 'ai_enemy_spell_absorb_counterspell'
KINDS = {KIND, SPELL_KIND, ABSORB_KIND}
FLAGS = {FLAG, SPELL_FLAG, ABSORB_FLAG}
_MISMATCH = '原AI法术的敌方防御回执已改变，请刷新。'


def _original(combat, token, saved=None):
    from services.ai_counterspell_service import identity
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION

    if origin := (saved or {}).get(MANUAL_AI_COMPLETION):
        return deepcopy(origin)
    combat_id = str(combat.id)
    return {'receipt_key': identity(combat_id, token),
        'payload': {'combat_id': combat_id, 'expected_turn_token': token}}


def _require_receipt(session, combat, caster_id, origin):
    record = combat_receipt(session, origin['receipt_key'])
    if (not record or record.actor_character_id != caster_id or record.combat_id != str(combat.id)
            or record.fingerprint != combat_command_fingerprint(origin['payload']) or record.response is None):
        raise HTTPException(409, _MISMATCH)
    return record.response


def parent_matches(combat, window):
    cast = window.cast_state
    order = combat.turn_order or []
    caster_id = cast['original_caster_id']
    if (not 0 <= combat.current_turn_index < len(order)
            or str(order[combat.current_turn_index].get('character_id')) != caster_id
            or turn_token(combat) != window.turn_token):
        return False
    # During initial advance the enclosing AI command is still constructing the continuation.
    saved = cast.get('continuation')
    return saved is None or get_turn_state(combat, caster_id).get('ai_spell_continuation') == saved


def require_paid_ai_shield_receipts(session, combat, caster_id, saved):
    """Authenticate the original paid cast and the decisions already consumed by this frame."""
    original = _original(combat, saved['turn_token'], saved)
    response = _require_receipt(session, combat, caster_id, original)
    for choice in saved.get('return_receipts', []):
        _require_receipt(session, combat, choice['actor_id'],
            {'receipt_key': f"reaction:{choice['pending_reaction_id']}", 'payload': choice['payload']})
    for choice in saved.get('original_counterspell_choices', []):
        _require_receipt(session, combat, choice['actor_id'],
            {'receipt_key': f"reaction:{choice['event_id']}", 'payload': choice['payload']})
    return response


def require_ai_shield_origin(session, combat, window):
    cast = window.cast_state
    saved = cast.get('continuation')
    if saved is None or not parent_matches(combat, window):
        raise HTTPException(409, _MISMATCH)
    response = require_paid_ai_shield_receipts(session, combat, cast['original_caster_id'], saved)
    current = response.get('reaction_prompt') or {}
    if (not response.get('pending_counterspell') or current.get('instant_spell_id') != window.pending_spell_id
            or current.get('pending_reaction_id') != window.reaction_id):
        raise HTTPException(409, _MISMATCH)
    context = window.pending_snapshot
    original_hit = saved.get('hit_resolution') or {}
    original_spell = (original_hit.get('spell_data') or {}).get('name_en')
    if original_spell in {'Chromatic Orb', 'Chill Touch', 'Ray of Sickness', 'Shocking Grasp'} and context != original_hit:
        raise HTTPException(409, _MISMATCH)
    if cast['parent_kind'] == ABSORB_KIND:
        key = cast['damage_key']
        if _absorb_damage_key(context, context.get(key), window.caster_id) != key:
            raise HTTPException(409, _MISMATCH)
        if key == 'ray_damage':
            from services.combat_ai_ray_service import ai_ray_absorb_index

            if ai_ray_absorb_index(context, window.caster_id, context[key]) != cast.get('ray_index'):
                raise HTTPException(409, _MISMATCH)
        if key == 'area_damage' and cast.get('area_target_id') != window.caster_id:
            raise HTTPException(409, _MISMATCH)
    for choice in window.choices:
        _require_receipt(session, combat, choice['actor_id'],
            {'receipt_key': f"reaction:{choice['event_id']}", 'payload': choice['payload']})
    return response


def require_ai_shield_followup(record, parent):
    prefix = f'ai-counterspell:{record.combat_id}:'
    key = record.follow_spell_receipt
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION

    manual = (parent.response or {}).get(MANUAL_AI_COMPLETION) or {}
    if manual.get('receipt_key') == key and key.startswith('spell-confirm:'):
        payload = manual.get('payload') or {}
        if key == f"spell-confirm:{payload.get('pending_spell_id')}" and parent.fingerprint == combat_command_fingerprint(payload):
            return
    if not key.startswith(prefix):
        raise HTTPException(409, _MISMATCH)
    token = key[len(prefix):]
    payload = {'combat_id': record.combat_id, 'expected_turn_token': token}
    if (not token.endswith(':' + parent.actor_character_id)
            or parent.fingerprint != combat_command_fingerprint(payload)):
        raise HTTPException(409, _MISMATCH)


def bind_ai_shield(session, combat, reaction_prompt):
    window = windows(session).get(reaction_prompt.get('instant_spell_id'))
    if not window or window.cast_state.get('parent_kind') not in KINDS or not parent_matches(combat, window):
        raise HTTPException(409, _MISMATCH)
    cast = window.cast_state
    saved = get_turn_state(combat, cast['original_caster_id']).get('ai_spell_continuation') or {}
    if saved.get('hit_resolution') != window.pending_snapshot or saved.get('turn_token') != window.turn_token:
        raise HTTPException(409, _MISMATCH)
    cast['continuation'] = deepcopy(saved)
    save(session, window)


async def participants(db, session, window):
    caster = await db.get(Character, window.cast_state['original_caster_id'])
    enemy = _enemy(session, window.caster_id)
    caster_present = (caster is not None and str(caster.session_id) == str(session.id)
        and caster.hp_current > 0 and present_in_scene(caster, session))
    enemy_present = enemy is not None and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session)
    return caster_present, enemy, bool(enemy_present and caster_present)


def _defense_effect(window, outcome):
    cast = window.cast_state
    if cast['parent_kind'] == ABSORB_KIND:
        payment = cast['payment']
        original = payment['original_damage']
        effect = {'type': 'absorb_elements', 'source': ABSORB_KIND, 'reactor_id': window.caster_id,
            'reactor_name': cast['actor_name'], 'spell_slot_level': payment['slot_level'],
            'slot_used': payment['slot_used'], 'damage_type': payment['damage_type'],
            'original_damage': original, 'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled'}
        if cast['damage_key'] == 'acid_damage':
            effect['acid_target_id'] = window.caster_id
        if cast['damage_key'] == 'area_damage':
            effect['area_target_id'] = window.caster_id
        if cast['damage_key'] == 'ray_damage':
            effect['ray_index'] = cast['ray_index']
        if outcome in {'resolved', 'countered'}:
            reduced = payment['reduced_damage'] if outcome == 'resolved' else original
            effect.update(reduced_damage=reduced, damage_prevented=original - reduced)
        return effect
    effect = {**_effect(window, outcome=outcome), 'source': cast['parent_kind']}
    if cast['parent_kind'] == KIND:
        effect['ray_index'] = cast['ray_index']
    else:
        effect['spell_family'] = cast['spell_family']
    return effect


def _settle(db, session, combat, window, enemy, outcome):
    from services.enemy_shield_service import apply_enemy_shield

    save(session, window, remove=True)
    _clear_defense(combat, window)
    window.outcome = outcome
    record_resolution(db, session, window)
    effect = _defense_effect(window, outcome)
    if effect['type'] == 'absorb_elements':
        if outcome == 'resolved':
            from services.enemy_absorb_elements_service import apply_enemy_absorb
            effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        return effect
    if outcome == 'resolved':
        apply_enemy_shield(session, combat, enemy, effect['slot_level'])
    attack = window.pending_snapshot.get('attack_roll')
    name = window.cast_state['actor_name']
    target = f'第{effect["ray_index"]}束射线' if 'ray_index' in effect else window.pending_snapshot['spell_name']
    if outcome == 'resolved':
        if attack is not None:
            effect['new_ac'] = attack['target_ac'] + 5
        message = f'{name}以护盾术挡下{target}。'
    elif outcome == 'countered':
        message = f'{name}的护盾术被反制，继续结算{target}。'
    else:
        message = '原法术的参与者已经离场，结束护盾术等待并保留已付资源。'
    db.add(GameLog(session_id=session.id, role='system', content=message, log_type='combat',
        dice_result={'type': 'reaction', 'reaction_type': 'shield', 'reaction_effect': effect,
            'attack': deepcopy(attack)}))
    return effect


async def stage_ai_enemy_shield(db, *, session, combat, caster, target_id, context, spell_family, ray_index=None):
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    enemy = _enemy(session, target_id)
    if enemy is None or not character_knows_shield(enemy) or not present_in_scene(caster, session):
        return None
    others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, enemy, context.get('attack_roll'),
        component_others=others, magic_missile=spell_family == 'missile')
    if choice is None:
        return None
    if context['spell_data'].get('name_en') == 'Chromatic Orb':
        from services.combat_chromatic_orb_service import require_bound_chromatic_orb

        require_bound_chromatic_orb(context['spell_data'], context.get('chromatic_orb_plan'), context['spell_level'])
    payment = pay_enemy_shield(session, combat, enemy, choice, component_others=others)
    return await _stage_paid_defense(db, session=session, combat=combat, caster=caster, enemy=enemy,
        target_id=target_id, context=context, payment=payment, spell_title='护盾术',
        details={'parent_kind': KIND if spell_family == 'ray' else SPELL_KIND,
            **({'ray_index': ray_index} if spell_family == 'ray' else {'spell_family': spell_family})})


def _absorb_damage_key(context, checkpoint, target_id):
    if (not isinstance(checkpoint, dict) or context.get('ready_cast') or context.get('spell_target') != target_id
            or not checkpoint.get('rolled') or checkpoint.get('application') or checkpoint.get('resolved')
            or checkpoint.get('enemy_absorb_effect') or checkpoint.get('enemy_absorb_target_absent')
            or not checkpoint.get('components')):
        return None
    spell = context['spell_data']
    if spell.get('rules_version', '5e_2014') != '5e_2014':
        return None
    if spell.get('name_en') == 'Acid Splash' and context.get('acid_damage') is checkpoint:
        from services.combat_ai_acid_splash_service import ai_acid_damage_checkpoint
        return 'acid_damage' if ai_acid_damage_checkpoint(context, checkpoint, target_id) else None
    if context.get('area_damage') is checkpoint:
        from services.combat_ai_area_spell_service import ai_area_damage_checkpoint
        return 'area_damage' if ai_area_damage_checkpoint(context, checkpoint, target_id) else None
    if context.get('ray_damage') is checkpoint:
        from services.combat_ai_ray_service import ai_ray_absorb_index
        return 'ray_damage' if ai_ray_absorb_index(context, target_id, checkpoint) else None
    single = context.get('single_attack') or {}
    attack = context.get('attack_roll') or {}
    if (context.get('single_damage') is checkpoint and context.get('target_ids') == [target_id]
            and single.get('target_id') == target_id and single.get('hit_id')
            and attack.get('hit') is True and attack.get('spell_attack') is True):
        from services.combat_single_spell_service import require_ai_frost_damage, require_fire_bolt_damage

        if spell.get('name_en') == 'Fire Bolt':
            require_fire_bolt_damage(spell)
            return 'single_damage'
        if spell.get('name_en') == 'Ray of Frost':
            require_ai_frost_damage(spell)
            return 'single_damage'
        if spell.get('name_en') == 'Chromatic Orb':
            from services.combat_chromatic_orb_service import require_bound_chromatic_orb

            plan = require_bound_chromatic_orb(spell, context.get('chromatic_orb_plan'), context['spell_level'])
            dice = checkpoint.get('dice_detail') or {}
            if (dice.get('damage_type') == plan['damage_type']
                    and (dice.get('base_roll') or {}).get('notation') == plan['damage_dice']):
                return 'single_damage'
    return None


async def stage_ai_enemy_absorb(db, *, session, combat, caster, target_id, context, checkpoint):
    from services.combat_slow_spell_delay_service import spell_engine_handles_enemy_defense
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.spell_component_service import session_component_others

    if (not isinstance(caster, Character) or not spell_engine_handles_enemy_defense(session, combat, caster)
            or not present_in_scene(caster, session)):
        return
    order, index = combat.turn_order or [], combat.current_turn_index
    if not 0 <= index < len(order):
        return
    current = order[index]
    if current.get('is_enemy') or str(current.get('character_id')) != str(caster.id):
        return
    key = _absorb_damage_key(context, checkpoint, target_id)
    enemy = _enemy(session, target_id)
    if not key or enemy is None:
        return
    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, checkpoint['components'], component_others=others)
    if choice is None:
        return
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    details = {'parent_kind': ABSORB_KIND, 'damage_key': key}
    if key == 'ray_damage':
        details['ray_index'] = context['ray_sequence']['index'] + 1
    if key == 'area_damage':
        details['area_target_id'] = target_id
    effect = await _stage_paid_defense(db, session=session, combat=combat, caster=caster, enemy=enemy,
        target_id=target_id, context=context, payment=payment, spell_title='吸收元素', details=details)
    _apply_saved_absorb(context, key, effect)


async def _stage_paid_defense(db, *, session, combat, caster, enemy, target_id, context, payment, spell_title, details):
    from services.combat_ai_spell_hit_service import AiSpellHitPending

    mark_session_revision_changed(session)
    caster_id, identity, token = str(caster.id), str(uuid4()), turn_token(combat)
    defender_state = get_turn_state(combat, target_id)
    defender_state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, target_id, defender_state)
    saved = get_turn_state(combat, caster_id).get('ai_spell_continuation')
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=token,
        caster_id=target_id, pending_spell_id=identity, pending_snapshot=deepcopy(context),
        cast_state={'original_caster_id': caster_id, 'actor_name': enemy['name'], 'payment': payment,
            'origin': _original(combat, token, saved), **details},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name=spell_title, spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        incoming = await project(db, session, combat, actor, prompt(window, actor))
        raise AiSpellHitPending(incoming, deepcopy(window.pending_snapshot))
    return _settle(db, session, combat, window, _enemy(session, target_id), window.outcome)


def _apply_saved_absorb(context, key, effect):
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS

    checkpoint = context[key]
    if effect['cancelled']:
        effect['cancelled_action'] = {
            'acid_damage': 'acid_spell_target', 'ray_damage': 'ray_spell', 'area_damage': 'area_spell_target',
        }.get(key, 'spell_hit')
        checkpoint['enemy_absorb_target_absent'] = True
    checkpoint['enemy_absorb_effect'] = deepcopy(effect)
    context.setdefault(ABSORB_EFFECTS, []).append(deepcopy(effect))


def _apply_saved_shield(context, effect):
    family = effect.get('spell_family', 'ray')
    if effect['cancelled']:
        effect['cancelled_action'] = {'ray': 'ray_spell', 'missile': 'magic_missile', 'single': 'spell_hit'}[family]
    if family == 'missile':
        from services.combat_ai_magic_missile_service import apply_ai_missile_enemy_shield
        apply_ai_missile_enemy_shield(context, effect)
    elif family == 'single':
        from services.combat_ai_single_spell_service import apply_ai_single_enemy_shield
        apply_ai_single_enemy_shield(context, effect)
    else:
        from services.combat_ai_ray_service import apply_ai_ray_shield
        apply_ai_ray_shield(context, effect)


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.ai_counterspell_service import remember_result
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION, remember_manual_ai_completion

    cast = window.cast_state
    absorb = cast['parent_kind'] == ABSORB_KIND
    caster_id = cast['original_caster_id']
    result = deepcopy(_require_receipt(session, combat, caster_id, cast['origin']))
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        result['reaction_prompt'] = await project(db, session, combat, actor, prompt(window, actor))
        result = remember_manual_ai_completion(db, session, combat, caster_id, cast['continuation'], result)
        remember_result(session, combat, caster_id, window.turn_token, result)
        return {**result, 'reaction_effect': _defense_effect(window, None)}, result

    caster_present, enemy, present = await participants(db, session, window)
    closing = cast.get('closing_combat')
    intact = matches(session, combat, window) and not closing
    effect = _settle(db, session, combat, window, enemy, window.outcome if intact and present else 'cancelled')
    can_resume = enemy is not None or (absorb and cast['damage_key'] != 'ray_damage')
    if intact and caster_present and can_resume and window.choices:
        saved = deepcopy(cast['continuation'])
        if absorb:
            _apply_saved_absorb(saved['hit_resolution'], cast['damage_key'], effect)
        else:
            _apply_saved_shield(saved['hit_resolution'], effect)
        req = ReactionRequest(**window.choices[-1]['payload'])
        actor = await db.get(Character, req.character_id)
        return await resume_paid_ai_cast(db, session=session, combat=combat, character=actor, req=req,
            saved=saved, caster_id=caster_id, user_id=session.host_user_id or session.user_id,
            effect=effect, return_result=True, defer_publication=True)

    result.update(pending_save=False, pending_defense=False, pending_counterspell=False, reaction_prompt=None,
        player_can_react=False, combat_over=bool(closing or not session.combat_active),
        narration='原法术施法已结束，保留已结算的伤害及已付资源。')
    if cast['continuation'].get(MANUAL_AI_COMPLETION):
        result.update(action='spell', cancelled=True)
    if intact:
        from services.combat_banishment_return_ai_spell_service import finish_ai_spell_turn
        result = await finish_ai_spell_turn(db, session=session, combat=combat, actor_id=caster_id,
            actor_name=result['actor_name'], saved=cast['continuation'], result=result)
    elif parent_matches(combat, window):
        state = get_turn_state(combat, caster_id)
        state.pop('ai_spell_continuation', None)
        save_turn_state(combat, caster_id, state)
    result['ai_counter_complete'] = bool(closing or not result.get('pending_save'))
    remember_result(session, combat, caster_id, window.turn_token, result, complete=result['ai_counter_complete'])
    return {**result, 'reaction_effect': effect}, result
