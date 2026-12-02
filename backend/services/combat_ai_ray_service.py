"""One paid AI cast, with durable progress across each ray's Shield window."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_ray_spell_service import is_ray_spell, ray_targets, ray_target_results, validate_ray_targets, ray_interrupted


def _active_ray_index(context, target_id):
    spell = context.get('spell_data') or {}
    sequence = context.get('ray_sequence') or {}
    targets = sequence.get('targets') or []
    index = sequence.get('index')
    if (not is_ray_spell(spell) or spell.get('rules_version', '5e_2014') != '5e_2014'
            or context.get('ready_cast') or type(index) is not int or not 0 <= index < len(targets)
            or len(sequence.get('results') or []) != index or context.get('spell_target') != target_id
            or targets[index] != target_id):
        return None
    return index + 1


def ai_ray_shield_index(context, target_id):
    """Identify the saved attack before rolling this ray's damage."""
    damage = context.get('ray_damage') or {}
    if not damage.get('rolled') and not damage.get('application'):
        return _active_ray_index(context, target_id)
    return None


def ai_ray_absorb_index(context, target_id, checkpoint):
    """Bind the defense to the hit and saved damage of the current ray."""
    attack = context.get('attack_roll') or {}
    if (context.get('allow_hit_reactions', True) and context.get('ray_damage') is checkpoint
            and checkpoint.get('rolled') and not checkpoint.get('application')
            and attack.get('hit') is True and attack.get('spell_attack') is True):
        return _active_ray_index(context, target_id)
    return None


def apply_ai_ray_shield(context, effect):
    from services.enemy_spell_shield_counterspell_service import EFFECTS

    effect['ray_index'] = context['ray_sequence']['index'] + 1
    if effect.get('hit_blocked'):
        attack = context['attack_roll']
        new_ac = effect.setdefault('new_ac', attack['target_ac'] + 5)
        attack.update(target_ac=new_ac, hit=False, is_crit=False, forced_crit=None)
    context.setdefault(EFFECTS, []).append(deepcopy(effect))


async def validate_ai_ray_plan(db, *, caster, caster_id, session, combat, enemies,
        spell, level, decision, target_id, legal_targets, ready_cast=None):
    if combat is None or session is None:
        raise HTTPException(400, '射线需要战斗中的实际位置。')
    targets = ray_targets(spell, level, decision.get('_ray_targets') or [target_id])
    allowed = {str(t['id']) for t in legal_targets if t.get('hp_current', 0) > 0
        or ready_cast and str(t['id']) == ready_cast.get('target_id')}
    if any(t not in allowed for t in targets):
        raise HTTPException(400, '射线计划包含当前不可攻击的目标。')
    await validate_ray_targets(db, caster=caster, caster_id=caster_id, session=session,
        combat=combat, enemies=enemies, targets=targets, check_casting=not ready_cast)
    return {'targets': targets, 'index': 0, 'results': [], 'reactions': []}


async def target_snapshot(db, session, target_id, enemies):
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_enemy_damage_service import enemy_target_state
    target = next((e for e in enemies if str(e.get('id')) == target_id), None)
    if target is not None:
        return enemy_target_state(target)
    target = await db.get(Character, target_id)
    if target is None or str(target.session_id) != str(session.id):
        raise HTTPException(409, '原射线目标已离场，请刷新。')
    return {**build_character_target_state(target), 'target_id': target_id,
        'target_name': target.name, 'new_hp': target.hp_current,
        'spell_slots': dict(target.spell_slots or {}), 'class_resources': dict(target.class_resources or {}),
        'condition_durations': dict(target.condition_durations or {})}


async def resolve_ai_rays(db, *, session, combat, caster, caster_id, actor_name, actor_derived,
        is_enemy, enemies, all_characters, context, spell_service_obj, roll_dice_func, resume_hit=None):
    from services.combat_ai_spell_service import _roll_ai_spell_attack
    from services.combat_ai_spell_hit_service import stage_ai_spell_hit
    from services.combat_spell_application_service import SpellApplicationResult, apply_confirmed_spell_effects
    from services.combat_ai_spell_models import AiSpellResolution
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS, EFFECTS

    seq, spell = context['ray_sequence'], context['spell_data']
    from services.combat_spell_reference_service import saved_spell_name
    runtime_name = saved_spell_name(context, snapshot=spell)
    if context.pop('return_between_rays', False):
        resume_hit = None
    while seq['index'] < len(seq['targets']):
        if is_enemy:
            caster = next(e for e in enemies if str(e.get('id')) == caster_id)
        if ray_interrupted(caster, seq, context.get('ray_damage') or {}, (resume_hit or {}).get('attack_roll'),
                combat=combat, caster_id=caster_id):
            break
        # A creature knocked unconscious by the previous ray no longer imposes
        # the adjacent-hostile penalty. Observations at turn start are stale.
        live_characters = []
        for observation in all_characters:
            character = await db.get(Character, str(observation['id']))
            if character:
                live_characters.append({**observation, 'hp_current': character.hp_current,
                    'conditions': list(character.conditions or []),
                    'class_resources': dict(character.class_resources or {})})
        target_id = seq['targets'][seq['index']]
        context['spell_target'] = target_id
        from services.combat_ray_absence_service import absent_ray_application
        application = await absent_ray_application(db, session=session, caster=caster, target_id=target_id,
            checkpoint=context.get('ray_damage') or {}, enemies=enemies)
        if resume_hit is not None:
            attack = deepcopy(resume_hit['attack_roll'])
            resume_hit = None
            shield = (context.get(EFFECTS) or [{}])[-1]
            if (application is None and shield.get('source') == 'ai_ray_enemy_shield'
                    and shield.get('cancelled_action') == 'ray_spell'
                    and shield.get('caster_id') == target_id and shield.get('ray_index') == seq['index'] + 1):
                from services.combat_spell_hit_absence_service import cancelled_spell_hit_dice
                application = SpellApplicationResult(dice_detail=cancelled_spell_hit_dice(attack))
            damage = context.get('ray_damage') or {}
            if application is None and damage.get('enemy_absorb_target_absent'):
                from services.combat_spell_hit_absence_service import cancelled_spell_hit_dice
                application = SpellApplicationResult(dice_detail={
                    **deepcopy(damage['dice_detail']), **cancelled_spell_hit_dice(attack)})
        elif application is not None:
            attack = {}
        else:
            attack, name = await _roll_ai_spell_attack(db, session=session, combat=combat,
                is_enemy=is_enemy, caster=caster, actor_derived=actor_derived,
                spell_name=context['spell_name'], spell_data=spell, spell_target=target_id,
                enemies=enemies, all_characters=live_characters, positions=combat.entity_positions,
                grid_data=combat.grid_data, turn_states=combat.turn_states,
                roll_dice_func=roll_dice_func, refresh_target=True)
            context.update(attack_roll=attack, attack_target_name=name)
            if context.get('ready_cast'):
                if context.get('allow_hit_reactions', True):
                    from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                    await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, ready_action=context['ready_cast'], spell=spell,
                        spell_name=context['spell_name'], target_id=target_id, attack_roll=attack,
                        context=context, engine='enemy')
            else:
                shield = await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, context=context,
                    shield_caster=caster if not is_enemy and context.get('allow_hit_reactions', True) else None)
                if shield:
                    apply_ai_ray_shield(context, shield)
                    enemies[:] = (session.game_state or {}).get('enemies', enemies)
        async def before_damage(checkpoint):
            if context.get('ready_cast'):
                if context.get('allow_hit_reactions', True):
                    from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                    await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, ready_action=context['ready_cast'], spell=spell,
                        spell_name=context['spell_name'], target_id=target_id, attack_roll=attack,
                        context=context, engine='enemy', damage_checkpoint=checkpoint)
            else:
                await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, context=context, damage_checkpoint=checkpoint)
        async def after_damage(checkpoint, application):
            from services.combat_ray_concentration_service import advance_ray_damage_saves
            ready = context.get('ready_cast') or {}
            origin = {'family': 'ready' if ready else 'ai', 'caster_id': caster_id,
                'target_id': target_id, 'ray_index': seq['index'], 'ray_total': len(seq['targets'])}
            if ready:
                origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or target_id)
            prompt = await advance_ray_damage_saves(db, session=session, combat=combat,
                checkpoint=checkpoint, application=application, origin=origin)
            if not prompt:
                from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
                await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, context=context)
                from services.combat_ray_aftermath_service import advance_ray_aftermath
                prompt = await advance_ray_aftermath(db, session=session, combat=combat,
                    checkpoint=checkpoint, application=application, origin=origin,
                    caster_name=actor_name, spell_name=context['spell_name'])
                if not prompt:
                    await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, context=context)
            if prompt:
                if ready:
                    from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                    await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, ready_action=ready, spell=spell,
                        spell_name=context['spell_name'], target_id=target_id, attack_roll=attack,
                        context=context, engine='enemy', after_prompt=prompt)
                else:
                    await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, context=context, after_prompt=prompt)
        if application is None:
            application = await apply_confirmed_spell_effects(db, session=session, combat=combat,
                session_id=session.id, caster_id=caster_id, enemies=enemies, target_ids=[target_id],
                is_aoe=False, spell_type='damage', spell_name=context['spell_name'],
                spell_level=context['spell_level'], spell_mod=context['spell_mod'], bonus_healing=False,
                spell=spell, damage_values=None, spell_save_dc=context['spell_save_dc'],
                is_crit=bool(attack.get('is_crit')), attack_hit=attack['hit'], attack_roll=attack,
                resolve_damage=lambda _name, *args: spell_service_obj.resolve_damage(
                    runtime_name, *args, character_level=context['character_level']),
                resolve_heal=lambda _name, *args: spell_service_obj.resolve_heal(runtime_name, *args),
                damage_checkpoint=context.setdefault('ray_damage', {}), before_damage=before_damage, after_damage=after_damage,
                defer_control_damage_save=True)
        for log in application.concentration_logs:
            db.add(log)
        # Concentration cleanup can replace enemy objects. Keep the caller's list
        # current, so end-of-turn/outcome processing cannot resurrect old effects.
        enemies[:] = (session.game_state or {}).get('enemies', enemies)
        snapshot = {**(application.target_state or {}),
            **await target_snapshot(db, session, target_id, enemies)}
        actual = (application.target_state or {}).get('damage', 0)
        snapshot['damage'] = actual
        seq['results'].append({'index': seq['index'] + 1, 'target_id': target_id,
            'attack_roll': deepcopy(attack), 'damage': actual, 'raw_damage': application.result_damage,
            'dice_detail': deepcopy(application.dice_detail), 'target_state': snapshot})
        seq['index'] += 1
        context.pop('ray_damage', None)
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=actor_name, context=context, between=True)
    results = seq['results']
    targets = ray_target_results(results)
    effects = context.get(EFFECTS) or []
    absorptions = context.get(ABSORB_EFFECTS) or []
    from services.combat_ray_absence_service import ray_summary
    summary = '；'.join(ray_summary(r) for r in results)
    if seq.get('interrupted'):
        from services.combat_ray_spell_service import ray_interruption_summary
        summary += ray_interruption_summary(seq['interrupted'])
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=results[-1]['target_id'], spell_data=spell, is_cantrip=False,
        attack_roll=deepcopy(results[-1]['attack_roll']), spell_attack_required=True,
        damage=sum(r['damage'] for r in results), damage_type='fire',
        dice_detail={'rays': deepcopy(results), 'total': sum(r['raw_damage'] for r in results),
            **({'enemy_shields': deepcopy(effects)} if effects else {}),
            **({'enemy_absorptions': deepcopy(absorptions)} if absorptions else {}),
            'mechanical_summary': summary, **({'interrupted': seq['interrupted']} if seq.get('interrupted') else {})}, target_results=targets,
        target_state=deepcopy(next(t for t in targets if t['target_id'] == results[-1]['target_id'])),
        target_new_hp=results[-1]['target_state']['new_hp'],
        target_name=results[-1]['target_state']['target_name'],
        mechanical_narration=f'{actor_name}施放{context["spell_name"]}。{summary}')
