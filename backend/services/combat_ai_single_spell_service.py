"""One paid AI/Ready attack with an original elemental plan and rider save."""
from copy import deepcopy

from services.combat_ai_spell_models import AiSpellResolution


async def resolve_ai_single_spell(db, *, session, combat, caster, caster_id,
        actor_name, context, enemies, spell_service_obj):
    from services.combat_spell_application_service import apply_confirmed_spell_effects
    from services.combat_single_spell_service import after_single_damage, resolve_single_damage, populate_single_miss_target
    spell, attack = context['spell_data'], context['attack_roll']
    ready = context.get('ready_cast')
    checkpoint = context.setdefault('single_damage', {})
    cast_state = {'origin': {'source':'ready_spell' if ready else 'ai_spell',
        'caster_id':str(caster_id), 'hit_id':context['single_attack']['hit_id'],
        **({'ready_action':deepcopy(ready)} if ready else {})},
        'spell_context':{'spell_save_dc':context['spell_save_dc']}}

    async def stage(*, damage=None, prompt=None):
        if not prompt and not context.get('allow_hit_reactions', True):
            return
        if ready:
            from services.combat_ready_spell_hit_service import stage_ready_spell_hit
            await stage_ready_spell_hit(db, session=session, combat=combat,
                caster_id=caster_id, caster_name=actor_name, ready_action=ready,
                spell=spell, spell_name=context['spell_name'], target_id=context['spell_target'],
                attack_roll=attack, context=context, engine='enemy',
                damage_checkpoint=damage, after_prompt=prompt)
        else:
            from services.combat_ai_spell_hit_service import stage_ai_spell_hit
            await stage_ai_spell_hit(db, session=session, combat=combat,
                caster_id=caster_id, caster_name=actor_name, context=context,
                damage_checkpoint=damage, after_prompt=prompt)

    async def before_damage(saved):
        await stage(damage=saved)

    async def stage_prompt(prompt):
        await stage(prompt=prompt)

    async def returns():
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat,
            caster_id=caster_id, caster_name=actor_name, context=context)

    async def after_damage(saved, application):
        await after_single_damage(db, session=session, combat=combat, caster=caster,
            pending=context, spell=spell, cast_state=cast_state, checkpoint=saved,
            application=application, family='single_ready_ai' if ready else 'single_ai',
            stage_hook=stage_prompt, returns_hook=returns)

    from services.combat_spell_reference_service import saved_spell_name
    runtime_name = saved_spell_name(context, snapshot=spell)
    resolved_saves = context.get('resolved_saves')
    resolve_damage = lambda *_args: resolve_single_damage(context, spell, resolved_saves=resolved_saves)
    blight_facts = context.get('blight_target_facts') or {}
    toll_facts = context.get('toll_target_facts')
    if blight_facts.get('branch') == 'unaffected':
        from services.combat_single_spell_service import apply_unaffected_blight
        application = await apply_unaffected_blight(db, pending=context, spell=spell, enemies=enemies)
    else:
        application = await apply_confirmed_spell_effects(db, session=session, combat=combat,
            session_id=session.id, caster_id=caster_id, enemies=enemies,
            target_ids=[context['spell_target']], is_aoe=False, spell_type='damage',
            spell_name=context['spell_name'], spell_level=context['spell_level'],
            spell_mod=context['spell_mod'], bonus_healing=False, spell=spell, damage_values=None,
            spell_save_dc=context['spell_save_dc'], is_crit=bool((attack or {}).get('is_crit')),
            attack_hit=(attack or {}).get('hit'), attack_roll=attack, resolved_saves=resolved_saves,
            resolve_damage=resolve_damage,
            resolve_heal=lambda _name, *args: spell_service_obj.resolve_heal(runtime_name, *args),
            damage_checkpoint=checkpoint, before_damage=before_damage, after_damage=after_damage,
            defer_concentration=True, defer_enemy_concentration=True)
    if (attack or {}).get('hit') is False:
        await populate_single_miss_target(db, application=application,
            target_id=context['spell_target'], enemies=enemies)
    for key, value in (checkpoint.get('application') or {}).items():
        setattr(application, key, deepcopy(value))
    for log in application.concentration_logs:
        db.add(log)
    enemies[:] = (session.game_state or {}).get('enemies', enemies)
    target_state = deepcopy(application.target_state or {})
    actual = target_state.get('damage', 0)
    summary = '法术攻击未命中。' if not (attack or {}).get('hit') else f'法术攻击命中，造成{actual}点伤害。'
    if blight_facts:
        summary = '目标不受枯萎术影响。' if blight_facts['branch'] == 'unaffected' else f'体质豁免结算，造成{actual}点坏死伤害。'
    if toll_facts:
        summary = f'感知豁免结算，造成{actual}点坏死伤害。'
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=context['spell_target'], spell_data=spell, is_cantrip=spell.get('level') == 0,
        attack_roll=deepcopy(attack), spell_attack_required=not bool(blight_facts or toll_facts), damage=actual,
        damage_type=spell.get('damage_type'), dice_detail=deepcopy(application.dice_detail),
        target_state=target_state or None, target_new_hp=application.target_new_hp,
        single_attack_complete=True,
        target_name=target_state.get('target_name') or context.get('attack_target_name', ''),
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{summary}")
