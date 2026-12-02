"""Continue paid damage for spells that share one roll across targets."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_banishment_return_ray_service import stage_ray_returns
from services.combat_concentration_service import do_concentration_check
from services.combat_control_damage_choice_service import accept_control_damage_choice, advance_control_damage_choice
from services.combat_control_damage_save_service import finish_control_damage_save, roll_control_damage_save
from services.combat_core_spell_service import field
from services.combat_death_save_service import turn_token
from services.combat_enemy_damage_service import apply_enemy_injury
from services.combat_ray_aftermath_service import advance_ray_aftermath
from services.combat_ray_concentration_service import continue_ray_frame, finish_ray_concentration, load_ray_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def after_shared_spell_damage(db, *, session, combat, caster, pending, spell, cast_state, checkpoint,
        application, kind, family, concentration_context, stage_hook, returns_hook):
    sequence = pending[f'{kind}_sequence']
    target_id = sequence['targets'][sequence['index']]
    caster_id = str(field(caster, 'id'))
    ready = cast_state['origin'].get('ready_action')
    origin = {'family': family or (f'{kind}_ready' if ready else kind), 'source': f'{kind}_spell_damage',
        'caster_id': caster_id, 'target_id': target_id, 'target_index': sequence['index'],
        'target_total': len(sequence['targets'])}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])

    async def process_returns():
        if returns_hook:
            await returns_hook()
        else:
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])

    target_state = checkpoint['application']['target_state']
    damage = application.target_state['damage']
    target = await db.get(Character, target_id)
    if target is None:
        enemies = list((session.game_state or {}).get('enemies') or [])
        enemy = next((row for row in enemies if str(row.get('id')) == target_id), None)
        if enemy is None:
            raise HTTPException(409, '原共享伤害目标已丢失，请刷新。')
        if captured := checkpoint.pop('control_save_pending', None):
            rolled = await roll_control_damage_save(db, session, enemy, damage,
                combat=combat, enemies=enemies, captured=captured)
            if rolled:
                result = await finish_control_damage_save(db, session, enemy, rolled, enemies=enemies)
                if result:
                    target_state['condition_damage_save'] = result
        if not checkpoint.get('concentration_started'):
            checkpoint['concentration_started'] = True
            settled = await apply_enemy_injury(db, session=session, combat=combat, enemy=enemy,
                enemies=enemies, damage=damage, injury=application.target_state['damage_result'])
            target_state.update(deepcopy(settled['target_state']))
            if settled['concentration_check']:
                checkpoint['application']['dice_detail']['concentration_check'] = deepcopy(settled['concentration_check'])
        await process_returns()
        return

    prompt = await advance_control_damage_choice(db, session=session, combat=combat, character=target,
        checkpoint=checkpoint, origin=origin, target_state=target_state)
    if prompt:
        await finish_ray_concentration(db, session, combat, target, checkpoint, None, caster_id)
    else:
        if not checkpoint.get('concentration_started'):
            checkpoint['concentration_started'] = True
            log = await do_concentration_check(target, damage, str(session.id), session=session,
                combat=combat, continuation=origin, context=concentration_context)
            await finish_ray_concentration(db, session, combat, target, checkpoint, log, caster_id)
        state = get_turn_state(combat, target_id)
        concentration = state.get('pending_indomitable') or {}
        saved = concentration.get('continuation') or {}
        if all(saved.get(key) == value for key, value in origin.items()):
            concentration.update(damage_applied=True, applied_damage=damage)
            state['pending_indomitable'] = concentration
            save_turn_state(combat, target_id, state)
            prompt = concentration
        else:
            await process_returns()
            application.target_state = deepcopy(target_state)
            application.dice_detail = deepcopy(checkpoint['application']['dice_detail'])
            prompt = await advance_ray_aftermath(db, session=session, combat=combat, checkpoint=checkpoint,
                application=application, origin=origin, caster_name=field(caster, 'name'),
                spell_name=pending['spell_name'], spell=spell)
            if not prompt:
                await process_returns()

    if prompt:
        if stage_hook:
            return await stage_hook(prompt)
        from services.combat_spell_hit_reaction_service import stage_spell_hit
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)


async def resolve_shared_control_save(db, *, session, combat, character, req, prompt, user_id):
    from api.combat._shared import _project_combat_event_for_user

    origin = prompt['continuation']
    kind = 'area' if origin['source'] == 'area_spell_damage' else 'acid'
    frame, context, pending = load_ray_frame(combat, origin)
    identity = pending if origin['family'] == f'{kind}_ai' else frame
    sequence = pending.get(f'{kind}_sequence') or {}
    checkpoint = pending.get(f'{kind}_damage') or {}
    index, targets = sequence.get('index'), sequence.get('targets') or []
    target_id = str(character.id)
    if (req.pending_spell_id or req.target_id not in {None, target_id}
            or req.combat_id != str(combat.id) or identity.get('combat_id') != str(combat.id)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('turn_token') != turn_token(combat) or sequence.get('phase') != 'aftermath'
            or type(index) is not int or not 0 <= index < len(targets)
            or index != origin.get('target_index') or targets[index] != target_id
            or (checkpoint.get('application') or {}).get('target_state', {}).get('target_id') != target_id):
        raise HTTPException(409, '原共享伤害的受伤豁免已变化，请刷新。')
    save = accept_control_damage_choice(combat, character, req, checkpoint, prompt)
    response = await continue_ray_frame(db, session=session, combat=combat, character=character, req=req,
        origin=origin, frame=frame, context=context, pending=pending, user_id=user_id, save=save,
        effect={'type': 'condition_damage_save_choice', 'save': deepcopy(save)})
    return await _project_combat_event_for_user(db, session, user_id, response)
