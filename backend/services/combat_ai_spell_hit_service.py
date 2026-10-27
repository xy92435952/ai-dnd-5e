"""Pause a paid AI spell at its original hit, then resume in one transaction."""
from copy import deepcopy
from types import SimpleNamespace

from services.combat_reaction_spell_timing_service import record_reaction_spell
from fastapi import HTTPException

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_magic_missile_service import (
    is_magic_missile, magic_missile_trigger, shield_blocks_magic_missile,
)
from services.combat_reaction_command_service import require_reaction_trigger
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_reaction_service import apply_shield_spell, calculate_shield_prevention
from services.combat_spell_roll_service import spell_attack_is_ranged
from services.combat_turn_state_service import get_turn_state, save_turn_state


class AiSpellHitPending(Exception):
    def __init__(self, prompt, context):
        self.prompt, self.context = prompt, context
        super().__init__('Waiting for Shield against an AI spell')


async def stage_ai_spell_hit(db, *, session, combat, caster_id, caster_name, context, damage_checkpoint=None, after_prompt=None):
    spell, roll = context['spell_data'], context['attack_roll']
    missile = is_magic_missile(context['spell_name'], spell)
    if not combat or spell.get('aoe') or (not missile and not (roll or {}).get('hit')):
        return
    target = await db.get(Character, context['spell_target'])
    if (not target or str(target.session_id) != str(session.id)
            or shield_blocks_magic_missile(context['spell_name'], spell, target)):
        return
    if damage_checkpoint is not None:
        from services.combat_spell_damage_choice_service import damage_trigger
        incoming = damage_trigger(target, caster_id=caster_id, caster_name=caster_name,
            attack_roll=roll, spell=spell, checkpoint=damage_checkpoint,
            spell_name=context['spell_name'], sequence=context.get('ray_sequence'))
    elif missile:
        incoming = magic_missile_trigger(SimpleNamespace(id=caster_id, name=caster_name), target,
            spell_name=context['spell_name'])
    else:
        incoming = capture_incoming_hit(target, attacker_id=caster_id, attacker_name=caster_name,
            attack_roll=roll, damage=0, damage_type=None, is_ranged=spell_attack_is_ranged(spell))
    incoming.update(resolution_stage='before_damage' if damage_checkpoint is not None else 'before_hit_confirmation',
        ai_spell_hit_owner_id=caster_id)
    seq = context.get('ray_sequence')
    if seq:
        incoming['ray_progress'] = {'current': seq['index'] + 1, 'total': len(seq['targets'])}
    prompt = after_prompt or await offer_incoming_reaction(db, session, combat, target, incoming)
    if prompt:
        saved = {**deepcopy(context), 'combat_id': str(combat.id), 'reactor_id': str(target.id),
            'pending_reaction_id': prompt['pending_reaction_id']}
        raise AiSpellHitPending({**prompt, 'reactor_name': prompt.get('reactor_name') or target.name}, saved)


async def resolve_ai_spell_hit(db, *, session, combat, character, req, user_id):
    ts = get_turn_state(combat, character.id)
    incoming, _ = require_reaction_trigger(combat, character.id, req, ts)
    caster_id = incoming.get('ai_spell_hit_owner_id')
    saved = deepcopy(get_turn_state(combat, caster_id).get('ai_spell_continuation') or {})
    hit = saved.get('hit_resolution') or {}
    current = combat.turn_order[combat.current_turn_index]
    if (not saved or saved.get('turn_token') != turn_token(combat)
            or str(current.get('character_id')) != caster_id or req.pending_spell_id
            or hit.get('combat_id') != str(combat.id) or hit.get('reactor_id') != str(character.id)
            or hit.get('spell_target') != str(character.id)
            or hit.get('pending_reaction_id') != req.pending_reaction_id):
        raise HTTPException(409, 'AI法术的护盾选择已经改变，请刷新。')
    damage_choice = incoming.get('resolution_stage') == 'before_damage'
    if not damage_choice and req.reaction_type not in {'shield', 'decline'}:
        raise HTTPException(409, '请先完成本次法术的护盾术选择。')
    from services.combat_spell_hit_absence_service import cancelled_saved_spell_defense
    absent = await cancelled_saved_spell_defense(db, session, combat, character, incoming, req)
    effect = absent or {'hit_blocked': False}
    if damage_choice and not absent:
        from services.combat_spell_damage_choice_service import choose_spell_damage_reaction
        effect = choose_spell_damage_reaction(character=character, combat=combat, state=ts,
            incoming=incoming, req=req, checkpoint=hit['ray_damage'])
    elif req.reaction_type == 'shield' and not absent:
        from services.combat_action_rules_service import can_take_reaction
        from services.metamagic_service import tune_spell
        _, _, prompt = build_reaction_prompt(character, ts, character.id,
            incoming['attacker_name'], caster_id, 0, SimpleNamespace(attack_roll=incoming['events'][0]), combat=combat)
        if not can_take_reaction(character) or not prompt or not any(
                option['type'] == 'shield' for option in prompt['options']):
            raise HTTPException(409, '当前无法施放护盾术，可放弃本次选择。')
        tune_spell(character, {})
        shield_slot = apply_shield_spell(character, combat, slot_level=req.spell_slot_level)
        record_reaction_spell(combat, character.id, ts)
        if incoming.get('trigger') == 'magic_missile':
            effect.update(spell_blocked=True, blocked_by='shield', **shield_slot)
        else:
            effect.update(calculate_shield_prevention(incoming), **shield_slot)
            effect['hit_blocked'] = bool(effect['blocked_attacks'])
            roll = hit['attack_roll']
            roll['target_ac'] += 0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5
            effect['new_ac'] = roll['target_ac']
            if effect['hit_blocked']:
                roll.update(hit=False, is_crit=False, forced_crit=None)
    ts.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, ts)
    saved['hit_reaction'] = {'reactor_name': character.name, 'reaction_type': req.reaction_type,
        'reaction_effect': deepcopy(effect)}
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    return await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
        req=req, saved=saved, caster_id=caster_id, user_id=user_id, effect=effect)
