"""Pause a paid AI spell at its original hit, then resume in one transaction."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_magic_missile_service import (
    is_magic_missile, magic_missile_trigger, shield_blocks_magic_missile,
)
from services.combat_reaction_command_service import require_reaction_trigger
from services.combat_spell_roll_service import spell_attack_is_ranged
from services.combat_turn_state_service import get_turn_state, save_turn_state


class AiSpellHitPending(Exception):
    def __init__(self, prompt, context):
        self.prompt, self.context = prompt, context
        super().__init__('Waiting for Shield against an AI spell')


async def stage_ai_spell_hit(db, *, session, combat, caster_id, caster_name, context, damage_checkpoint=None,
        after_prompt=None, shield_caster=None, missile_defense=False):
    spell, roll = context['spell_data'], context.get('attack_roll')
    missile = is_magic_missile(context['spell_name'], spell)
    acid_damage = bool(context.get('acid_sequence') and (damage_checkpoint is not None or after_prompt))
    area_damage = bool(context.get('area_sequence') and (damage_checkpoint is not None or after_prompt))
    save_damage = bool((context.get('blight_target_facts') or context.get('toll_target_facts'))
        and (damage_checkpoint is not None or after_prompt))
    if not combat or spell.get('aoe') and not area_damage or (not area_damage and not acid_damage and not save_damage and not missile and not (roll or {}).get('hit')):
        return
    target = await db.get(Character, context['spell_target'])
    if target is None and damage_checkpoint is not None and not after_prompt:
        from services.ai_spell_enemy_shield_service import stage_ai_enemy_absorb

        caster = shield_caster if isinstance(shield_caster, Character) else await db.get(Character, caster_id)
        return await stage_ai_enemy_absorb(db, session=session, combat=combat, caster=caster,
            target_id=context['spell_target'], context=context, checkpoint=damage_checkpoint)
    if target is None and isinstance(shield_caster, Character) and damage_checkpoint is None and not after_prompt:
        from services.combat_ai_ray_service import ai_ray_shield_index
        from services.combat_magic_missile_service import missile_shield_offered
        from services.combat_slow_spell_delay_service import spell_engine_handles_enemy_defense
        target_id = context['spell_target']
        ray_index = ai_ray_shield_index(context, target_id)
        family = None
        if ray_index is not None:
            family = 'ray'
        elif missile_defense and missile and missile_shield_offered(context, target_id):
            family = 'missile'
        elif (spell.get('name_en') in {'Fire Bolt', 'Ray of Frost', 'Chromatic Orb',
                'Chill Touch', 'Ray of Sickness', 'Shocking Grasp'}
                and (context.get('single_attack') or {}).get('target_id') == target_id
                and not context.get('single_damage') and not context.get('ready_cast')):
            family = 'single'
        if family and spell_engine_handles_enemy_defense(session, combat, shield_caster):
            from services.ai_spell_enemy_shield_service import stage_ai_enemy_shield
            return await stage_ai_enemy_shield(db, session=session, combat=combat, caster=shield_caster,
                target_id=target_id, context=context, spell_family=family, ray_index=ray_index)
    if (not target or str(target.session_id) != str(session.id)
            or not after_prompt and shield_blocks_magic_missile(context['spell_name'], spell, target)):
        return
    if damage_checkpoint is not None:
        from services.combat_spell_damage_choice_service import damage_trigger
        incoming = damage_trigger(target, caster_id=caster_id, caster_name=caster_name,
            attack_roll=roll, spell=spell, checkpoint=damage_checkpoint,
            spell_name=context['spell_name'], sequence=context.get('ray_sequence'))
    elif missile:
        incoming = magic_missile_trigger(SimpleNamespace(id=caster_id, name=caster_name), target,
            spell_name=context['spell_name'])
    elif not acid_damage and not area_damage and not save_damage:
        incoming = capture_incoming_hit(target, attacker_id=caster_id, attacker_name=caster_name,
            attack_roll=roll, damage=0, damage_type=None, is_ranged=spell_attack_is_ranged(spell))
    else:
        incoming = {}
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


async def resolve_ai_spell_hit(db, *, session, combat, character, req, user_id, paid_defense=None):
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
    if paid_defense is None and not absent and req.reaction_type in {'shield', 'absorb_elements'}:
        if damage_choice:
            from services.combat_spell_damage_choice_service import validate_spell_damage_reaction
            validate_spell_damage_reaction(character=character, combat=combat, state=ts, incoming=incoming, req=req,
                session=session)
        else:
            from services.combat_spell_hit_reaction_service import validate_shield_choice
            validate_shield_choice(character, combat, ts, incoming, caster_id, req, session=session)
        from contextlib import nullcontext
        from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY, commit_revisioned
        from services.spell_defense_counterspell_service import stage_parent
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            response, event = await stage_parent(db, session, combat, character, req, incoming, parent_context={
                'parent_kind': 'ai', 'parent_id': caster_id, 'parent_name': current.get('name', ''),
                'parent_pending': saved})
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        from api.combat.ai_turn import _broadcast_ai_turn_result
        await _broadcast_ai_turn_result(session, combat, db, event, user_id)
        return response
    effect = absent or {'hit_blocked': False}
    if absent and incoming.get('trigger') == 'magic_missile' and hit.get('missile_sequence'):
        effect = {**(paid_defense or {}).get('effect', {}), **effect, 'cancelled_action': 'magic_missile'}
    if paid_defense and not absent:
        from services.combat_spell_hit_reaction_service import apply_paid_spell_defense
        effect = apply_paid_spell_defense(character, combat, hit, incoming, req, paid_defense)
    elif damage_choice and not absent:
        from services.combat_spell_damage_choice_service import choose_spell_damage_reaction
        effect = choose_spell_damage_reaction(character=character, combat=combat, state=ts,
            incoming=incoming, req=req, session=session, checkpoint=hit['area_damage' if hit.get('area_sequence') else 'single_damage' if hit.get('single_attack') else 'missile_damage' if hit.get('missile_sequence') else 'acid_damage' if hit.get('acid_sequence') else 'ray_damage'])
    ts.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, ts)
    saved['hit_reaction'] = {'reactor_name': character.name, 'reaction_type': req.reaction_type,
        'reaction_effect': deepcopy(effect)}
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    return await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
        req=req, saved=saved, caster_id=caster_id, user_id=user_id, effect=effect,
        return_result=paid_defense is not None)
