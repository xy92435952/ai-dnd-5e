"""One paid AI/Ready attack with an original elemental plan and rider save."""
from copy import deepcopy

from services.combat_ai_spell_models import AiSpellResolution
from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS, EFFECTS


def apply_ai_single_enemy_shield(context, effect):
    """Apply the defense to the original attack before its damage checkpoint."""
    if effect.get('hit_blocked'):
        attack = context['attack_roll']
        new_ac = effect.setdefault('new_ac', attack['target_ac'] + 5)
        attack.update(target_ac=new_ac, hit=False, is_crit=False, forced_crit=None)
    context.setdefault(EFFECTS, []).append(deepcopy(effect))


async def resolve_ai_scene_spell(db, *, session, combat, caster, caster_id, actor_name, context, enemies):
    """Use the existing object and plant effects for a paid delayed AI cast."""
    spell = context['spell_data']
    target_id = context['spell_target']
    pending = {**context, 'pending_spell_id': context['_slow_scene_application_id']}
    plan = pending.get('fire_bolt_object_plan')
    attack = None
    if plan:
        from services.cantrip_source_service import spell_derived
        from services.combat_fire_bolt_object_spell_service import apply_object_spell
        from services.combat_spell_prepare_service import roll_spell_attack
        from services.combat_spell_roll_service import build_spell_ability_context
        from services.gameplay_domain import read_gameplay_state

        entity = read_gameplay_state(session).world.entities[target_id]
        attack = await roll_spell_attack(db, combat_obj=combat, session=session, caster=caster, caster_id=caster_id,
            spell=spell, target_id=target_id, enemies=enemies,
            ability_context=build_spell_ability_context(spell_derived(caster, spell, context['actor_derived'])))
        application = await apply_object_spell(db, pending=pending, session=session, combat=combat, spell=spell,
            spell_mod=context['spell_mod'], attack_hit=attack['hit'], is_crit=attack['is_crit'], attack_roll=attack)
        if entity.visibility.scope != 'party':
            from services.combat_spell_application_service import SpellApplicationResult
            application = SpellApplicationResult(dice_detail={'mechanical_summary': '场景物体的效果已结算。'})
    else:
        from services.combat_blight_cast_service import apply_blight_plant_effect, saved_blight_cast
        application = apply_blight_plant_effect(session, combat, pending=pending, cast=saved_blight_cast(context))

    dice = application.dice_detail
    target_state = application.target_state
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=target_id if target_state else None, spell_data=spell, is_cantrip=spell.get('level') == 0,
        attack_roll=attack if target_state else None, spell_attack_required=bool(plan),
        damage=application.result_damage, damage_type=spell.get('damage_type'), dice_detail=dice,
        target_state=target_state, target_new_hp=application.target_new_hp, save_result=application.save_detail,
        single_attack_complete=True,
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{dice['mechanical_summary']}")


async def resolve_ai_single_spell(db, *, session, combat, caster, caster_id,
        actor_name, context, enemies, spell_service_obj):
    from services.combat_spell_application_service import SpellApplicationResult, apply_confirmed_spell_effects
    from services.combat_single_spell_service import after_single_damage, resolve_single_damage, populate_single_miss_target
    spell, attack = context['spell_data'], context['attack_roll']
    ready = context.get('ready_cast')
    checkpoint = context.setdefault('single_damage', {})
    effects = context.get(EFFECTS) or []
    shield = effects[-1] if effects else {}
    defender_absent = checkpoint.get('enemy_absorb_target_absent') and checkpoint.get('enemy_absorb_effect')
    cancelled = (shield.get('cancelled_action') == 'spell_hit' or defender_absent) and not checkpoint.get('application')
    blocked = bool(shield.get('hit_blocked'))
    if effects or defender_absent:
        enemies[:] = (session.game_state or {}).get('enemies', enemies)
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
    if cancelled:
        from services.combat_spell_hit_absence_service import cancelled_spell_hit_dice
        application = SpellApplicationResult(dice_detail={
            **deepcopy(checkpoint.get('dice_detail') or {}),
            **cancelled_spell_hit_dice(attack),
        })
    elif blight_facts.get('branch') == 'unaffected':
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
            defer_concentration=True, defer_enemy_concentration=True, defer_control_damage_save=True)
    if cancelled or (attack or {}).get('hit') is False:
        await populate_single_miss_target(db, application=application,
            target_id=context['spell_target'], enemies=enemies)
    for key, value in (checkpoint.get('application') or {}).items():
        setattr(application, key, deepcopy(value))
    for log in application.concentration_logs:
        db.add(log)
    enemies[:] = (session.game_state or {}).get('enemies', enemies)
    target_state = deepcopy(application.target_state or {})
    actual = target_state.get('damage', 0)
    dice_detail = deepcopy(application.dice_detail)
    if effects:
        dice_detail['enemy_shields'] = deepcopy(effects)
    absorptions = context.get(ABSORB_EFFECTS)
    if absorptions:
        dice_detail['enemy_absorptions'] = deepcopy(absorptions)
    if blocked:
        dice_detail['spell_blocked'] = True
    summary = '法术攻击未命中。' if not (attack or {}).get('hit') else f'法术攻击命中，造成{actual}点伤害。'
    if cancelled:
        summary = '法术参与者已离场，保留原骰点和已付资源，未造成伤害。'
    elif blocked:
        summary = '目标的护盾术挡下了原法术攻击。'
    if blight_facts:
        summary = '目标不受枯萎术影响。' if blight_facts['branch'] == 'unaffected' else f'体质豁免结算，造成{actual}点坏死伤害。'
    if toll_facts:
        summary = f'感知豁免结算，造成{actual}点坏死伤害。'
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=context['spell_target'], spell_data=spell, is_cantrip=spell.get('level') == 0,
        attack_roll=deepcopy(attack), spell_attack_required=not bool(blight_facts or toll_facts), damage=actual,
        damage_type=spell.get('damage_type'), dice_detail=dice_detail,
        target_state=target_state or None, target_new_hp=application.target_new_hp,
        target_results=[target_state] if (effects or absorptions) and target_state else [],
        single_attack_complete=True,
        target_name=target_state.get('target_name') or context.get('attack_target_name', ''),
        mechanical_narration=f"{actor_name}施放{context['spell_name']}。{summary}")
