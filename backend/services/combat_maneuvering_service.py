"""A weapon hit grants one owner-bound, persistent reaction movement choice."""
from copy import deepcopy
from contextlib import nullcontext

from fastapi import HTTPException

from models import Character, GameLog
from services.character_roster import CharacterRoster
from services.character_control_service import character_operator
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_rally_service import can_perceive_rally
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_movement_service import plan_reaction_movement, execute_reaction_movement
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import commit_revisioned, combat_revision_after_commit
from services.weapon_bond_service import plane_of

KEY = 'pending_maneuver_move'


async def movement_beneficiaries(db, *, session, combat, character):
    """Friendly party creatures, including self; the 2014 text does not say 'other'."""
    from services.combat_banishment_service import is_banished
    identities = {str(entry['character_id']) for entry in combat.turn_order or []}
    return [ally for ally in await CharacterRoster(db, session).party()
        if str(ally.id) in identities and not is_banished(ally) and can_take_reaction(ally) and ally.hp_current > 0
        and not get_turn_state(combat, ally.id).get('reaction_used')
        and plane_of(ally, session) == plane_of(character, session)
        and can_perceive_rally(character, ally, combat)
        and await character_operator(db, session, ally) is not None]


async def choose_maneuvering_attack(db, *, session, combat, character, pending, target_id):
    from services.battle_master_service import known_maneuvers
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    if ('maneuvering' not in known_maneuvers(character) or pending.get('maneuver') or not pending.get('hit')
            or (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0):
        raise HTTPException(400, '本次攻击不能使用机动攻击。')
    allies = await movement_beneficiaries(db, session=session, combat=combat, character=character)
    ally = next((entry for entry in allies if str(entry.id) == str(target_id)), None)
    if not ally:
        raise HTTPException(409, '受益角色已无法看见或听见你，或已无法使用反应。')
    pending['maneuver'] = {**spend_declared_maneuver(character, 'maneuvering'),
        'source_id': str(character.id), 'beneficiary_id': str(ally.id), 'beneficiary_name': ally.name}


async def offer_maneuver_movement(db, *, session, combat, character, pending):
    maneuver = pending.get('maneuver') or {}
    if maneuver.get('name') != 'maneuvering':
        return None
    ally = await db.get(Character, maneuver['beneficiary_id'])
    from services.combat_banishment_service import is_banished
    # A self/friendly hit can incapacitate the beneficiary. The damage and die
    # remain settled; an impossible movement must never hold the combat open.
    if not ally or is_banished(ally) or not can_take_reaction(ally) or ally.hp_current <= 0 or get_turn_state(combat, ally.id).get('reaction_used'):
        return None
    plan = await plan_reaction_movement(db, session=session, combat=combat, actor=ally, path=[])
    from services.battle_master_service import known_maneuvers
    evasive_available = 'evasive' in known_maneuvers(ally) and (ally.class_resources or {}).get('superiority_dice_remaining', 0) > 0
    prompt = {'trigger': 'maneuver_movement', 'resolution_stage': 'after_attack_damage', 'can_react': True,
        'pending_reaction_id': f"maneuver_move_{pending['pending_attack_id']}", 'combat_id': str(combat.id),
        'reactor_character_id': str(ally.id), 'reactor_name': ally.name, 'source_id': str(character.id),
        'target_id': pending['target_id'], 'pending_attack_id': pending['pending_attack_id'],
        'session_id': str(session.id), 'turn_token': turn_token(combat), 'budget_ft': plan['budget_ft'], 'from': plan['from'],
        'evasive_footwork_available': evasive_available,
        'context': f"{character.name}的机动攻击已结算伤害。{ally.name}可消耗反应移动至多半速；不引发{pending['target_name']}的借机攻击，其他敌人的借机攻击及危险地形照常生效。",
        'options': [{'type': 'maneuver_move', 'label': '选择移动路线', 'character_id': str(ally.id),
            'target_id': pending['target_id'], 'cost': '消耗反应；不占普通移动额度'}]}
    origin = pending.get('attack_origin') or {}
    if origin.get('kind') == 'ai_attack':
        prompt['ai_attack_followup'] = True
    if origin.get('kind') == 'movement_attack':
        prompt.update(movement_owner_id=origin['movement_owner_id'], movement_depth=origin['movement_depth'])
    state = get_turn_state(combat, ally.id)
    state[KEY] = prompt
    save_turn_state(combat, ally.id, state)
    return prompt


def require_movement_choice(combat, character, req):
    prompt = get_turn_state(combat, character.id).get(KEY) or {}
    if (not prompt or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or prompt.get('turn_token') != turn_token(combat)
            or req.pending_spell_id or req.reaction_type not in {'maneuver_move', 'decline'}
            or req.target_id not in {None, prompt.get('target_id')}):
        raise HTTPException(409, '移动选择已改变，请刷新战斗状态。')
    return deepcopy(prompt)


async def preview_maneuver_movement(db, *, session, combat, character, req):
    require_movement_choice(combat, character, req)
    from services.combat_banishment_service import is_banished
    if is_banished(character):
        raise HTTPException(409, '受益角色已离场，请结束本次机动移动。')
    if req.reaction_type != 'maneuver_move':
        raise HTTPException(400, '请选择需要检查的路线。')
    return await plan_reaction_movement(db, session=session, combat=combat, actor=character,
        path=[point.model_dump() for point in req.maneuver_move_path], stand_up=bool(req.maneuver_stand_up),
        evasive_footwork=bool(req.evasive_footwork))


async def resolve_maneuver_movement(db, *, session, combat, character, req):
    from services.state_revision_service import atomic_combat_batch
    prompt = require_movement_choice(combat, character, req)
    from services.combat_banishment_service import is_banished
    absent = is_banished(character)
    if absent:
        from services.combat_movement_followup_absence_service import cancelled_effect
        prompt.update(cancelled_effect('maneuvering'))
    source = {'kind': 'maneuver', 'request': req.model_dump(), 'prompt': deepcopy(prompt)}
    linked = prompt.get('movement_owner_id') is not None
    if linked:
        from services.combat_movement_frame_service import movement_frame
        if not movement_frame(combat, prompt['movement_owner_id'], prompt['movement_depth']):
            raise HTTPException(409, '机动攻击所属的移动已经失效，请刷新。')
        source.update(kind='movement_hit', parent_owner_id=prompt['movement_owner_id'],
            parent_depth=prompt['movement_depth'], depth=prompt['movement_depth'] + 1)
    with nullcontext() if linked else atomic_combat_batch(db):
        movement = None
        if req.reaction_type == 'maneuver_move' and not absent:
            movement = await execute_reaction_movement(db, session=session, combat=combat, actor=character,
                path=[point.model_dump() for point in req.maneuver_move_path],
                protected_target_id=prompt['target_id'], stand_up=bool(req.maneuver_stand_up),
                evasive_footwork=bool(req.evasive_footwork),
                source=source)
        result = await finish_maneuver_movement(db, session=session, combat=combat,
            character=character, req=req, prompt=prompt, movement=movement)
    if not linked:
        await publish_maneuver_movement(db, session, combat, character, result)
    return result


async def publish_maneuver_movement(db, session, combat, character, result):
    await commit_revisioned(db, session, session_changed=bool(result['combat_over']), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction_movement', actor_id=str(character.id),
        actor_name=character.name, narration=result['narration'], dice_result=result['dice_result'],
        reaction_prompt=result.get('reaction_prompt'), combat_over=result['combat_over'], outcome=result['outcome']), db=db)


async def finish_maneuver_movement(db, *, session, combat, character, req, prompt, movement):
    previous = combat_receipt(session, f'reaction:{req.pending_reaction_id}')
    previous = deepcopy(previous.response) if previous and previous.response else {}
    state = get_turn_state(combat, character.id)
    state.pop(KEY, None)
    save_turn_state(combat, character.id, state)
    pending = bool((movement or {}).get('pending_movement'))
    linked = prompt.get('movement_owner_id') is not None
    if movement:
        # Executor state contains the still-open private trigger. Only the
        # command's final top-level turn_state may expose an owner's prompts.
        movement.pop('turn_state', None)
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    combat_over, outcome = (False, None) if pending or linked or prompt.get('ai_attack_followup') else await check_and_cleanup_combat_outcome(
        db, session=session, session_id=session.id, enemies=list((session.game_state or {}).get('enemies') or []),
        check_combat_over=CombatService().check_combat_over)
    if combat_over:
        # A readied attack/hazard can end combat while the original attacker was
        # waiting to choose Divine Smite. Never resurrect that obsolete prompt.
        for identity, saved in list((combat.turn_states or {}).items()):
            if isinstance(saved, dict) and saved.get('pending_smite'):
                saved = {**saved}
                saved.pop('pending_smite')
                save_turn_state(combat, identity, saved)
    state = get_turn_state(combat, character.id)
    if movement and combat_over:
        from services.combat_temporary_hp_service import build_character_target_state
        movement['actor_state'] = {**build_character_target_state(character),
            'position': (combat.entity_positions or {}).get(str(character.id))}
    narration = f'{character.name}放弃机动攻击的移动，保留反应。' if movement is None else (
        f"{character.name}使用机动攻击的反应移动了{movement['distance_ft']}尺。"
        + ('途中触发效果，移动已停止。' if movement['stop_reason'] else ''))
    if prompt.get('cancelled'):
        narration = prompt['narration']
    if pending:
        narration = f"{character.name}已移动{movement['distance_ft']}尺，等待途中效果结算后继续。"
    from services.combat_move_continuation_service import public_move_state
    state = public_move_state(state)
    result = {'action': 'reaction_movement', 'reaction_type': req.reaction_type, 'reaction_resolved': not pending, 'pending_movement': pending,
        'pending_save': ((movement or {}).get('reaction_prompt') or {}).get('trigger') in {'failed_saving_throw', 'reaction_saving_throw'},
        'pending_reaction_id': req.pending_reaction_id, 'reaction_prompt': (movement or {}).get('reaction_prompt'),
        'actor_id': str(character.id), 'combat_id': str(combat.id),
        'combat_revision': combat_revision_after_commit(db, session), 'combat_over': combat_over, 'outcome': outcome,
        'turn_state': state, 'narration': narration, 'reaction_effect': movement,
        'actor_state': (movement or {}).get('actor_state'), 'target_results': (movement or {}).get('target_results', []),
        'entity_positions': deepcopy(combat.entity_positions),
        'dice_result': {'type': 'maneuver_movement', 'declined': movement is None, 'movement': movement}}
    fall_prompt = result['reaction_prompt'] or {}
    if fall_prompt.get('reaction_move_fall') or fall_prompt.get('reaction_move_feather_fall_counterspell'):
        countering = bool(fall_prompt.get('reaction_move_feather_fall_counterspell'))
        result.update(pending_damage=True, pending_defense=True, pending_counterspell=countering)
    if prompt.get('cancelled'):
        result.update(cancelled=True, cancellation_reason='participant_absent')
        result['dice_result'].update(cancelled=True, cancellation_reason='participant_absent')
    key = f"damage:{prompt['pending_attack_id']}"
    if linked:
        from services.combat_movement_maneuvering_service import attach_maneuver_movement
        attach_maneuver_movement(combat, prompt, result)
    original = None if linked else combat_receipt(session, key)
    if original and original.response is not None:
        origin_state = get_turn_state(combat, prompt['source_id'])
        response = {**original.response, 'pending_movement': pending, 'reaction_prompt': result['reaction_prompt'],
            'pending_save': result['pending_save'],
            'turn_state': public_move_state(origin_state), 'combat_over': combat_over, 'outcome': outcome,
            'can_smite': bool(origin_state.get('pending_smite') and not combat_over and not pending),
            'combat_revision': result['combat_revision']}
        if 'pending_counterspell' in result or (original.response.get('reaction_prompt') or {}).get('reaction_move_feather_fall_counterspell'):
            response.update(pending_counterspell=bool(result.get('pending_counterspell')),
                pending_damage=bool(result.get('pending_damage')), pending_defense=bool(result.get('pending_defense')))
        if prompt.get('ai_attack_followup'):
            from services.combat_ai_maneuvering_service import update_ai_maneuver_receipt
            await update_ai_maneuver_receipt(db, session=session, combat=combat,
                prompt=prompt, result=result, response=response)
        if response.get('return_attack'):
            from api.combat._shared import _build_combat_snapshot
            from services.combat_banishment_return_attack_service import refresh_attack_return_state
            response.update(entity_positions=deepcopy(combat.entity_positions), combat=None if combat_over else
                await _build_combat_snapshot(db, session, combat, viewer_character_id=prompt['source_id']))
            await refresh_attack_return_state(db, session, combat, response, prompt['source_id'])
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=prompt['source_id'],
            payload={'pending_attack_id': prompt['pending_attack_id']}, response=response)
        if response.get('return_attack'):
            from services.combat_banishment_return_command_service import refresh_return_command_receipts
            await refresh_return_command_receipts(db, session, combat,
                response['banishment_return']['command_id'], response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    from services.combat_banishment_return_move_service import ordinary_return_due
    returning = not linked and ordinary_return_due(combat)
    if not pending and not returning:
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
    if returning:
        from services.combat_banishment_return_reaction_move_service import begin_reaction_move_return
        if previous.get('return_reaction_movement'):
            result['banishment_return'] = deepcopy(previous['banishment_return'])
        return await begin_reaction_move_return(db, session, combat, character, req, prompt, result)
    if previous.get('return_reaction_movement'):
        from services.combat_banishment_return_reaction_move_service import finish_reaction_return_result
        return await finish_reaction_return_result(db, session, combat, character, req, prompt, result, previous)
    return result
