"""Explicit simultaneous Magic Missile darts under the original paid AI/Ready parent."""
from copy import deepcopy

from models import Character
from services.combat_magic_missile_service import missile_target, apply_magic_missile_targets
from services.combat_magic_missile_continuation_service import after_missile_damage
from services.combat_ai_spell_models import AiSpellResolution
from services.enemy_spell_shield_counterspell_service import EFFECTS


def apply_ai_missile_enemy_shield(context, effect):
    """Keep the settled reaction for this cast; the missile phase reads live immunity."""
    context.setdefault(EFFECTS, []).append(deepcopy(effect))


async def resolve_ai_magic_missile(db, *, session, combat, caster, caster_id, actor_name,
                                context, enemies, spell_service_obj):
    spell = context['spell_data']
    ready = context.get('ready_cast')
    cast_state = {'origin': {'source': 'ready_spell' if ready else 'ai_spell',
        **({'ready_action': deepcopy(ready)} if ready else {})}}

    async def stage(*, checkpoint=None, prompt=None, shield=False):
        context['spell_target'] = missile_target(context)
        if ready:
            if prompt or context.get('allow_hit_reactions', True):
                from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, ready_action=ready, spell=spell,
                    spell_name=context['spell_name'], target_id=context['spell_target'],
                    attack_roll=None, context=context, engine='enemy',
                    damage_checkpoint=checkpoint, after_prompt=prompt)
        elif prompt or context.get('allow_hit_reactions', True):
            from services.combat_ai_spell_hit_service import stage_ai_spell_hit
            return await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                caster_name=actor_name, context=context, damage_checkpoint=checkpoint, after_prompt=prompt,
                shield_caster=caster if shield and isinstance(caster, Character) else None, missile_defense=shield)

    async def before_shield(checkpoint):
        effect = await stage(shield=True)
        if effect:
            apply_ai_missile_enemy_shield(context, effect)

    async def before_damage(checkpoint):
        await stage(checkpoint=checkpoint)

    async def stage_prompt(prompt):
        await stage(prompt=prompt)

    async def returns():
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=actor_name, context=context)

    async def after_damage(checkpoint, application):
        context['spell_target'] = missile_target(context)
        await after_missile_damage(db, session=session, combat=combat, caster=caster,
            pending=context, spell=spell, cast_state=cast_state, checkpoint=checkpoint,
            application=application, family='missile_ready_ai' if ready else 'missile_ai',
            stage_hook=stage_prompt, returns_hook=returns)

    async def progress(_pending):
        # Concentration exits/retaliation may replace authoritative enemy objects.
        enemies[:] = (session.game_state or {}).get('enemies', enemies)

    from services.combat_spell_reference_service import saved_spell_name
    runtime_name = saved_spell_name(context, snapshot=spell)
    application = await apply_magic_missile_targets(db, pending=context, cast_state=cast_state, caster=caster,
        before_shield_hook=before_shield, before_damage_hook=before_damage, after_damage_hook=after_damage, persist_progress_hook=progress,
        session=session, combat=combat, session_id=session.id, caster_id=caster_id,
        enemies=enemies, target_ids=context['target_ids'], is_aoe=False, spell_type='damage',
        spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_mod=context['spell_mod'], bonus_healing=False, spell=spell, damage_values=None,
        spell_save_dc=context['spell_save_dc'], is_crit=False, attack_hit=None, attack_roll=None,
        resolved_saves=None,
        resolve_damage=lambda _name, *args: spell_service_obj.resolve_damage(
            runtime_name, *args, character_level=context['character_level']),
        resolve_heal=lambda _name, *args: spell_service_obj.resolve_heal(runtime_name, *args))
    rows = deepcopy(application.aoe_results)
    first = rows[0]
    dice = application.dice_detail
    if context.get(EFFECTS):
        dice = {**dice, 'enemy_shields': deepcopy(context[EFFECTS])}
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=first['target_id'], spell_data=spell, is_cantrip=False,
        damage=application.result_damage, damage_type='force', dice_detail=dice,
        target_results=rows, target_state=first, target_new_hp=first['new_hp'], target_name=first['target_name'],
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{application.dice_detail['mechanical_summary']}")
