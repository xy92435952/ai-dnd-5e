"""Build final spell logs and public result once, for confirmation and saved choices."""
from uuid import uuid4

from models import GameLog
from services.concentration_identity_service import public_class_resources
from schemas.ws_events import CombatUpdate


def build_waiting_spell_response(*, session, combat, caster, pending, prompt):
    from services.combat_turn_state_service import get_turn_state
    from services.combat_move_continuation_service import public_move_state
    from services.combat_area_spell_continuation_service import area_ready_shield_binder
    caster_id, reactor_id = str(caster.id), str(prompt['reactor_character_id'])
    actor_state = {'entity_id': caster_id, 'target_id': caster_id, 'target_name': caster.name,
        'class_resources': public_class_resources(caster), 'spell_slots': dict(caster.spell_slots or {}),
        'concentration': caster.concentration}
    defense = bool(pending.get('pending_defense'))
    concentrating = bool(pending.get('pending_concentration'))
    area_push = bool(prompt.get('area_push_pending'))
    ready_shield = area_push and bool(area_ready_shield_binder(prompt))
    enemy_push_defense = area_push and bool(prompt.get('enemy_hazard_absorb_counterspell')
        or prompt.get('area_push_feather_fall_counterspell'))
    ready_ray_choice = area_push and prompt.get('trigger') == 'ray_target_choice'
    if area_push:
        defense = prompt.get('trigger') == 'incoming_attack' and prompt.get('resolution_stage') == 'before_damage'
        concentrating = bool((prompt.get('continuation') or {}).get('hazard_concentration')
            or prompt.get('_area_push_fall_concentration'))
    decision = ('使用伤害减免' if prompt.get('resolution_stage') == 'before_damage' else '施放护盾术') if defense and not concentrating else '使用不屈'
    if pending.get('pending_after_damage'):
        decision = '完成伤后反应与豁免'
    if (prompt.get('continuation') or {}).get('kind') == 'spell_save':
        decision = '完成法术豁免选择'
    if prompt.get('trigger') == 'ray_target_choice':
        decision = '选择下一束目标或停止剩余射线'
    from services.counterspell_cutting_words_service import CHECK_CHOICES, CUTTING_WORDS_CHECK
    counter_check = prompt.get('trigger') in CHECK_CHOICES
    if counter_check:
        decision = ('对反制检定使用切割之语' if prompt['trigger'] == CUTTING_WORDS_CHECK
            else '对反制检定使用诗人激励')
    elif prompt.get('trigger') == 'spell_cast':
        decision = '施放反制法术'
    if prompt.get('trigger') == 'area_shared_damage':
        decision = '使用切割之语降低共享伤害骰'
    if prompt.get('trigger') == 'temporary_hp_choice':
        decision = '保留原临时生命或接受新生命池'
    if area_push:
        from services.combat_hazard_control_save_service import is_hazard_control_prompt
        decision = ('完成受伤豁免' if is_hazard_control_prompt(prompt)
            else '完成专注豁免' if concentrating else '完成受击防御选择' if defense
            else '完成环境豁免' if prompt.get('trigger') == 'failed_saving_throw'
            else '完成推离途中的反应选择')
        if prompt.get('trigger') == 'fall_damage':
            decision = '施放羽落术'
    if ready_shield or enemy_push_defense:
        decision = '施放反制法术'
    elif ready_ray_choice:
        decision = '选择下一束目标或停止剩余射线'
    from services.combat_disguise_service import public_disguise_concentration, subtle_disguise_ready_visibility
    parent = pending.get('wild_magic_parent') or {}
    hold = ((parent.get('pending') or pending).get('wild_magic_ready_parent') or {}).get('ready') or {}
    if subtle_disguise_ready_visibility(hold, caster_id):
        actor_state['concentration'] = public_disguise_concentration(actor_state['concentration'])
    narration = f'{caster.name}施放{pending["spell_name"]}，等待{prompt["reactor_name"]}决定是否{decision}。'
    sequence = pending.get('ray_sequence')
    target_results = []
    if pending.get('area_sequence'):
        from services.combat_area_spell_service import area_results
        target_results = area_results(pending)
    elif pending.get('acid_sequence'):
        from services.combat_acid_splash_service import acid_results
        target_results = acid_results(pending)
    elif pending.get('missile_sequence'):
        from services.combat_magic_missile_service import missile_results
        target_results = missile_results(pending)
    if sequence:
        from services.combat_ray_spell_service import has_paid_ray_defense, ray_target_results
        from services.combat_ray_concentration_service import visible_ray_results
        narration = f"第{sequence['index'] + 1}/{len(sequence['targets'])}束射线：" + narration
        target_results = ray_target_results(visible_ray_results(sequence, pending.get('ray_damage'), pending.get('attack_roll')))
    from copy import deepcopy
    single_application = (pending.get('single_damage') or {}).get('application') or {}
    single_target = deepcopy(single_application.get('target_state'))
    shield_fields = {'pending_movement': True, 'pending_save': True, 'pending_defense': True,
        'pending_damage': False, 'pending_counterspell': True} if ready_shield else {}
    response = {'combat_id': str(combat.id), 'combat_revision': int(session.combat_revision or 0) + 1,
        'action': 'reaction_prompt', 'pending_save': not area_push or prompt.get('trigger') == 'failed_saving_throw'
            or bool(pending.get('pending_after_damage')), 'narration': narration,
        **({'pending_movement': True} if area_push else {}),
        **({'pending_defense': True} if defense else {}),
        **({'pending_damage': True} if prompt.get('area_push_fall') and prompt.get('trigger') == 'fall_damage' else {}),
        'pending_concentration': concentrating,
        'pending_after_damage': bool(pending.get('pending_after_damage')),
        'pending_spell_id': pending['pending_spell_id'], 'target_id': reactor_id,
        'target_name': prompt['reactor_name'], 'player_can_react': caster_id == reactor_id,
        **({'target_results': target_results} if pending.get('area_sequence') or pending.get('acid_sequence') or pending.get('missile_sequence') else {}),
        'reaction_prompt': prompt if caster_id == reactor_id else None,
        'actor_state': actor_state, 'caster_state': actor_state,
        **({'target_results': target_results, 'ray_progress': {'current': sequence['index'] + 1,
            'total': len(sequence['targets'])}} if sequence else {}),
        **({'target_state': single_target, 'target_new_hp': single_target.get('new_hp'),
            'damage': single_target.get('damage', 0), 'dice_detail': deepcopy(single_application.get('dice_detail') or {})} if single_target else {}),
        'remaining_slots': dict(caster.spell_slots or {}), 'class_resources': public_class_resources(caster),
        'turn_state': public_move_state(get_turn_state(combat, caster_id))}
    event = CombatUpdate(actor_id=caster_id, actor_name=caster.name, narration=narration,
        action='reaction_prompt', target_id=reactor_id, target_name=prompt['reactor_name'],
        actor_state=actor_state, caster_state=actor_state, player_can_react=True, reaction_prompt=prompt,
        target_results=target_results, target_state=single_target,
        target_new_hp=(single_target or {}).get('new_hp'), damage=(single_target or {}).get('damage', 0),
        **shield_fields)
    if enemy_push_defense:
        fields = {'pending_movement': True, 'pending_counterspell': True,
            'pending_defense': True, 'pending_damage': True}
        response.update(**fields, reaction_prompt=prompt)
        event = event.model_copy(update=fields)
    elif ready_shield:
        response.update(**shield_fields, reaction_prompt=prompt)
    elif ready_ray_choice:
        # The ready caster can differ from the Thunderwave caster. Keep the
        # live prompt for the viewer-specific replay projection.
        response['reaction_prompt'] = prompt
    enemy_defense = pending.get('pending_enemy_spell_shield') or pending.get('pending_enemy_spell_absorb')
    if counter_check or enemy_defense:
        # The receipt owns the complete prompt. The public projector admits its
        # current reaction owner, even when the spell caster is someone else.
        response.update(pending_counterspell=True, reaction_prompt=prompt)
        event.pending_counterspell = True
    ray_origin = (pending.get('ray_cast_state') or {}).get('origin') or {}
    if sequence and (enemy_defense
            or ray_origin.get('source') == 'spell_confirm' and has_paid_ray_defense(pending)):
        # Preserve the live successor for the viewer-specific HTTP/WS projector.
        response['reaction_prompt'] = prompt
        event.pending_counterspell = bool(response.get('pending_counterspell'))
        event.pending_defense = bool(response.get('pending_defense'))
        event.pending_save = bool(response.get('pending_save'))
        event.pending_concentration = concentrating
        event.pending_after_damage = bool(response.get('pending_after_damage'))
    if pending.get('area_sequence'):
        from services.combat_area_spell_service import public_area_objects
        objects = public_area_objects(pending)
        damage = sum(row.get('damage', 0) for row in [*target_results, *objects])
        dice = {**deepcopy(pending['area_sequence']['shared_damage']['dice']),
            **({'sound_effect': deepcopy(pending['area_sequence']['sound_effect'])} if pending['area_sequence'].get('sound_effect') else {}),
            'target_results': target_results, 'object_results': objects}
        response.update(damage=damage, object_results=objects, dice_detail=dice)
        event.damage = damage
        event.dice_result = {'type': 'spell', 'dice': dice, 'damage': damage}
        if ready_shield or enemy_push_defense:
            response['dice_result'] = deepcopy(event.dice_result)
    from services.combat_wild_magic_ready_service import ai_ready_wild_turn
    wild_origin = ((pending.get('wild_magic_parent') or {}).get('cast_state') or {}).get('origin')
    if ai_ready_wild_turn(wild_origin):
        # The transport projects this live prompt for its authorized reactor.
        response['reaction_prompt'] = prompt
    return response, event


def build_confirmed_spell_response(db, *, session, combat, caster, confirmed, narration_override=None,
        private_log_user_id=None):
    narration = narration_override or confirmed.narration
    for effect in (confirmed.log_dice_result or {}).get('enemy_absorptions') or []:
        spell = f"{effect['reactor_name']}施放{effect['spell_slot_level']}环吸收元素"
        if effect.get('counterspelled'):
            narration += f' {spell}，但被反制。'
        elif effect.get('cancelled'):
            narration += f' {spell}，原结算已取消。'
        else:
            narration += f" {spell}，本次伤害由{effect['original_damage']}降为{effect['reduced_damage']}点。"
    response_narration = narration
    if confirmed.wild_magic_narration_append:
        response_narration += f"\n\n{confirmed.wild_magic_narration_append}"

    spell_log = GameLog(
        id=str(uuid4()),
        session_id=session.id,
        role="player" if caster.is_player else f"companion_{caster.name}",
        content=narration,
        log_type="combat",
        dice_result=confirmed.log_dice_result,
        visibility={'visible_to_user_ids': [private_log_user_id]} if private_log_user_id else None,
    )
    db.add(spell_log)
    for cl in confirmed.concentration_logs:
        db.add(cl)
    for wild_magic_log in confirmed.wild_magic_logs:
        db.add(wild_magic_log)

    response_dice_result = dict(confirmed.log_dice_result or {})
    response_dice_result.setdefault("total", confirmed.damage or confirmed.heal or 0)

    response_payload = {
        "log_id": spell_log.id,
        "log_role": spell_log.role,
        **({'cancelled': True} if confirmed.cancelled else {}),
        "combat_id": str(combat.id),
        "combat_revision": int(session.combat_revision or 0) + 1,
        "narration": response_narration,
        "damage": confirmed.damage,
        "heal": confirmed.heal,
        "target_id": confirmed.target_id,
        "target_new_hp": confirmed.target_new_hp,
        "target_state": confirmed.target_state,
        "target_results": confirmed.target_results,
        "actor_state": confirmed.caster_state,
        "caster_state": confirmed.caster_state,
        "class_resources": (
            confirmed.caster_state.get("class_resources")
            if isinstance(confirmed.caster_state, dict)
            else None
        ),
        "spell_resource": confirmed.spell_resource,
        "aoe_results": confirmed.aoe_results,
        "resurrection_results": confirmed.resurrection_results,
        "concentration_effect_updates": confirmed.concentration_effect_updates,
        "remaining_slots": confirmed.remaining_slots,
        "dice_detail": confirmed.dice_detail,
        "dice_result": response_dice_result,
        "log_dice_result": response_dice_result,
        "turn_state": confirmed.turn_state,
        "is_concentration": confirmed.is_concentration,
        "is_aoe": confirmed.is_aoe,
        "concentration_check": confirmed.concentration_check,
        "concentration_checks": confirmed.concentration_checks,
        "combat_over": confirmed.combat_over,
        "outcome": confirmed.outcome,
        "wild_magic_surge": confirmed.wild_magic_surge,
        "wild_magic_check": confirmed.wild_magic_check,
    }

    event = CombatUpdate(
        log_id=spell_log.id,
        log_role=spell_log.role,
        actor_id=str(caster.id),
        actor_name=caster.name,
        narration=response_narration,
        action="spell",
        target_id=confirmed.target_id,
        target_new_hp=confirmed.target_new_hp,
        target_state=confirmed.target_state,
        target_results=confirmed.target_results,
        actor_state=confirmed.caster_state,
        caster_state=confirmed.caster_state,
        concentration_effect_updates=confirmed.concentration_effect_updates,
        resurrection_results=confirmed.resurrection_results,
        damage=confirmed.damage,
        heal=confirmed.heal,
        dice_result=response_dice_result,
        spell_result=response_dice_result,
        aoe_results=confirmed.aoe_results,
        remaining_slots=confirmed.remaining_slots,
        spell_resource=confirmed.spell_resource,
        concentration_check=confirmed.concentration_check,
        concentration_checks=confirmed.concentration_checks,
        wild_magic_surge=confirmed.wild_magic_surge,
        wild_magic_check=confirmed.wild_magic_check,
        combat_over=confirmed.combat_over,
        outcome=confirmed.outcome,
    )
    if confirmed.dice_detail.get('enemy_shields'):
        response_payload['reaction_effect'] = confirmed.dice_detail['enemy_shields'][-1]
        event.reaction_effect = response_payload['reaction_effect']
    if 'object_results' in (confirmed.dice_detail or {}):
        from copy import deepcopy
        response_payload['object_results'] = deepcopy(confirmed.dice_detail['object_results'])
    if getattr(confirmed, 'ready_declaration_state', None):
        response_payload.update(confirmed.ready_declaration_state)
        event = event.model_copy(update=confirmed.ready_declaration_state)
    if private_log_user_id:
        event = CombatUpdate(combat_over=confirmed.combat_over, outcome=confirmed.outcome,
            wild_magic_surge=confirmed.wild_magic_surge, wild_magic_check=confirmed.wild_magic_check,
            concentration_effect_updates=confirmed.concentration_effect_updates)
    return response_payload, event
