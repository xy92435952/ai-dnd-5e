"""One rolled spell hit retains its damage across a defensive reaction."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException


def reaction_label(kind):
    return {'shield': '施放护盾术', 'absorb_elements': '施放吸收元素', 'parry': '使用招架',
        'indomitable': '使用不屈重掷专注豁免',
        'hellish_rebuke': '施放地狱斥责',
        'uncanny_dodge': '使用灵巧闪避', 'cutting_words_damage': '使用切割之语降低伤害',
        'decline': '放弃本次防御反应'}.get(kind, '完成防御反应')


def damage_trigger(target, *, caster_id, caster_name, attack_roll, spell, checkpoint, spell_name, sequence):
    from services.combat_incoming_attack_service import capture_incoming_hit
    from services.combat_spell_roll_service import spell_attack_is_ranged
    from services.combat_spell_damage_type_service import resolve_spell_damage_type
    incoming = capture_incoming_hit(target, attacker_id=caster_id, attacker_name=caster_name,
        attack_roll=attack_roll or {'hit': True}, damage=checkpoint['save_damage']['damage'],
        damage_type=resolve_spell_damage_type(spell.get('name'), spell),
        is_ranged=spell_attack_is_ranged(spell), damage_components=checkpoint['components'])
    incoming.update(hit_confirmed=True,
        damage_rolled=(checkpoint.get('dice_detail') or {}).get('damage_roll_available', True),
        damage_source='spell', spell_name=spell_name,
        is_attack=bool(attack_roll))
    if checkpoint.get('area_shared_cutting_words_complete'):
        incoming['area_shared_cutting_words_complete'] = True
    if 'raw_damage_effective' in checkpoint:
        incoming['damage_roll_before'] = checkpoint['raw_damage_effective']
    if sequence:
        incoming['ray_progress'] = {'current': sequence['index'] + 1, 'total': len(sequence['targets'])}
    return incoming


def validate_spell_damage_reaction(*, character, combat, state, incoming, req, session=None):
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_reaction_prompt_service import build_reaction_prompt
    if incoming.get('area_shared_cutting_words_complete') and req.reaction_type == 'cutting_words_damage':
        raise HTTPException(409, '本次区域伤害的共享切割之语窗口已结束。')
    _, _, prompt = build_reaction_prompt(character, state, character.id,
        incoming['attacker_name'], incoming['attacker_id'], incoming['incoming_damage'],
        SimpleNamespace(attack_roll=incoming['events'][0]), combat=combat, session=session)
    if req.reaction_type not in {'decline', 'absorb_elements', 'uncanny_dodge', 'cutting_words_damage', 'parry'}:
        raise HTTPException(409, '本次法术已确认命中，请选择伤害减免或放弃。')
    if req.reaction_type != 'decline' and (not can_take_reaction(character) or not prompt or
            not any(option['type'] == req.reaction_type and option.get('metamagic') == getattr(req, 'metamagic', None)
                for option in prompt['options'])):
        raise HTTPException(409, '当前无法使用所选伤害减免，可放弃本次选择。')


def choose_spell_damage_reaction(*, character, combat, state, incoming, req, checkpoint, session=None):
    from services.combat_reaction_service import (apply_absorb_elements_state,
        choose_absorb_elements_slot, calculate_absorb_elements_prevention,
        calculate_uncanny_dodge_prevention, spend_cutting_words_resource,
        calculate_cutting_words_damage_prevention)
    from services.combat_reaction_spell_timing_service import record_reaction_spell
    validate_spell_damage_reaction(character=character, combat=combat, state=state, incoming=incoming, req=req,
        session=session)
    effect = {'hit_blocked': False}
    if req.reaction_type == 'absorb_elements':
        from services.metamagic_service import tune_spell
        from services.combat_reaction_component_service import spend_absorb_elements_slot
        choice = choose_absorb_elements_slot(character.spell_slots, slot_level=req.spell_slot_level)
        if choice is None:
            raise HTTPException(409, '所选吸收元素法术位已不可用。')
        tune_spell(character, {})
        slot, level = choice
        absorbed = calculate_absorb_elements_prevention(incoming, character)
        effect.update(spend_absorb_elements_slot(character, slot, getattr(req, 'metamagic', None)))
        effect.update(absorbed, **apply_absorb_elements_state(character, absorbed['damage_type'], level,
            combat=combat), slot_used=slot)
        record_reaction_spell(combat, character.id, state)
    elif req.reaction_type == 'uncanny_dodge':
        effect.update(damage_halved=True, **calculate_uncanny_dodge_prevention(incoming))
    elif req.reaction_type == 'cutting_words_damage':
        words = spend_cutting_words_resource(character, cutting_words_roll=None)
        effect.update(cutting_words=words,
            **calculate_cutting_words_damage_prevention(incoming, cutting_words_roll=words['roll']))
        if (checkpoint.get('save_result') or checkpoint.get('shared_damage_roll')) and checkpoint.get('raw_components'):
            from services.combat_spell_damage_component_service import group_spell_damage_components, apply_save_to_damage_components
            raw = group_spell_damage_components(checkpoint['raw_components'])
            roll_before = checkpoint.get('raw_damage_effective', checkpoint['raw_damage'])
            # Shared-roll checkpoints already include previous Bards' greatest roll.
            # Keep the new paid roll, but apply only its additional effective reduction.
            prior_reduction = checkpoint['raw_damage'] - roll_before
            additional_reduction = max(0, words['roll'] - prior_reduction)
            remaining = additional_reduction
            for component in raw:
                reduction = min(component['damage'], remaining)
                component['damage'] -= reduction
                remaining -= reduction
            reduced = apply_save_to_damage_components(raw, save_result=checkpoint['save_result'],
                save_ability=checkpoint['save_ability'], half_on_save=checkpoint['half_on_save'], target=character)
            checkpoint['reduced_components'] = reduced
            before = sum(item['damage'] for item in checkpoint['components'])
            after = sum(item['damage'] for item in reduced)
            effect.update(original_damage=before, reduced_damage=after, damage_prevented=before-after,
                damage_roll_before=roll_before, damage_roll_after=max(0, roll_before-additional_reduction))
    elif req.reaction_type == 'parry':
        from services.combat_parry_service import resolve_parry
        effect.update(resolve_parry(character, incoming))
    if req.reaction_type != 'decline':
        state['reaction_used'] = True
    # Store the choice, not HP: the caller applies this same hit exactly once.
    checkpoint.update(resolved=True, incoming=deepcopy(incoming),
        reaction_type=req.reaction_type, reaction_effect=deepcopy(effect))
    return effect


def resolve_selected_spell_damage(target, checkpoint):
    from services.combat_resistance_service import resolve_incoming_damage_details, resolve_typed_damage_resistance, group_damage_components
    if checkpoint['reaction_type'] == 'cutting_words_damage' and 'reduced_components' in checkpoint:
        result = resolve_typed_damage_resistance(target, checkpoint['reduced_components'])
        original = group_damage_components(checkpoint['components'])
        for item in result['components']:
            item['damage_before_reaction'] = original.get(item['damage_type'], 0)
            item['reaction_reduction'] = item['damage_before_reaction'] - item['damage_before_resistance']
        return result
    return resolve_incoming_damage_details(target, checkpoint['incoming'],
        damage_prevented=checkpoint['reaction_effect'].get('damage_prevented', 0),
        reaction_type=checkpoint['reaction_type'])
