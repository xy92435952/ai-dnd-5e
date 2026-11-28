"""Persist a paid spell before Shield and resume its hit or missile once."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_reaction_command_service import reaction_command_payload, require_reaction_trigger
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_reaction_service import calculate_shield_prevention
from services.combat_spell_roll_service import spell_attack_is_ranged, spell_requires_attack_roll
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import commit_revisioned

FRAME = 'pending_spell_hit'
STAGE = 'before_hit_confirmation'


class SpellHitPending(Exception):
    def __init__(self, prompt):
        self.prompt = prompt
        super().__init__('Waiting for the spell target to choose Shield')


async def stage_spell_hit(db, *, session, combat, caster, pending, spell, cast_state, damage_checkpoint=None, after_prompt=None):
    from services.combat_area_spell_service import area_target
    from services.combat_acid_splash_service import acid_target
    from services.combat_magic_missile_service import missile_shield_offered, missile_target
    acid = bool(pending.get('acid_sequence'))
    area = bool(pending.get('area_sequence'))
    darts = bool(pending.get('missile_sequence'))
    save_damage = (pending.get('blight_spell_policy') == 1 or pending.get('toll_spell_policy') == 1) and (
        damage_checkpoint is not None or after_prompt)
    if pending.get('area_plan') and not area and not after_prompt and damage_checkpoint is None:
        return  # An area has no attack/Shield stage, including an object-only area.
    shared_choice = (after_prompt or {}).get('trigger') == 'area_shared_damage'
    ids = pending.get('target_ids') or []
    current_target = ((after_prompt or {}).get('reactor_character_id') if shared_choice or (after_prompt or {}).get('area_push_pending') else
        area_target(pending) if area else missile_target(pending) if darts else
        acid_target(pending) if acid else ids[0] if ids else None)
    if current_target is None:
        return
    choosing_target = (after_prompt or {}).get('trigger') == 'ray_target_choice'
    if cast_state['origin'].get('source') == 'ready_spell':
        if not after_prompt and not cast_state['origin'].get('allow_hit_reactions', True):
            return
        from services.combat_ready_spell_hit_service import stage_ready_spell_hit
        pending['slot_already_consumed'] = True
        return await stage_ready_spell_hit(db, session=session, combat=combat,
            caster_id=str(caster.id), caster_name=caster.name, ready_action=cast_state['origin']['ready_action'],
            spell=spell, spell_name=pending['spell_name'], target_id=current_target,
            attack_roll=pending.get('attack_roll'), context={'pending': pending, 'cast_state': cast_state},
            engine='character', damage_checkpoint=damage_checkpoint, after_prompt=after_prompt)
    from services.combat_magic_missile_service import (
        is_magic_missile, magic_missile_trigger, shield_blocks_magic_missile,
    )
    missile = is_magic_missile(pending['spell_name'], spell)
    if (cast_state['origin'].get('source') not in {'spell_confirm', 'ready_wild_magic'} or pending.get('is_aoe') and not area
            or (not area and not acid and not choosing_target and not missile and not save_damage and (not spell_requires_attack_roll(pending['spell_name'], spell)
                or not (pending.get('attack_roll') or {}).get('hit')))
            or (not area and not acid and not darts and len(pending.get('target_ids') or []) != 1)
            or ((acid or area) and damage_checkpoint is None and after_prompt is None)):
        return
    target = caster if choosing_target else await db.get(Character, current_target)
    if target is None and cast_state['origin'].get('source') == 'spell_confirm' and not after_prompt:
        enemy = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                      if str(enemy.get('id')) == str(current_target)), None)
        if not enemy:
            return
        if damage_checkpoint is not None:
            if (damage_checkpoint.get('enemy_absorb_effect') or damage_checkpoint.get('enemy_absorb_target_absent')
                    or not (acid or area) and not (pending.get('attack_roll') or {}).get('hit')):
                return
            ray_index = None
            area_target_id = str(current_target) if area else None
            if not (acid or area) and pending.get('ray_sequence'):
                from services.combat_ray_spell_service import active_ray_absorb_index
                ray_index = active_ray_absorb_index(pending, current_target, damage_checkpoint)
                if ray_index is None:
                    return
            elif not (acid or area) and not pending.get('single_attack'):
                return
            from services.enemy_spell_shield_counterspell_service import stage_enemy_spell_absorb
            await stage_enemy_spell_absorb(db, session=session, combat=combat, caster=caster,
                enemy_id=str(current_target), pending=pending, spell=spell, cast_state=cast_state,
                damage_checkpoint=damage_checkpoint, ray_index=ray_index, area_target_id=area_target_id,
                acid_target_id=str(current_target) if acid else None)
            return
        ray_index = None
        if pending.get('ray_sequence'):
            from services.combat_ray_spell_service import active_ray_shield_index, is_ray_spell
            if not is_ray_spell(spell):
                return
            ray_index = active_ray_shield_index(pending, current_target)
            if ray_index is None:
                return
        if missile and not missile_shield_offered(pending, current_target):
            return
        if not shield_blocks_magic_missile(pending['spell_name'], spell, enemy):
            from services.enemy_spell_shield_counterspell_service import stage_enemy_spell_shield
            await stage_enemy_spell_shield(db, session=session, combat=combat, caster=caster,
                enemy_id=str(current_target), pending=pending, spell=spell, cast_state=cast_state,
                magic_missile=missile, **({'ray_index': ray_index} if ray_index is not None else {}))
        return
    if (not target or str(target.session_id) != str(session.id)
            or not after_prompt and shield_blocks_magic_missile(pending['spell_name'], spell, target)):
        return
    if damage_checkpoint is not None:
        from services.combat_spell_damage_choice_service import damage_trigger
        incoming = damage_trigger(target, caster_id=caster.id, caster_name=caster.name,
            attack_roll=pending.get('attack_roll'), spell=spell, checkpoint=damage_checkpoint,
            spell_name=pending['spell_name'], sequence=pending.get('ray_sequence'))
    elif missile:
        incoming = magic_missile_trigger(caster, target, spell_name=pending['spell_name'])
    elif not choosing_target and not acid and not area and not save_damage:
        incoming = capture_incoming_hit(target, attacker_id=caster.id, attacker_name=caster.name,
            attack_roll=pending['attack_roll'], damage=0, damage_type=None,
            is_ranged=spell_attack_is_ranged(spell))
    else:
        incoming = {}
    incoming.update(resolution_stage='before_damage' if damage_checkpoint is not None else STAGE,
        spell_hit_owner_id=str(caster.id))
    seq = pending.get('ray_sequence')
    if seq:
        incoming['ray_progress'] = {'current': seq['index'] + 1, 'total': len(seq['targets'])}
    prompt = after_prompt or await offer_incoming_reaction(db, session, combat, target, incoming)
    if not prompt:
        return
    pending['slot_already_consumed'] = True
    pending['pending_defense'] = True
    pending['pending_concentration'] = bool(after_prompt and not shared_choice and not after_prompt.get('area_push_pending') and after_prompt.get('ray_wait_kind') not in {'after_damage', 'target'}
        and ((after_prompt or {}).get('continuation') or {}).get('kind') != 'spell_save')
    pending['pending_after_damage'] = bool(after_prompt and after_prompt.get('ray_wait_kind') == 'after_damage')
    state = get_turn_state(combat, caster.id)  # Preserve the prompt when targeting oneself.
    state.update(pending_spell=deepcopy(pending))
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending_spell_id': pending['pending_spell_id'], 'reactor_id': str(target.id),
        'pending_reaction_id': prompt['pending_reaction_id'], 'cast_state': deepcopy(cast_state),
        'caster_name': caster.name, 'caster_is_player': caster.is_player}
    save_turn_state(combat, caster.id, state)
    raise SpellHitPending({**prompt, 'reactor_name': prompt.get('reactor_name') or target.name})


async def resolve_spell_hit(db, *, session, combat, character, req, paid_defense=None):
    from services.combat_area_spell_service import area_target
    from services.combat_acid_splash_service import acid_target
    from services.combat_magic_missile_service import missile_target
    target_state = get_turn_state(combat, character.id)
    incoming, _ = require_reaction_trigger(combat, character.id, req, target_state)
    caster_id = incoming.get('spell_hit_owner_id')
    state = get_turn_state(combat, caster_id)
    frame = state.get(FRAME) or {}
    pending = deepcopy(state.get('pending_spell') or {})
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('reactor_id') != str(character.id) or req.pending_spell_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or not pending or frame.get('pending_spell_id') != pending.get('pending_spell_id')
            or (area_target(pending) != str(character.id) if pending.get('area_sequence') else missile_target(pending) != str(character.id) if pending.get('missile_sequence') else acid_target(pending) != str(character.id) if pending.get('acid_sequence')
                else pending.get('target_ids') != [str(character.id)])):
        raise HTTPException(409, '原法术的命中确认已变化，请刷新。')
    damage_choice = incoming.get('resolution_stage') == 'before_damage'
    if not damage_choice and req.reaction_type not in {'shield', 'decline'}:
        raise HTTPException(409, '请先完成本次法术的护盾术选择。')
    caster = await db.get(Character, caster_id)
    cancelled = not caster or str(caster.session_id) != str(session.id)
    missile = incoming.get('trigger') == 'magic_missile'
    from services.combat_banishment_service import is_banished
    from services.combat_spell_hit_absence_service import cancelled_saved_spell_defense
    absent = await cancelled_saved_spell_defense(db, session, combat, character, incoming, req)
    if paid_defense is None and not cancelled and not absent and req.reaction_type in {'shield', 'absorb_elements'}:
        if damage_choice:
            from services.combat_spell_damage_choice_service import validate_spell_damage_reaction
            validate_spell_damage_reaction(character=character, combat=combat, state=target_state,
                incoming=incoming, req=req, session=session)
        else:
            validate_shield_choice(character, combat, target_state, incoming, caster_id, req, session=session)
        from contextlib import nullcontext
        from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY
        from services.spell_defense_counterspell_service import stage
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            response, event = await stage(db, session, combat, character, req, incoming,
                parent_id=caster_id, frame=frame, pending=pending)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        from api.combat._shared import _broadcast_combat
        await _broadcast_combat(session, combat, event, db=db)
        return response
    effect = absent or {'hit_blocked': False}
    if paid_defense and not cancelled and not absent:
        effect = apply_paid_spell_defense(character, combat, pending, incoming, req, paid_defense)
    elif damage_choice and not cancelled and not absent:
        from services.combat_spell_damage_choice_service import choose_spell_damage_reaction
        effect = choose_spell_damage_reaction(character=character, combat=combat, state=target_state,
            incoming=incoming, req=req, session=session, checkpoint=pending['area_damage' if pending.get('area_sequence') else 'single_damage' if pending.get('single_attack') else 'missile_damage' if pending.get('missile_sequence') else 'acid_damage' if pending.get('acid_sequence') else 'ray_damage'])
    target_state.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, target_state)
    state = get_turn_state(combat, caster_id)
    state.pop(FRAME, None)
    save_turn_state(combat, caster_id, state)
    pending.pop('pending_defense', None)
    pending['hit_resolution'] = frame['cast_state']  # Request-local; never publish the private continuation.

    if pending.get('single_attack') and not cancelled and not absent:
        from services.combat_single_spell_service import resume_single_reaction
        return await resume_single_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=frame['cast_state'])

    if pending.get('missile_sequence') and not cancelled and (not absent or not is_banished(caster)):
        from services.combat_magic_missile_continuation_service import resume_missile_reaction

        if absent:
            effect = {**(paid_defense or {}).get('effect', {}), **effect, 'cancelled_action': 'magic_missile'}
        return await resume_missile_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=frame['cast_state'])

    if pending.get('area_sequence') and not cancelled:
        from services.combat_area_spell_continuation_service import resume_area_reaction
        return await resume_area_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=frame['cast_state'])

    if pending.get('acid_sequence') and not cancelled:
        from services.combat_acid_splash_service import resume_acid_reaction
        return await resume_acid_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=frame['cast_state'])

    if pending.get('ray_sequence') and not cancelled:
        from services.combat_ray_spell_service import resume_ray_reaction
        return await resume_ray_reaction(db, session=session, combat=combat, caster=caster,
            character=character, pending=pending, req=req, effect=effect, cast_state=frame['cast_state'])

    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    if cancelled:
        caster = SimpleNamespace(id=caster_id, name=frame['caster_name'], is_player=frame['caster_is_player'])
        confirmed = _cancel_spell(combat, caster_id, pending)
    elif absent:
        confirmed = _cancel_spell(combat, caster_id, pending, caster=caster)
        cancelled = True
    else:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session, combat_obj=combat,
            caster=caster, caster_entity_id=caster_id, pending=pending, spell=frame['cast_state']['spell'],
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, check_combat_outcome_func=check_and_cleanup_combat_outcome)
    # A blocked hit has no damage application, but its Shield conditions still need to reach every client.
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    defender_state = {**build_character_target_state(character), 'entity_id': str(character.id),
        'target_name': character.name, 'spell_slots': dict(character.spell_slots or {}),
        'class_resources': dict(character.class_resources or {}),
        'condition_durations': dict(character.condition_durations or {}),
        'temporary_hp': get_temporary_hp(character), 'wild_shape_hp': get_wild_shape_hp(character)}
    confirmed.target_state = {**(confirmed.target_state or {}), **defender_state}
    confirmed.target_new_hp = character.hp_current
    confirmed.log_dice_result.update(target_state=confirmed.target_state,
        reaction_type=req.reaction_type, reaction_effect=deepcopy(effect))
    if not cancelled:
        outcome = ('抵消本次魔法飞弹。' if effect.get('spell_blocked') else '继续结算魔法飞弹伤害。') if missile else (
            '挡下本次法术攻击。' if effect['hit_blocked'] else '原法术攻击仍命中。')
        from services.combat_spell_damage_choice_service import reaction_label
        label = reaction_label(req.reaction_type)
        if effect.get('counterspelled'):
            label += '但被反制'
        confirmed.narration = (f"{character.name}{label}，"
            + outcome
            + '\n' + confirmed.narration)
    caster_response, event = build_confirmed_spell_response(db, session=session, combat=combat,
        caster=caster, confirmed=confirmed)
    caster_response.update(pending_save=False, pending_defense=False, reaction_prompt=None,
        pending_spell_id=pending['pending_spell_id'])
    origin = frame['cast_state']['origin']
    from services.combat_banishment_return_spell_service import begin_spell_return
    caster_response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
        origin=origin, response=caster_response, event=event)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=caster_id, payload=origin['payload'], response=caster_response)
    response = {**caster_response, 'action': 'spell', 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_effect': {**effect, 'class_resources': dict(character.class_resources or {})},
        'remaining_slots': dict(character.spell_slots or {}), 'class_resources': dict(character.class_resources or {}),
        'caster_turn_state': caster_response.get('turn_state'), '_caster_turn_state_owner_id': caster_id,
        'turn_state': get_turn_state(combat, character.id), '_turn_state_owner_id': str(character.id)}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=bool(caster_response.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    await _broadcast_combat(session, combat, event, db=db)
    return response


def validate_shield_choice(character, combat, state, incoming, caster_id, req, *, session=None):
    from services.combat_action_rules_service import can_take_reaction
    _, _, available = build_reaction_prompt(character, state, character.id,
        incoming['attacker_name'], caster_id, 0, SimpleNamespace(attack_roll=incoming['events'][0]),
        combat=combat, session=session)
    if not can_take_reaction(character) or not available or not any(
            option['type'] == 'shield' and option.get('metamagic') == getattr(req, 'metamagic', None)
            for option in available['options']):
        raise HTTPException(409, '当前无法施放护盾术，可放弃本次选择。')


def apply_paid_spell_defense(character, combat, hit, incoming, req, paid):
    from services.combat_reaction_service import apply_paid_shield, apply_absorb_elements_state
    effect = deepcopy(paid['effect'])
    payment = paid['payment']
    if paid['resolved']:
        if req.reaction_type == 'shield':
            apply_paid_shield(character, combat, payment['slot_level'])
            apply_shield_hit(hit, incoming, effect, missile=incoming.get('trigger') == 'magic_missile')
        else:
            effect.update(payment['absorption'], **apply_absorb_elements_state(character,
                payment['absorption']['damage_type'], payment['slot_level'], combat=combat))
    if incoming.get('resolution_stage') == 'before_damage':
        hit['area_damage' if 'area_sequence' in hit else 'single_damage' if 'single_attack' in hit else 'missile_damage' if 'missile_sequence' in hit else 'acid_damage' if 'acid_sequence' in hit else 'ready_damage' if 'ready_damage' in hit else 'ray_damage'].update(resolved=True, incoming=deepcopy(incoming),
            reaction_type=req.reaction_type, reaction_effect=deepcopy(effect))
    return effect


def apply_shield_hit(pending, incoming, effect, *, missile):
    if missile:
        effect.update(spell_blocked=True, blocked_by='shield')
        return
    effect.update(calculate_shield_prevention(incoming))
    effect['hit_blocked'] = bool(effect['blocked_attacks'])
    roll = pending['attack_roll']
    roll['target_ac'] += 0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5
    effect['new_ac'] = roll['target_ac']
    if effect['hit_blocked']:
        pending.update(hit=False, is_crit=False)
        roll.update(hit=False, is_crit=False, forced_crit=None)


def _cancel_spell(combat, caster_id, pending, *, caster=None):
    from services.combat_pending_spell_service import complete_pending_spell
    from services.combat_spell_confirm_service import ConfirmedSpellResult, _build_caster_state
    state = complete_pending_spell(combat, caster_id, is_cantrip=pending['is_cantrip'],
        action_cost=pending.get('action_cost', 'action'))
    from services.combat_spell_hit_absence_service import cancelled_spell_hit_dice
    checkpoint = pending.get('single_damage') or {}
    if not checkpoint.get('rolled'):
        checkpoint = pending.get('ready_damage') or {}
    dice = {**deepcopy(checkpoint.get('dice_detail') or {}),
        **cancelled_spell_hit_dice(pending.get('attack_roll'))}
    slots = dict(caster.spell_slots or {}) if caster else {}
    message = '法术参与者已离场，本次法术不再造成伤害；保留原骰及已付施法资源，不消耗护盾术。'
    return ConfirmedSpellResult(narration=message, mechanical_narration=message,
        wild_magic_narration_append=None, spell_target='', damage=0, heal=0,
        target_id=next(iter(pending.get('target_ids') or []), None), target_new_hp=None, target_state=None, aoe_results=[],
        resurrection_results=[], remaining_slots=slots, dice_detail=dice, turn_state=state,
        is_concentration=False, is_aoe=False, combat_over=False, outcome=None, wild_magic_surge=None,
        wild_magic_check=None, log_dice_result={**dice, 'heal': 0}, cancelled=True,
        caster_state=_build_caster_state(caster, caster_entity_id=caster_id, spell_slots=slots) if caster else None)
