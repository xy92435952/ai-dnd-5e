"""A released Ready spell and its movement parent share one defensive choice."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_magic_missile_service import (
    is_magic_missile, magic_missile_trigger, missile_shield_offered, shield_blocks_magic_missile,
)
from services.combat_reaction_command_service import require_reaction_trigger
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_ready_spell_hit'
ENEMY_SHIELD_SOURCE = 'enemy_ready_spell'


def acid_ready_receipts(context):
    """Keep this paid Acid child's choices across nested return contexts."""
    pending = context.get('pending') or context
    return list({item['key']: deepcopy(item) for item in
                 [*pending.get('ready_receipts', []), *context.get('ready_receipts', [])]}.values())


class ReadySpellHitPending(Exception):
    def __init__(self, result):
        self.result = result
        super().__init__('Waiting for Shield against a released Ready spell')


def save_ready_spell_hit_frame(combat, *, caster_id, target_id, ready_action, spell, context,
        pending_reaction_id, engine='character', initial_save=False, temporary_hp_choice=False, damage=0,
        spell_name=None):
    """Pay the release reaction and preserve the original spell checkpoint."""
    state = get_turn_state(combat, caster_id)
    state['reaction_used'] = True
    state.pop('ready_action', None)
    spell_name = spell_name or (context.get('pending') or context).get('spell_name') or ready_action['spell_name']
    state['ready_action_resolved'] = {'action_type': 'spell', 'spell_name': spell_name,
        'target_id': str(target_id), 'damage': damage, 'awaiting_damage': True}
    context.setdefault('ready_receipts', deepcopy((context.get('pending') or {}).get('ready_receipts', [])))
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending_reaction_id': pending_reaction_id, 'target_id': str(target_id),
        'ready_action': deepcopy(ready_action), 'spell': deepcopy(spell),
        'engine': engine, 'context': deepcopy(context), 'initial_save': initial_save,
        **({'temporary_hp_choice': True} if temporary_hp_choice else {})}
    save_turn_state(combat, caster_id, state)
    return state


async def wait_enemy_ready_spell_hit(db, *, combat, caster_id, caster_name, ready_action,
        spell_name, enemy, attack_roll, reaction_prompt, shield_enemy_name=None, ray_sequence=None,
        defense_spell_name='护盾术'):
    from services.combat_move_continuation_service import public_move_state
    from services.combat_ray_spell_service import ray_target_results
    from services.combat_ready_spell_concentration_service import (
        build_ready_spell_actor_state, clear_ready_spell_concentration_hold,
    )

    caster = await db.get(Character, caster_id)
    actor_state = clear_ready_spell_concentration_hold(caster, ready_action)
    if not actor_state and caster.concentration is None:
        actor_state = build_ready_spell_actor_state(caster)
    defender_name = shield_enemy_name or enemy['name']
    completed = (ray_sequence or {}).get('results') or []
    damage = sum(ray['damage'] for ray in completed)
    targets = ray_target_results(completed)
    return {'type': 'ready_action', 'action_type': 'spell', 'applied': True,
        'trigger': ready_action['trigger'], 'condition_text': ready_action.get('condition_text'),
        'actor_id': str(caster_id), 'actor_name': caster_name, 'actor_is_enemy': False,
        'target_id': str(enemy['id']), 'target_name': enemy['name'], 'target_is_enemy': True,
        'spell_name': spell_name, 'spell_level': ready_action.get('spell_level', 0),
        'attack_result': deepcopy(attack_roll), 'target_new_hp': enemy['hp_current'], 'damage': damage, 'heal': 0,
        **({'dice_detail': {'rays': deepcopy(completed), 'total': damage}, 'target_results': targets,
            'target_state': targets[-1] if targets else None} if ray_sequence else {}),
        'awaiting_damage': True, 'pending_defense': True, 'pending_counterspell': True,
        'pending_movement': True, 'pending_save': True, 'reaction_used': True,
        **({'actor_state': actor_state, 'concentration_ended': True} if actor_state else {}),
        'reaction_prompt': reaction_prompt, 'turn_state': public_move_state(get_turn_state(combat, caster_id)),
        'narration': f'{caster_name}释放准备法术{spell_name}，等待反制{defender_name}的{defense_spell_name}。'}


def apply_enemy_ready_spell_hit(pending, effect):
    from services.enemy_spell_shield_counterspell_service import EFFECTS

    if sequence := pending.get('ray_sequence'):
        effect['ray_index'] = sequence['index'] + 1
    if effect.get('hit_blocked') and pending.get('missile_sequence'):
        effect['spell_blocked'] = True
    elif effect.get('hit_blocked'):
        roll = pending['attack_roll']
        new_ac = effect.setdefault('new_ac', roll['target_ac'] + 5)
        roll.update(target_ac=new_ac, hit=False, is_crit=False, forced_crit=None)
        pending.update(hit=False, is_crit=False)
    pending.setdefault(EFFECTS, []).append(deepcopy(effect))


async def stage_ready_spell_hit(db, *, session, combat, caster_id, caster_name, ready_action,
        spell, spell_name, target_id, attack_roll, context, engine, damage_checkpoint=None, after_prompt=None):
    missile = is_magic_missile(spell_name, spell)
    choosing_target = (after_prompt or {}).get('trigger') == 'ray_target_choice'
    shared_choice = (after_prompt or {}).get('trigger') == 'area_shared_damage'
    initial_save = ((after_prompt or {}).get('continuation') or {}).get('kind') == 'spell_save'
    temporary_hp_choice = (after_prompt or {}).get('trigger') == 'temporary_hp_choice'
    acid_after_damage = bool((context.get('pending') or context).get('acid_sequence') and after_prompt)
    area = bool((context.get('pending') or context).get('area_plan'))
    area_after_damage = bool((context.get('pending') or context).get('area_sequence') and after_prompt)
    original = context.get('pending') or context
    save_after_damage = bool((original.get('blight_target_facts') or original.get('toll_target_facts'))
        and after_prompt)
    area_push = bool((after_prompt or {}).get('area_push_pending'))
    if initial_save or temporary_hp_choice or shared_choice or area_push:
        target_id = after_prompt['reactor_character_id']
    if not combat or spell.get('aoe') and not area or (damage_checkpoint is None and not initial_save and not temporary_hp_choice and not choosing_target and not missile and not acid_after_damage and not area_after_damage and not save_after_damage and not (attack_roll or {}).get('hit')):
        return
    target = await db.get(Character, caster_id if choosing_target else target_id)
    if target is None and engine == 'character' and not after_prompt and damage_checkpoint is not None:
        from services.ready_enemy_spell_shield_counterspell_service import stage_enemy_ready_spell_absorb
        return await stage_enemy_ready_spell_absorb(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=caster_name, ready_action=ready_action, spell=spell, spell_name=spell_name,
            enemy_id=target_id, attack_roll=attack_roll, context=context, damage_checkpoint=damage_checkpoint)
    from services.combat_ray_spell_service import is_focused_ray_target, is_ray_spell, is_selected_ready_ray
    from services.combat_ready_trigger_service import is_ordinary_ready_single_attack
    missile_shield = missile and missile_shield_offered(original, target_id)
    fire_bolt_hit = (spell.get('name_en') == 'Fire Bolt' and original.get('single_attack')
        and original.get('target_ids') == [target_id])
    ordinary_single_hit = (ready_action.get('_movement_depth', 0) == 0
        and ready_action.get('_movement_owner_id') == target_id
        and original.get('target_ids') == [target_id] and original.get('attack_roll') == attack_roll
        and (attack_roll or {}).get('hit') and is_ordinary_ready_single_attack(spell_name, spell))
    ray_hit = is_ray_spell(spell) and (
        is_focused_ray_target(original, target_id) or is_selected_ready_ray(original, target_id))
    if (target is None and engine == 'character' and not after_prompt and damage_checkpoint is None
            and (missile_shield or fire_bolt_hit or ray_hit or ordinary_single_hit)):
        from services.ready_enemy_spell_shield_counterspell_service import stage_enemy_ready_spell_shield
        effect = await stage_enemy_ready_spell_shield(db, session=session, combat=combat,
            caster_id=caster_id, caster_name=caster_name, ready_action=ready_action,
            spell=spell, spell_name=spell_name, enemy_id=target_id, attack_roll=attack_roll,
            context=context, magic_missile=missile_shield)
        if effect:
            apply_enemy_ready_spell_hit(original, effect)
        return
    if (not target or str(target.session_id) != str(session.id)
            or not after_prompt and shield_blocks_magic_missile(spell_name, spell, target)):
        return
    if damage_checkpoint is not None:
        from services.combat_spell_damage_choice_service import damage_trigger
        incoming = damage_trigger(target, caster_id=caster_id, caster_name=caster_name,
            attack_roll=attack_roll, spell=spell, checkpoint=damage_checkpoint,
            spell_name=spell_name, sequence=(context.get('pending') or context).get('ray_sequence'))
    elif missile:
        incoming = magic_missile_trigger(SimpleNamespace(id=caster_id, name=caster_name), target, spell_name=spell_name)
    elif not choosing_target and not initial_save and not temporary_hp_choice and not acid_after_damage and not area_after_damage and not save_after_damage:
        from services.combat_spell_roll_service import spell_attack_is_ranged
        incoming = capture_incoming_hit(target, attacker_id=caster_id, attacker_name=caster_name,
            attack_roll=attack_roll, damage=0, damage_type=None, is_ranged=spell_attack_is_ranged(spell))
    else:
        incoming = {}
    incoming.update(resolution_stage='before_damage' if damage_checkpoint is not None else 'before_hit_confirmation',
        ready_spell_hit_owner_id=str(caster_id),
        movement_owner_id=str(ready_action.get('_movement_owner_id') or target_id))
    seq = (context.get('pending') or context).get('ray_sequence')
    if seq:
        incoming['ray_progress'] = {'current': seq['index'] + 1, 'total': len(seq['targets'])}
    prompt = after_prompt or await offer_incoming_reaction(db, session, combat, target, incoming)
    if not prompt:
        if damage_checkpoint is not None:
            from services.combat_parry_service import automatic_parry
            automatic = automatic_parry(session, combat, target, incoming)
            if automatic:
                damage_checkpoint.update(resolved=True, incoming=deepcopy(incoming),
                    reaction_type='parry', reaction_effect={'hit_blocked': False, **automatic})
        return
    if temporary_hp_choice:
        from services.combat_temporary_hp_choice_service import KEY
        prompt = {**prompt, 'movement_owner_id': incoming['movement_owner_id']}
        target_state = get_turn_state(combat, target.id)
        target_state[KEY] = deepcopy(prompt)
        save_turn_state(combat, target.id, target_state)
    # The energy has been released: an instantaneous spell no longer needs
    # the Ready hold while its targets resolve defensive choices.
    actor_state = None
    if not spell.get('concentration'):
        from services.combat_ready_spell_concentration_service import clear_ready_spell_concentration_hold, ready_spell_concentration_matches
        if engine == 'character':
            actor = await db.get(Character, caster_id)
            actor_state = clear_ready_spell_concentration_hold(actor, ready_action)
        else:
            # Keep the caller's active enemy reference in sync as well as JSON.
            enemies = list((session.game_state or {}).get('enemies') or [])
            actor = next((e for e in enemies if str(e.get('id')) == str(caster_id)), None)
            if actor and ready_spell_concentration_matches(ready_action, actor.get('concentration')):
                from services.concentration_identity_service import end_concentration_identity
                end_concentration_identity(actor)
                session.game_state = {**(session.game_state or {}), 'enemies': enemies}
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(session, 'game_state')
                actor_state = {'target_id': str(caster_id), 'concentration': None}
    from services.combat_ray_spell_service import ray_target_results
    seq = (context.get('pending') or context).get('ray_sequence')
    from services.combat_ray_concentration_service import visible_ray_results
    completed = visible_ray_results(seq, (context.get('pending') or context).get('ray_damage'), attack_roll) if seq else []
    damage = sum(r['damage'] for r in completed)
    targets = ray_target_results(completed)
    latest_target = completed[-1].get('target_state') if completed else None
    acid_pending = context.get('pending') or context
    acid = bool(acid_pending.get('acid_sequence'))
    darts = bool(acid_pending.get('missile_sequence'))
    single = bool(acid_pending.get('single_attack'))
    if area:
        from services.combat_area_spell_service import area_results, public_area_objects
        targets = area_results(acid_pending)
        objects = public_area_objects(acid_pending)
        damage = sum(row.get('damage', 0) for row in [*targets, *objects])
        latest_target = next((row for row in targets if row['target_id'] == target_id), None)
    elif acid:
        from services.combat_acid_splash_service import acid_results
        targets = acid_results(acid_pending)
        damage = sum(row.get('damage', 0) for row in targets)
        latest_target = targets[-1] if targets else None
    elif darts:
        from services.combat_magic_missile_service import missile_results
        targets = missile_results(acid_pending)
        damage = sum(row.get('damage', 0) for row in targets)
        latest_target = next((row for row in targets if row['target_id'] == target_id), None)
    if single:
        application = (acid_pending.get('single_damage') or {}).get('application') or {}
        latest_target = deepcopy(application.get('target_state'))
        damage = (latest_target or {}).get('damage', 0)
    progress = f"第{seq['index'] + 1}/{len(seq['targets'])}束射线，" if seq else ''
    aftermath = bool(after_prompt and after_prompt.get('ray_wait_kind') == 'after_damage')
    from services.combat_control_damage_choice_service import KIND as CONTROL_DAMAGE_SAVE
    control_save = bool(aftermath and (after_prompt.get('continuation') or {}).get('kind') == CONTROL_DAMAGE_SAVE)
    decision = ('吟游激励' if after_prompt.get('trigger') == 'spell_save' else '法术豁免不屈') if initial_save else '伤后反应' if aftermath else '专注不屈' if after_prompt else '伤害减免' if damage_checkpoint is not None else '护盾术'
    if choosing_target:
        decision = '下一束目标'
    elif shared_choice:
        decision = '共享伤害切割之语'
    elif temporary_hp_choice:
        decision = '临时生命池'
    elif area_push:
        decision = '区域推离后续'
    state = save_ready_spell_hit_frame(combat, caster_id=caster_id, target_id=target_id,
        ready_action=ready_action, spell=spell, context=context, pending_reaction_id=prompt['pending_reaction_id'],
        engine=engine, initial_save=initial_save, temporary_hp_choice=temporary_hp_choice, damage=damage,
        spell_name=spell_name)
    from services.combat_move_continuation_service import public_move_state
    raise ReadySpellHitPending({'type': 'ready_action', 'action_type': 'spell', 'applied': True,
        'trigger': ready_action['trigger'], 'condition_text': ready_action.get('condition_text'),
        'actor_id': str(caster_id), 'actor_name': caster_name, 'actor_is_enemy': engine == 'enemy',
        **({'actor_state': actor_state, 'concentration_ended': True} if actor_state else {}),
        'target_id': str(target_id), 'target_name': (latest_target or {}).get('target_name', target.name) if choosing_target else target.name, 'spell_name': spell_name,
        'spell_level': ready_action.get('spell_level', 0), 'attack_result': deepcopy(attack_roll),
        'damage': damage, 'heal': 0, 'awaiting_damage': True, 'pending_defense': not control_save,
        'pending_concentration': (bool((after_prompt.get('continuation') or {}).get('hazard_concentration')) if area_push
            else bool(after_prompt) and not initial_save and not temporary_hp_choice and not aftermath and not choosing_target and not shared_choice), 'pending_after_damage': aftermath,
        'pending_save': initial_save or control_save or temporary_hp_choice or area_push and prompt.get('trigger') in {'failed_saving_throw', 'spell_save', 'reaction_saving_throw'},
        **({'pending_movement': True} if area_push else {}),
        **({'dice_detail': {'rays': completed}, 'target_results': targets,
            'target_state': latest_target,
            'target_new_hp': (latest_target or {}).get('new_hp')} if seq else {}),
        **({'target_results': targets, 'object_results': objects, 'target_state': latest_target,
            'target_new_hp': (latest_target or {}).get('new_hp'),
            'dice_detail': {**deepcopy((acid_pending.get('area_sequence') or {}).get('shared_damage', {}).get('dice') or {}),
                'target_results': targets, 'object_results': objects}} if area else {}),
        **({'target_results': targets, 'target_state': latest_target,
            'target_new_hp': (latest_target or {}).get('new_hp'),
            'dice_detail': {**deepcopy(acid_pending['acid_sequence']['shared_damage']['dice']),
                'target_results': targets}} if acid else {}),
        **({'target_results': targets, 'target_state': latest_target,
            'target_new_hp': (latest_target or {}).get('new_hp'),
            'dice_detail': {**deepcopy((acid_pending['missile_sequence'].get('shared_damage') or {}).get('dice') or {}),
                'target_results': targets}} if darts else {}),
        **({'target_state': latest_target, 'target_new_hp': (latest_target or {}).get('new_hp'),
            'dice_detail': deepcopy(application.get('dice_detail') or {})} if single else {}),
        'reaction_prompt': prompt, 'turn_state': public_move_state(state),
        'narration': f'{caster_name}释放准备法术{spell_name}，{progress}等待{prompt.get("reactor_name") or target.name}选择{decision}。'})


async def resolve_ready_spell_hit(db, *, session, combat, character, req, paid_defense=None):
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    ts = get_turn_state(combat, character.id)
    incoming, _ = require_reaction_trigger(combat, character.id, req, ts)
    caster_id = incoming.get('ready_spell_hit_owner_id')
    caster_ts = get_turn_state(combat, caster_id)
    frame = deepcopy(caster_ts.get(FRAME) or {})
    owner_id = incoming.get('movement_owner_id') or str(character.id)
    depth = (frame.get('ready_action') or {}).get('_movement_depth', 0)
    parent = movement_frame(combat, owner_id, depth) or {}
    entries = parent.get('ready_actions') or []
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('target_id') != str(character.id) or req.pending_spell_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or parent.get('phase') != 'ready' or not entries
            or entries[-1].get('actor_id') != caster_id or entries[-1].get('target_id') != str(character.id)
            or not entries[-1].get('pending_defense')):
        raise HTTPException(409, '准备法术或原移动已经改变，请刷新。')
    damage_choice = incoming.get('resolution_stage') == 'before_damage'
    if not damage_choice and req.reaction_type not in {'shield', 'decline'}:
        raise HTTPException(409, '请先完成准备法术的护盾术选择。')
    context = frame['context']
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
        from services.ready_spell_defense_counterspell_service import movement_identity
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            response, event = await stage_parent(db, session, combat, character, req, incoming, parent_context={
                'parent_kind': 'ready_hit', 'parent_id': caster_id, 'parent_frame': frame,
                'movement_owner_id': owner_id, 'movement_depth': depth, 'movement_parent': movement_identity(parent)})
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        from api.combat._shared import _broadcast_combat
        await _broadcast_combat(session, combat, event, db=db)
        return response
    effect = absent or {'hit_blocked': False}
    if absent and incoming.get('trigger') == 'magic_missile' and (context.get('pending') or context).get('missile_sequence'):
        from services.combat_banishment_service import is_banished
        from services.combat_incoming_attack_service import incoming_damage_source
        source = await incoming_damage_source(db, session, caster_id)
        if source is not None and not is_banished(source):
            effect = {**(paid_defense or {}).get('effect', {}), **effect, 'cancelled_action': 'magic_missile'}
    if paid_defense and not absent:
        from services.combat_spell_hit_reaction_service import apply_paid_spell_defense
        effect = apply_paid_spell_defense(character, combat, context.get('pending') or context, incoming, req, paid_defense)
    elif damage_choice and not absent:
        from services.combat_spell_damage_choice_service import choose_spell_damage_reaction
        effect = choose_spell_damage_reaction(character=character, combat=combat, state=ts,
            incoming=incoming, req=req, session=session, checkpoint=(context.get('pending') or context)[
                'area_damage' if 'area_sequence' in (context.get('pending') or context) else
                'single_damage' if 'single_attack' in (context.get('pending') or context) else
                'missile_damage' if 'missile_sequence' in (context.get('pending') or context) else
                'acid_damage' if 'acid_sequence' in (context.get('pending') or context) else
                'ready_damage' if 'ready_damage' in (context.get('pending') or context) else 'ray_damage'])
    ts.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, ts)
    caster_ts = get_turn_state(combat, caster_id)
    caster_ts.pop(FRAME, None)
    save_turn_state(combat, caster_id, caster_ts)
    return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect=effect, frame=frame, context=context, caster_id=caster_id)


async def continue_ready_spell_choice(db, *, session, combat, character, req, effect, frame, context, caster_id):
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    enemy_defense = effect.get('source') == ENEMY_SHIELD_SOURCE
    owner_id = str(frame['ready_action'].get('_movement_owner_id') or (frame['target_id'] if enemy_defense else character.id))
    depth = frame['ready_action'].get('_movement_depth', 0)
    if enemy_defense and effect.get('type') == 'shield':
        apply_enemy_ready_spell_hit(context['pending'], effect)
    roll = (context.get('pending') or context).get('attack_roll') or (context.get('completed_ready_result') or {}).get('attack_result')
    ready, spell = frame['ready_action'], frame['spell']
    seq = (context.get('pending') or context).get('ray_sequence')
    if not seq:
        from services.combat_reaction_command_service import reaction_command_payload
        receipts = context.setdefault('ready_receipts', [])
        if not any(item['key'] == f'reaction:{req.pending_reaction_id}' for item in receipts):
            receipts.append({'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
                'payload': reaction_command_payload(req)})
    if seq:
        from services.combat_reaction_command_service import reaction_command_payload
        from services.combat_ray_spell_service import remember_ray_choice
        remember_ray_choice(seq, {'key': f'reaction:{req.pending_reaction_id}',
            'actor_id': str(character.id), 'payload': reaction_command_payload(req)})
    try:
        ready_result = await _resume_ready_hit(db, session=session, combat=combat, character=character,
            req=req, effect=effect, frame=frame, context=context, caster_id=caster_id)
        if ready_result.get('awaiting_damage'):
            raise ReadySpellHitPending(ready_result)
        ready_result.update(awaiting_damage=False, pending_defense=False, pending_concentration=False, pending_after_damage=False)
        ready_result['turn_state']['ready_action_resolved']['awaiting_damage'] = False
        save_turn_state(combat, caster_id, ready_result['turn_state'])
    except ReadySpellHitPending as waiting:
        ready_result = waiting.result
    parent = movement_frame(combat, owner_id, depth)
    parent['ready_actions'][-1] = deepcopy(ready_result)
    if (effect.get('initial_spell_save') or seq or effect.get('cancelled_action') in {'spell_hit', 'magic_missile'}
            or enemy_defense and effect.get('cancelled')):
        from services.combat_banishment_service import is_banished
        from services.combat_movement_actor_service import load_movement_actor
        mover = await load_movement_actor(db, session, owner_id)
        if is_banished(mover) and owner_id not in (combat.entity_positions or {}):
            # The move validated its origin before resolving this child. Keep
            # that original square for receipts, but allow its own removal.
            parent['banished_during_ready'] = True
    save_movement_frame(combat, owner_id, parent)
    response = {'action': 'spell', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'pending_defense': ready_result['pending_defense'],
        'pending_concentration': ready_result.get('pending_concentration', False),
        'pending_after_damage': ready_result.get('pending_after_damage', False),
        **({'pending_counterspell': bool(ready_result.get('pending_counterspell'))}
            if enemy_defense or ready_result.get('pending_counterspell') else {}),
        'pending_save': ready_result.get('awaiting_damage', False), 'reaction_prompt': ready_result.get('reaction_prompt'),
        'reaction_effect': {**effect, 'class_resources': dict(character.class_resources or {})},
        'remaining_slots': dict(character.spell_slots or {}), 'class_resources': dict(character.class_resources or {}),
        'damage': ready_result['damage'], 'target_state': ready_result.get('target_state'),
        'target_new_hp': ready_result.get('target_new_hp') if enemy_defense or effect.get('ray_target_choice') else character.hp_current,
        'target_results': ready_result.get('target_results') or [],
        'narration': ready_result['narration'],
        'dice_result': {'type': 'ready_action', 'actor_id': caster_id, 'attack': deepcopy(roll),
            'dice': ready_result.get('dice_detail'), 'spell': {'name': ready['spell_name']},
            'damage': ready_result['damage'], 'reaction_effect': effect}}
    from services.combat_ray_concentration_service import concentration_response
    concentration_response(response, effect)
    if seq:
        # Movement parents refresh their own receipts after this function returns.
        # Refresh the spell part too, so an earlier Shield receipt cannot revive
        # a stale partial HP/damage result when its parent has finished.
        from services.combat_command_service import combat_receipt, remember_combat_response
        area_spell_id = ((parent.get('pending') or {}).get('pending_spell_id')
            if parent.get('kind') == 'area_push' else None)
        for receipt in seq['reactions'][:-1]:
            record = combat_receipt(session, receipt['key'])
            if record and record.response:
                if area_spell_id and record.response.get('pending_spell_id') == area_spell_id:
                    # The area parent refreshes its aggregate reply and embedded Ready results.
                    continue
                previous = deepcopy(record.response)
                for key in ('damage', 'target_state', 'target_new_hp', 'target_results', 'pending_defense', 'pending_concentration', 'pending_after_damage', 'narration'):
                    previous[key] = deepcopy(response[key])
                previous['dice_result']['dice'] = deepcopy(response['dice_result']['dice'])
                previous['dice_result']['damage'] = response['damage']
                reactor = await db.get(Character, receipt['actor_id'])
                previous['remaining_slots'] = dict(reactor.spell_slots or {})
                previous['class_resources'] = dict(reactor.class_resources or {})
                previous['reaction_effect'] = {**(previous.get('reaction_effect') or {}),
                    'class_resources': dict(reactor.class_resources or {})}
                remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
                    actor_id=receipt['actor_id'], payload=receipt['payload'], response=previous,
                    follow_spell_receipt=record.follow_spell_receipt)
    if seq:
        from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
        await refresh_ray_aftermath_receipts(db, session, combat, seq, response)
    else:
        from services.combat_banishment_return_ready_spell_service import sync_ready_return_receipts
        await sync_ready_return_receipts(db, session, combat, {**frame, 'context': context}, ready_result)
        from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
        await refresh_ray_aftermath_receipts(db, session, combat, context, response)
    return response


async def _resume_ready_hit(db, *, session, combat, character, req, effect, frame, context, caster_id):
    ready, spell = frame['ready_action'], frame['spell']
    if context.get('completed_ready_result'):
        from services.combat_ready_spell_damage_service import advance_ready_damage
        return await advance_ready_damage(db, session, combat, ready, spell, context)
    enemies = list((session.game_state or {}).get('enemies') or [])
    from services.combat_ready_action_service import finish_character_ready_spell, finish_enemy_ready_spell
    if frame['engine'] == 'character':
        enemy_defense = effect.get('source') == ENEMY_SHIELD_SOURCE
        from services.combat_spell_confirm_service import confirm_pending_spell
        caster = await db.get(Character, caster_id)
        if not caster or str(caster.session_id) != str(session.id):
            raise HTTPException(409, '原准备法术的施法者已离场，请刷新。')
        pending = context['pending']
        if pending.get('area_sequence') or pending.get('acid_sequence') or pending.get('missile_sequence') or pending.get('single_attack'):
            # Saved return frames can carry the earlier DEX/CON receipts only
            # inside pending. Do not replace those references with an empty list.
            context['ready_receipts'] = acid_ready_receipts(context)
        pending['ready_receipts'] = deepcopy(context.get('ready_receipts', []))
        pending['hit_resolution'] = context['cast_state']
        cancelled_action = effect.get('cancelled_action')
        if cancelled_action == 'spell_hit' or (enemy_defense and effect.get('cancelled')
                and cancelled_action not in {'ray_spell', 'area_spell_target', 'acid_spell_target', 'magic_missile'}):
            from services.combat_spell_hit_reaction_service import _cancel_spell
            result = _cancel_spell(combat, caster_id, pending, caster=caster)
            if enemy_defense:
                if sequence := pending.get('ray_sequence'):
                    from services.combat_ray_spell_service import retain_cancelled_ready_ray_results
                    retain_cancelled_ready_ray_results(result, sequence)
                from services.enemy_spell_shield_counterspell_service import attach_settled_absorptions, attach_settled_shields
                attach_settled_shields(result, pending)
                attach_settled_absorptions(result, pending)
        else:
            result = await confirm_pending_spell(db, session_id=str(session.id), combat_obj=combat,
                caster=caster, caster_entity_id=caster_id, pending=pending, spell=spell,
                state=session.game_state or {}, enemies=enemies, damage_values=None, session=session)
        if (req is not None and not enemy_defense and not effect.get('area_push_child')
                and not effect.get('ray_target_choice') and not effect.get('area_shared_damage')):
            refresh_defender(result, character, req, effect)
        ready_result = finish_character_ready_spell(db=db, session=session, combat=combat, actor=caster,
            actor_id=caster_id, moving_id=ready['target_id'], ready_action=ready, spell=spell,
            result=result, turn_state=get_turn_state(combat, caster_id), enemies=enemies)
    else:
        from services.combat_ai_spell_service import resolve_ai_spell_action
        from services.character_roster import CharacterRoster
        from services.combat_ready_action_service import _character_ai_spell_snapshot
        caster = next((enemy for enemy in enemies if str(enemy.get('id')) == caster_id), None)
        if not caster:
            raise HTTPException(409, '原准备法术的施法者已离场，请刷新。')
        area_push = effect.get('area_push_child')
        target_character = character
        if area_push:
            target_character = await db.get(Character, ready['target_id'])
            if target_character is None or str(target_character.session_id) != str(session.id):
                raise HTTPException(409, '原准备法术的触发移动者已离场，请刷新。')
        result = await resolve_ai_spell_action(db, session=session, actor_name=caster['name'], is_enemy=True,
            caster=caster, actor_derived={}, decided_target_id=str(target_character.id), decided_reason='', decision={},
            state=session.game_state or {}, enemies=enemies, enemies_alive=[],
            all_characters=[_character_ai_spell_snapshot(c) for c in await CharacterRoster(db, session).party()],
            combat=combat, ready_cast=ready,
            **({'resume_save': context} if frame.get('initial_save') else {'resume_hit': context}))
        if req is not None and not area_push and not effect.get('area_shared_damage'):
            refresh_defender(result, character, req, effect)
        ready_result = finish_enemy_ready_spell(db=db, session=session, combat=combat, actor_id=caster_id,
            moving_id=str(target_character.id), ready_action=ready, spell=spell, enemy_actor=caster,
            target_character=target_character, resolution=result, turn_state=get_turn_state(combat, caster_id))
        from sqlalchemy.orm.attributes import flag_modified
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    from services.combat_ready_spell_damage_service import settle_ready_damage
    return await settle_ready_damage(db, session=session, combat=combat, ready=ready, spell=spell,
        result=ready_result, context={'ready_receipts': context.get('ready_receipts', [])},
        contact=getattr(result, 'ready_contact', None))


def refresh_defender(result, character, req, effect):
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    targets = getattr(result, 'aoe_results', []) or getattr(result, 'target_results', []) or []
    if len(targets) > 1:
        # Multi-target effects already contain each final state. Do not relabel
        # the trigger target with the last defender who answered.
        result.target_results = deepcopy(targets)
        return
    result.target_state = {**(result.target_state or {}), **build_character_target_state(character),
        'entity_id': str(character.id), 'target_name': character.name,
        'spell_slots': dict(character.spell_slots or {}), 'class_resources': dict(character.class_resources or {}),
        'condition_durations': dict(character.condition_durations or {}),
        'temporary_hp': get_temporary_hp(character), 'wild_shape_hp': get_wild_shape_hp(character)}
    result.target_new_hp = character.hp_current
    summary = (result.dice_detail or {}).get('mechanical_summary', '')
    if effect.get('initial_spell_save'):
        summary = f'{character.name}完成准备法术豁免选择。' + summary
    elif effect.get('temporary_hp_choice'):
        summary = f'{character.name}选择' + ('替换临时生命池。' if effect['temporary_hp_choice'] == 'replace' else '保留原有临时生命及来源效果。') + summary
    elif effect.get('cancelled_action') == 'spell_hit':
        summary = '参与者已离场，结束本次法术；保留原骰及已付资源，不消耗护盾术。'
    elif effect.get('cancelled_action') == 'ray_spell':
        summary = '参与者已离场，结束本束射线；已付法术位和此前伤害保留。' + summary
    elif effect.get('concentration_check'):
        label = '放弃不屈，采用原专注豁免结果' if req.reaction_type == 'decline' else '使用不屈重掷专注豁免'
        summary = f'{character.name}{label}。' + summary
    elif req.reaction_type == 'hellish_rebuke':
        summary = f'{character.name}施放地狱斥责。' + summary
    elif effect.get('counterspelled'):
        from services.combat_spell_damage_choice_service import reaction_label
        summary = f'{character.name}{reaction_label(req.reaction_type)}但被反制。' + summary
    elif req.reaction_type != 'shield':
        from services.combat_spell_damage_choice_service import reaction_label
        summary = f'{character.name}{reaction_label(req.reaction_type)}。' + summary
    elif not effect.get('spell_blocked'):
        summary = f'{character.name}施放护盾术，' + ('挡下这次法术攻击。' if effect['hit_blocked'] else '原法术攻击仍命中。') + summary
    result.dice_detail = {**(result.dice_detail or {}), 'mechanical_summary': summary,
        'reaction_type': req.reaction_type, 'reaction_effect': deepcopy(effect)}
