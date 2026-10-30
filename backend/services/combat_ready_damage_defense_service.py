"""Enemy Ready damage shares the same saved roll and mitigation as characters."""
from copy import deepcopy


async def apply_ready_enemy_damage(db, *, session, combat, caster_id, caster_name, ready,
        resolution, context, enemies, resolved_saves, spell_service, allow_hit_reactions=True):
    from services.combat_spell_application_service import apply_confirmed_spell_effects
    from services.combat_ready_spell_hit_service import stage_ready_spell_hit
    from services.combat_spell_reference_service import saved_spell_name
    runtime_name = saved_spell_name(context, snapshot=resolution.spell_data)
    context['resolved_saves'] = deepcopy(resolved_saves)
    checkpoint = context.setdefault('ready_damage', {})
    if 'ready_contact' not in context:
        from services.combat_ready_contact_service import capture_ready_contact
        context['ready_contact'] = await capture_ready_contact(db, session, caster_id,
            resolution.spell_target, resolution.spell_data, resolution.attack_roll)

    async def before_damage(saved):
        if not allow_hit_reactions:
            return
        await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=caster_name, ready_action=ready, spell=resolution.spell_data,
            spell_name=resolution.spell_name, target_id=resolution.spell_target,
            attack_roll=resolution.attack_roll, context=context, engine='enemy', damage_checkpoint=saved)

    result = await apply_confirmed_spell_effects(db, session_id=str(session.id), session=session,
        combat=combat, caster_id=caster_id, enemies=enemies, target_ids=[resolution.spell_target],
        is_aoe=False, spell_type='damage', spell_name=resolution.spell_name,
        spell_level=resolution.spell_level, spell_mod=context['spell_mod'],
        bonus_healing=context['bonus_healing'], spell=resolution.spell_data,
        damage_values=None, spell_save_dc=context['spell_save_dc'],
        is_crit=bool((resolution.attack_roll or {}).get('is_crit')),
        attack_hit=(resolution.attack_roll or {}).get('hit'), attack_roll=resolution.attack_roll,
        resolve_damage=lambda _name, *args: spell_service.resolve_damage(
            runtime_name, *args, character_level=context['character_level']),
        resolve_heal=lambda _name, *args: spell_service.resolve_heal(runtime_name, *args), resolved_saves=resolved_saves,
        damage_checkpoint=checkpoint, before_damage=before_damage, defer_concentration=True)
    resolution.damage = (result.target_state or {}).get('damage', 0)
    resolution.dice_detail = result.dice_detail
    resolution.target_state = result.target_state
    resolution.target_new_hp = result.target_new_hp
    resolution.target_name = (result.target_state or {}).get('target_name', resolution.target_name)
    resolution.save_result = (result.target_state or {}).get('save')
    resolution.ready_contact = deepcopy(context.get('ready_contact'))
