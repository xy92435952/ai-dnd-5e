"""Explicit Acid Splash targets under the original paid AI/Ready parent."""
from copy import deepcopy

from services.combat_acid_splash_service import acid_target, apply_acid_targets, after_acid_damage, is_acid_splash
from services.combat_ai_spell_models import AiSpellResolution
from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS


def ai_acid_damage_checkpoint(context, checkpoint, target_id):
    """Match the current defense to the active AI cast's saved DEX and shared pool."""
    if (not isinstance(checkpoint, dict) or not is_acid_splash(context.get('spell_data'))
            or context.get('ready_cast')
            or context.get('spell_target') != target_id or context.get('acid_damage') != checkpoint):
        return False
    sequence = context.get('acid_sequence') or {}
    targets, index = sequence.get('targets') or [], sequence.get('index')
    saves = context.get('resolved_saves') or {}
    if (sequence.get('phase') != 'defenses' or not isinstance(targets, list)
            or len(targets) not in (1, 2) or any(not isinstance(key, str) or not key for key in targets)
            or len(set(targets)) != len(targets) or targets != context.get('target_ids')
            or type(index) is not int or not 0 <= index < len(targets) or targets[index] != target_id
            or sequence.get('results') or not isinstance(saves, dict) or set(saves) != set(targets)):
        return False
    shared = sequence.get('shared_damage') or {}
    save = checkpoint.get('save_result') or {}
    return ((sequence.get('checkpoints') or {}).get(target_id) == checkpoint
        and checkpoint.get('rolled') is True and not checkpoint.get('defense_offered')
        and not checkpoint.get('enemy_absorb_effect') and not checkpoint.get('enemy_absorb_target_absent')
        and not checkpoint.get('application') and not context.get('attack_roll')
        and type(shared.get('raw')) is int and shared['raw'] > 0 and isinstance(shared.get('dice'), dict)
        and checkpoint.get('raw_damage') == shared['raw'] and checkpoint.get('dice_detail') == shared['dice']
        and checkpoint.get('save_ability') == 'dex' and checkpoint.get('half_on_save') is False
        and save.get('success') is False and save == saves[target_id]
        and isinstance(checkpoint.get('save_damage'), dict) and bool(checkpoint.get('components')))


async def resolve_ai_acid_splash(db, *, session, combat, caster, caster_id, actor_name,
                                context, enemies, spell_service_obj):
    spell = context['spell_data']
    ready = context.get('ready_cast')
    cast_state = {'origin': {'source': 'ready_spell' if ready else 'ai_spell',
        **({'ready_action': deepcopy(ready)} if ready else {})}}

    async def stage(*, checkpoint=None, prompt=None):
        context['spell_target'] = acid_target(context)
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
                caster_name=actor_name, context=context, damage_checkpoint=checkpoint, after_prompt=prompt,
                shield_caster=caster)

    async def before_damage(checkpoint):
        await stage(checkpoint=checkpoint)

    async def stage_prompt(prompt):
        await stage(prompt=prompt)

    async def returns():
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=actor_name, context=context)

    async def after_damage(checkpoint, application):
        context['spell_target'] = acid_target(context)
        await after_acid_damage(db, session=session, combat=combat, caster=caster,
            pending=context, spell=spell, cast_state=cast_state, checkpoint=checkpoint,
            application=application, family='acid_ready_ai' if ready else 'acid_ai',
            stage_hook=stage_prompt, returns_hook=returns)

    async def progress(_pending):
        # Concentration exits/retaliation may replace authoritative enemy objects.
        enemies[:] = (session.game_state or {}).get('enemies', enemies)

    from services.combat_spell_reference_service import saved_spell_name
    runtime_name = saved_spell_name(context, snapshot=spell)
    application = await apply_acid_targets(db, pending=context, cast_state=cast_state, caster=caster,
        before_damage_hook=before_damage, after_damage_hook=after_damage, persist_progress_hook=progress,
        session=session, combat=combat, session_id=session.id, caster_id=caster_id,
        enemies=enemies, target_ids=context['target_ids'], is_aoe=False, spell_type='damage',
        spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_mod=context['spell_mod'], bonus_healing=False, spell=spell, damage_values=None,
        spell_save_dc=context['spell_save_dc'], is_crit=False, attack_hit=None, attack_roll=None,
        resolved_saves=context['resolved_saves'],
        resolve_damage=lambda _name, *args: spell_service_obj.resolve_damage(
            runtime_name, *args, character_level=context['character_level']),
        resolve_heal=lambda _name, *args: spell_service_obj.resolve_heal(runtime_name, *args))
    rows = deepcopy(application.aoe_results)
    first = rows[0] if rows else {}
    dice_detail = application.dice_detail
    if effects := context.get(ABSORB_EFFECTS):
        dice_detail['enemy_absorptions'] = deepcopy(effects)
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=first.get('target_id'), spell_data=spell, is_cantrip=True,
        damage=application.result_damage, damage_type='acid', dice_detail=dice_detail,
        target_results=rows, target_state=first or None, target_new_hp=first.get('new_hp'),
        target_name=first.get('target_name', ''),
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{dice_detail['mechanical_summary']}")
