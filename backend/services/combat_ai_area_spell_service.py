"""Complete area targets under the original paid AI/Ready parent."""
from copy import deepcopy

from services.combat_area_spell_service import area_target, apply_area_targets, after_area_damage, area_damage_checkpoint_matches
from services.combat_area_cast_service import is_supported_area_spell, resolve_area_damage
from services.combat_ai_spell_models import AiSpellResolution
from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS


def ai_area_damage_checkpoint(context, checkpoint, target_id):
    spell = context.get('spell_data') or {}
    saves = context.get('resolved_saves')
    targets = context.get('target_ids')
    return (context.get('area_spell_policy') == 1 and is_supported_area_spell(spell)
        and context.get('spell_target') == target_id and not context.get('attack_roll')
        and isinstance(saves, dict) and isinstance(targets, list) and set(saves) == set(targets)
        and area_damage_checkpoint_matches(context, checkpoint, target_id, save_ability=spell['save'], saves=saves))


async def resolve_ai_area_spell(db, *, session, combat, caster, caster_id, actor_name,
                                context, enemies, spell_service_obj):
    spell = context['spell_data']
    ready = context.get('ready_cast')
    cast_state = {'origin': {'source': 'ready_spell' if ready else 'ai_spell',
        **({'ready_action': deepcopy(ready)} if ready else {})}}

    async def stage(*, checkpoint=None, prompt=None):
        context['spell_target'] = (prompt['reactor_character_id'] if (prompt or {}).get('trigger') == 'area_shared_damage'
            else area_target(context))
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
            await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                caster_name=actor_name, context=context, damage_checkpoint=checkpoint, after_prompt=prompt)

    async def before_damage(checkpoint):
        await stage(checkpoint=checkpoint)

    async def stage_prompt(prompt):
        await stage(prompt=prompt)

    async def shared_damage():
        from services.combat_area_cutting_words_service import advance_area_shared_damage
        prompt = await advance_area_shared_damage(db, session=session, combat=combat, caster=caster,
            pending=context, cast_state=cast_state, family='area_ready_ai' if ready else 'area_ai')
        if prompt:
            await stage_prompt(prompt)

    async def returns():
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=actor_name, context=context)

    async def after_damage(checkpoint, application):
        context['spell_target'] = area_target(context)
        await after_area_damage(db, session=session, combat=combat, caster=caster,
            pending=context, spell=spell, cast_state=cast_state, checkpoint=checkpoint,
            application=application, family='area_ready_ai' if ready else 'area_ai',
            stage_hook=stage_prompt, returns_hook=returns)

    async def progress(_pending):
        # Concentration exits/retaliation may replace authoritative enemy objects.
        enemies[:] = (session.game_state or {}).get('enemies', enemies)

    application = await apply_area_targets(db, pending=context, cast_state=cast_state, caster=caster,
        before_damage_hook=before_damage, after_damage_hook=after_damage, persist_progress_hook=progress,
        shared_damage_hook=shared_damage, family='area_ready_ai' if ready else 'area_ai',
        session=session, combat=combat, session_id=session.id, caster_id=caster_id,
        enemies=enemies, target_ids=context['target_ids'], is_aoe=False, spell_type='damage',
        spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_mod=context['spell_mod'], bonus_healing=False, spell=spell, damage_values=None,
        spell_save_dc=context['spell_save_dc'], is_crit=False, attack_hit=None, attack_roll=None,
        resolved_saves=context['resolved_saves'],
        resolve_damage=lambda *_: resolve_area_damage(context['area_cast_snapshot']), resolve_heal=None)
    rows = deepcopy(application.aoe_results)
    first = rows[0] if rows else {}
    if effects := context.get(ABSORB_EFFECTS):
        application.dice_detail['enemy_absorptions'] = deepcopy(effects)
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=first.get('target_id'), spell_data=spell, is_cantrip=False,
        area_spell_complete=True,
        damage=application.result_damage, damage_type=spell.get('damage_type'), dice_detail=application.dice_detail,
        target_results=rows, aoe_results=rows, target_state=first or None, target_new_hp=first.get('new_hp'), target_name=first.get('target_name'),
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{application.dice_detail['mechanical_summary']}")
