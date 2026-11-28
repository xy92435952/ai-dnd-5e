"""Commander's Strike: one forgone attack and a companion-owned reaction chain."""
from copy import deepcopy
from contextlib import nullcontext
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState, GameLog
from services.character_roster import CharacterRoster
from services.character_control_service import character_operator
from services.combat_action_rules_service import can_take_reaction
from services.combat_attack_maneuver_service import spend_declared_maneuver
from services.combat_attack_roll_service import CombatAttackRollError, validate_attack_turn_state
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_direct_attack_service import finish_confirmed_direct_attack, prepare_direct_attack
from services.combat_maneuver_service import CombatManeuverError, ManeuverResolution
from services.combat_rally_service import can_perceive_rally
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_service import CombatService
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived
from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned
from services.weapon_bond_service import plane_of

PROMPT = 'pending_commanders_attack'
FRAME = 'pending_commanders_resolution'


def public_state(state):
    from services.combat_move_continuation_service import public_move_state
    return public_move_state(state)


class CommandersProtectionPending(Exception):
    def __init__(self, prompt):
        self.prompt = prompt
        super().__init__('Commanded attack awaits Protection')


async def _before_commanded_attack(db, session, combat, actor, target, frame, req):
    if target.is_enemy:
        return None
    from services.combat_protection_service import offer_protection
    character = await db.get(Character, target.id)
    context = frame.setdefault('protection', {'parent_kind': 'commanders', 'attack_index': 0,
        'commanders_owner_id': frame['source_id']})
    prompt = await offer_protection(db, session, combat, actor, character, context)
    if prompt:
        frame.update(phase='before_attack', target_id=str(target.id), target_is_enemy=False,
            attack_request=req.model_dump(), reaction_key=f'reaction:{req.pending_reaction_id}',
            reaction_payload=reaction_command_payload(req))
        frame.setdefault('receipts', [])
        source_state = get_turn_state(combat, frame['source_id'])
        source_state[FRAME] = deepcopy(frame)
        save_turn_state(combat, frame['source_id'], source_state)
        raise CommandersProtectionPending(prompt)
    return context.get('effect')


def _save_commanded_pause(db, session, combat, character, frame, req, *, prompt=None, cancelled=None):
    effect = {'type': 'reaction', 'reaction_type': req.reaction_type, 'source_id': frame['source_id'],
        'target_id': req.target_id, 'awaiting_attack': not bool(cancelled), 'attack_rolled': False,
        'damage': None if prompt else 0, 'resolution': 'interrupted' if cancelled else 'before_attack'}
    narration = (f'{character.name}的指挥攻击无法继续：{cancelled}；尚未掷骰。' if cancelled else
        f'{character.name}已用反应接受指挥攻击，等待护卫选择，尚未掷骰。')
    if cancelled == 'participant_absent':
        from services.combat_reaction_attack_absence_service import cancelled_reaction_effect
        effect.update(cancelled_reaction_effect(frame))
        narration = f'{character.name}的指挥攻击参与者已离场，结束原攻击，保留原骰点和已付成本。'
    response = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_prompt': prompt, 'pending_save': bool(prompt), 'awaiting_attack': bool(prompt),
        'narration': narration, 'reaction_effect': effect, 'dice_result': deepcopy(effect),
        'turn_state': public_state(get_turn_state(combat, character.id)),
        'actor_state': build_character_target_state(character), 'class_resources': dict(character.class_resources or {})}
    if cancelled:
        frame['phase'] = 'effects'
        state = get_turn_state(combat, frame['source_id'])
        state[FRAME] = frame
        save_turn_state(combat, frame['source_id'], state)
    remember_combat_response(session, key=frame['reaction_key'], combat_id=str(combat.id),
        actor_id=str(character.id), payload=frame['reaction_payload'], response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    return response


async def offer_commanders_strike(db, *, session, combat, actor, target_id):
    from services.combat_action_rules_service import is_slowed
    from services.combat_banishment_service import is_banished
    state = get_turn_state(combat, actor.id)
    if is_slowed(actor):
        raise CombatManeuverError(400, '迟缓限制：指挥官突击需要同时使用动作和附赠动作。')
    if state.get('bonus_action_used'):
        raise CombatManeuverError(400, '指挥官突击需要一个未使用的附赠动作。')
    maximum = CombatService().get_attack_count(get_effective_derived(actor), actor.level, 'Fighter')
    try:
        validate_attack_turn_state(state, max_attacks=maximum, is_offhand=False)
    except CombatAttackRollError as exc:
        raise CombatManeuverError(exc.status_code, exc.detail) from exc
    allies = await CharacterRoster(db, session).party()
    ally = next((entry for entry in allies if str(entry.id) == str(target_id) and entry.id != actor.id), None)
    if (not ally or not any(str(entry['character_id']) == str(ally.id) for entry in combat.turn_order)
            or is_banished(ally) or not can_take_reaction(ally) or get_turn_state(combat, ally.id).get('reaction_used')
            or plane_of(actor, session) != plane_of(ally, session)
            or not can_perceive_rally(actor, ally, combat) or not await character_operator(db, session, ally)):
        raise CombatManeuverError(409, '请选择能看见或听见你、尚可使用反应的同伴。')
    maneuver = spend_declared_maneuver(actor, 'commanders')
    state['attacks_made'] = int(state.get('attacks_made', 0)) + 1
    state['attacks_forgone'] = int(state.get('attacks_forgone', 0)) + 1
    state['action_used'] = state['attacks_made'] >= maximum
    state['bonus_action_used'] = True
    identity = f'commanders_{uuid4().hex}'
    state[FRAME] = {'turn_token': turn_token(combat), 'combat_id': str(combat.id),
        'source_id': str(actor.id), 'actor_id': str(ally.id), 'phase': 'choice', 'maneuver': maneuver}
    save_turn_state(combat, actor.id, state)
    options = []
    from services.combat_ammunition_service import choose_attack_weapon, character_melee_reach
    from services.combat_weapon_range_service import check_weapon_range
    from services.combat_charmed_service import is_charmed_by_target
    positions = combat.entity_positions or {}
    ranged_weapon = choose_attack_weapon(ally.equipment, is_ranged=True)
    names = {str(member.id): member.name for member in allies}
    names.update({str(enemy['id']): enemy.get('name', '敌人') for enemy in (session.game_state or {}).get('enemies', [])})
    for entry in combat.turn_order:
        target = str(entry['character_id'])
        if target == str(ally.id):
            continue
        from services.combat_incoming_attack_service import incoming_damage_source
        if is_banished(await incoming_damage_source(db, session, target)):
            continue
        name = names.get(target) or entry.get('name') or target
        for ranged in (False, True):
            if ranged and not ranged_weapon:
                continue
            if not check_weapon_range(positions.get(str(ally.id)), positions.get(target), ranged,
                    weapon=ranged_weapon if ranged else None, melee_reach=character_melee_reach(ally))[0]:
                continue
            if is_charmed_by_target(ally.conditions or [], ally.condition_durations or {}, target):
                continue
            options.append({'type': 'commanders_ranged' if ranged else 'commanders_melee',
                'target_id': target, 'character_id': str(ally.id),
                'label': f'{"远程" if ranged else "近战"}攻击：{name}',
                'cost': f'消耗反应；命中额外加{maneuver["die"]}优势骰（来自{actor.name}）'})
    prompt = {'pending_reaction_id': identity, 'combat_id': str(combat.id),
        'turn_token': turn_token(combat), 'trigger': 'commanders_strike', 'can_react': True,
        'reactor_character_id': str(ally.id), 'reactor_name': ally.name, 'source_id': str(actor.id),
        'context': f'{actor.name}已放弃一次攻击并支付附赠动作和优势骰。你可用反应攻击，也可放弃；指挥者的资源不退回。',
        'options': options}
    ally_state = get_turn_state(combat, ally.id)
    ally_state[PROMPT] = prompt
    save_turn_state(combat, ally.id, ally_state)
    narration = f'{actor.name}指挥{ally.name}突击，等待同伴选择反应攻击。'
    log = {'type': 'maneuver', 'maneuver': 'commanders', 'actor_id': str(actor.id),
        'target_id': str(ally.id), 'target_name': ally.name, 'attack_forgone': True}
    return ManeuverResolution(narration, {**log, 'action': 'maneuver', 'actor': actor.name,
        'actor_name': actor.name, 'narration': narration, 'class_resources': dict(actor.class_resources),
        'turn_state': public_state(state), 'pending_save': True, 'reaction_prompt': prompt,
        'dice_result': log, 'special_action': log}, log)


async def resolve_commanders_attack(db, *, session, combat, character, req, continuation=None):
    from services.combat_reaction_weapon_dice_service import (
        offer_reaction_weapon_dice, ReactionWeaponDicePending, pause_reaction_weapon_dice, finish_saved_weapon_attack)
    state = get_turn_state(combat, character.id)
    prompt = state.get(PROMPT) or {}
    source_state = get_turn_state(combat, prompt.get('source_id'))
    frame = deepcopy(continuation if continuation is not None else source_state.get(FRAME))
    if continuation is None and (not frame or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or frame['turn_token'] != turn_token(combat)
            or req.pending_spell_id or frame.get('actor_id') != str(character.id)
            or req.reaction_type not in {'decline', 'commanders_melee', 'commanders_ranged'}):
        raise HTTPException(409, '指挥官突击的触发已改变，请刷新。')
    if continuation is None and req.target_id is not None and not any(opt['target_id'] == req.target_id for opt in prompt['options']):
        raise HTTPException(409, '目标不属于这次指挥攻击。')
    if continuation is None and req.reaction_type != 'decline' and not any(
            opt['type'] == req.reaction_type and opt['target_id'] == req.target_id for opt in prompt['options']):
        raise HTTPException(409, '目标或攻击方式不属于这次指挥攻击。')
    from services.combat_reaction_attack_absence_service import reaction_attack_absence, cancelled_reaction_effect
    cancelled = any(await reaction_attack_absence(db, session, character, req.target_id))
    if continuation is not None and cancelled:
        return _save_commanded_pause(db, session, combat, character, frame, req, cancelled='participant_absent')
    effect = {'type': 'reaction', 'reaction_type': req.reaction_type, 'source_id': frame['source_id']}
    next_prompt = None
    target_state = None
    if req.reaction_type != 'decline' and not cancelled:
        if continuation is None and (not can_take_reaction(character) or state.get('reaction_used')
                or not any(opt['type'] == req.reaction_type and opt['target_id'] == req.target_id for opt in prompt['options'])):
            raise HTTPException(409, '当前无法执行这次指挥攻击，可以保留反应并放弃。')
        state['reaction_used'] = True
        state.pop(PROMPT, None)
        save_turn_state(combat, character.id, state)
        enemies = deepcopy((session.game_state or {}).get('enemies', []))
        ranged = req.reaction_type == 'commanders_ranged'
        from services.enemy_commanders_weapon_absorb_service import CommandedShieldPending, confirm_commanded_hit

        async def offer_weapon_dice(context, rolled):
            await offer_reaction_weapon_dice(session, combat, character, context, rolled, kind='commanders',
                frame=frame, req=req)

        try:
            if continuation and frame.get('phase') == 'weapon_dice_resolved':
                attack = await finish_saved_weapon_attack(db, session, combat, character, enemies, frame)
            elif continuation and frame.get('phase') == 'enemy_shield_resolved':
                attack = await finish_confirmed_direct_attack(db, combat=combat, player=character,
                    player_id=str(character.id), enemies=enemies, session=session, context=frame.pop('shield_attack_context'),
                    attack_result=frame.pop('shield_attack_roll'), after_roll=offer_weapon_dice)
            else:
                attack = await prepare_direct_attack(db, combat=combat, player=character, player_id=str(character.id),
                    target_id=req.target_id, enemies=enemies, is_ranged=ranged, session=session,
                    reaction_attack=True, attack_maneuver=frame['maneuver'], defer_hit_effects=True,
                    allow_auto_enemy=False,
                    before_roll=lambda target: _before_commanded_attack(db, session, combat, character, target, frame, req),
                    confirm_hit=lambda context, rolled: confirm_commanded_hit(db, session, combat, character, frame,
                        req, context, rolled),
                    after_roll=offer_weapon_dice)
        except CommandedShieldPending as waiting:
            return record_commanded_attack(db, session, combat, character, frame, req, waiting.effect, waiting.prompt,
                waiting.target_state, str(waiting))
        except ReactionWeaponDicePending as waiting:
            return await pause_reaction_weapon_dice(db, session, combat, character, req, waiting.prompt)
        except CommandersProtectionPending as waiting:
            return _save_commanded_pause(db, session, combat, character, frame, req, prompt=waiting.prompt)
        except CombatAttackRollError as exc:
            if continuation is not None:
                return _save_commanded_pause(db, session, combat, character, frame, req, cancelled=exc.detail)
            raise HTTPException(exc.status_code, exc.detail) from exc
        effect.update(target_id=attack.target_id, attack=attack.attack_result, damage=attack.damage,
            raw_damage=attack.raw_damage, damage_type=attack.damage_type, damage_roll=attack.damage_roll,
            damage_components=list(attack.damage_components), maneuver_damage=attack.maneuver_damage,
            sneak_attack_damage=attack.sneak_attack_damage, weapon_resource=attack.weapon_resource)
        if attack.target_is_enemy:
            effect.update(attack.damage_evidence)
            defense = attack.attack_result.get('defender_reaction') or {}
            if defense.get('source') == 'enemy_commanders_weapon_shield':
                from services.combat_enemy_damage_service import enemy_target_state
                from services.enemy_shield_counterspell_service import _enemy

                effect['enemy_shield'] = defense
                target_state = enemy_target_state(_enemy(session, attack.target_id))
            if attack.attack_result['hit']:
                from services.enemy_commanders_weapon_absorb_service import stage_enemy_absorb
                from services.combat_enemy_damage_service import enemy_target_state
                enemy = next(item for item in enemies if str(item['id']) == str(attack.target_id))
                next_prompt = await stage_enemy_absorb(db, session, combat, character, frame, req, effect, enemy)
                if next_prompt:
                    target_state = enemy_target_state(enemy)
                else:
                    if effect.get('enemy_absorption'):
                        enemies = deepcopy((session.game_state or {}).get('enemies', []))
                    target_state = await settle_commanded_enemy_hit(db, session, combat, character, req, effect, enemies)
        else:
            target = await db.get(Character, attack.target_id)
            if attack.attack_result['hit']:
                from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction, settle_incoming_hit
                hit = capture_incoming_hit(target, attacker_id=character.id, attacker_name=character.name,
                    attack_roll=attack.attack_result, damage=attack.raw_damage, damage_type=attack.damage_type,
                    is_ranged=ranged, damage_components=attack.damage_components)
                hit['deferred_hit_effects'] = deepcopy(attack.deferred_hit_effects)
                hit['commanders_origin'] = {'source_id': frame['source_id'],
                    'reaction_key': f'reaction:{req.pending_reaction_id}'}
                next_prompt = await offer_incoming_reaction(db, session, combat, target, hit)
                if not next_prompt:
                    settled = await settle_incoming_hit(db, session, combat, target, hit)
                    next_prompt = settled.pop('reaction_prompt')
                    effect.update(incoming_attack=settled, damage=settled['damage'])
                    target_state = settled['target_state']
                else:
                    effect.update(damage=None, awaiting_damage=True)
            elif not ranged:
                from services.combat_riposte_service import offer_riposte
                next_prompt = await offer_riposte(db, session, combat, target, attacker_id=character.id,
                    attacker_name=character.name, attack=attack.attack_result, is_ranged=False,
                    commanders_owner_id=frame['source_id'])
            target_state = target_state or build_character_target_state(target)
        frame.update(target_id=attack.target_id, target_is_enemy=attack.target_is_enemy)
        narration = f'{character.name}响应指挥发动攻击：' + ('命中，等待后续裁定。' if next_prompt else
            f'造成{effect["damage"]}点伤害。' if attack.attack_result['hit'] else '未命中。')
    else:
        state.pop(PROMPT)
        save_turn_state(combat, character.id, state)
        narration = f'{character.name}放弃指挥官突击，保留反应。'
        if cancelled:
            effect.update(cancelled_reaction_effect(), target_id=req.target_id)
            narration = f'{character.name}的指挥攻击参与者已离场，结束这次机会，保留反应和指挥者已付成本。'
    return record_commanded_attack(db, session, combat, character, frame, req, effect, next_prompt,
        target_state, narration)


async def settle_commanded_enemy_hit(db, session, combat, character, req, effect, enemies):
    from services.combat_attack_damage_service import apply_attack_damage_to_target

    _, _, target = await apply_attack_damage_to_target(db, session=session, session_id=session.id,
        enemies=enemies, target_id=effect['target_id'], target_is_enemy=True, damage=effect['damage'],
        is_critical=bool(effect['attack'].get('is_crit')), attacker_id=str(character.id),
        is_melee=req.reaction_type == 'commanders_melee', combat=combat)
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')
    return target


def record_commanded_attack(db, session, combat, character, frame, req, effect, next_prompt, target_state,
        narration, *, record_log=True):
    phase = 'effects'
    if next_prompt and effect.get('enemy_shield') and frame.get('phase') == 'enemy_shield':
        phase = 'enemy_shield'
    elif next_prompt and effect.get('enemy_absorption'):
        phase = 'enemy_absorb'
    frame.update(phase=phase, reaction_key=f'reaction:{req.pending_reaction_id}',
        reaction_payload=reaction_command_payload(req))
    source_state = get_turn_state(combat, frame['source_id'])
    source_state[FRAME] = frame
    save_turn_state(combat, frame['source_id'], source_state)
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_prompt': next_prompt, 'pending_save': bool(next_prompt), 'narration': narration,
        'reaction_effect': effect, 'dice_result': deepcopy(effect), 'target_state': target_state,
        'actor_state': build_character_target_state(character), 'turn_state': public_state(get_turn_state(combat, character.id)),
        'class_resources': dict(character.class_resources or {})}
    if effect.get('attack'):
        roll = effect['attack']
        rolls = [roll['d20']] + ([roll['other_roll']] if roll.get('other_roll') is not None else [])
        result['dice_roll'] = {'faces': 20, 'result': roll['d20'], 'rolls': rolls, 'count': len(rolls), 'label': '指挥官突击：攻击'}
    remember_combat_response(session, key=frame['reaction_key'], combat_id=str(combat.id), actor_id=str(character.id),
        payload=frame['reaction_payload'], response=result)
    if record_log:
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    return result  # The parent wrapper commits the entire reaction and its refreshed receipts.


async def finish_commanders_reaction(db, *, session_id, req, user_id, resolve_reaction, internal=False, saved_defense=False):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _project_ai_control_prompts_for_user
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from schemas.ws_events import CombatUpdate
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    if not saved_defense and combat:
        from services.commanders_defense_counterspell_service import owns_defense_request
        if await owns_defense_request(db, session, combat, get_turn_state(combat, req.character_id), req):
            return await resolve_reaction(session_id, req, db, user_id)
    frames = [(key, value[FRAME]) for key, value in (combat.turn_states or {}).items() if value.get(FRAME)] if combat else []
    if not frames:
        return await finish_movement_reaction(db, session_id=session_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction)
    source_id, frame = frames[0]
    payload = reaction_command_payload(req)
    key = f'reaction:{req.pending_reaction_id}'
    replay = None if saved_defense else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    if req.combat_id != frame['combat_id'] or frame['turn_token'] != turn_token(combat):
        raise HTTPException(409, '指挥攻击所属战斗或回合已改变，请刷新。')
    saved_check = get_turn_state(combat, req.character_id).get('pending_indomitable') or {}
    rebuke_check = ((saved_check.get('continuation') or {}).get('pending_hit') or {}).get('reaction_spell_origin')
    from services.state_revision_service import COMBAT_BATCH_KEY
    with nullcontext() if internal or db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await resolve_reaction(session_id, req, db, user_id)
        frame = deepcopy(get_turn_state(combat, source_id)[FRAME])
        frame.setdefault('receipts', []).append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        if frame['phase'] == 'weapon_dice_resolved' or (frame['phase'] == 'before_attack' and frame['protection'].get('resolved')):
            from api.combat.schemas import ReactionRequest
            actor = await db.get(Character, frame['actor_id'])
            if actor is None or str(actor.session_id) != str(session.id):
                raise HTTPException(409, '原指挥攻击者已不属于当前战役。')
            resumed = await resolve_commanders_attack(db, session=session, combat=combat, character=actor,
                req=ReactionRequest(**frame['attack_request']), continuation=frame)
            frame = deepcopy(get_turn_state(combat, source_id)[FRAME])
            response['narration'] = f'{response.get("narration", "")} {resumed["narration"]}'.strip()
            response.update({name: deepcopy(resumed[name]) for name in ('reaction_effect', 'target_state', 'dice_result') if name in resumed})
            if resumed.get('dice_roll'):
                response['dice_roll'] = deepcopy(resumed['dice_roll'])
                response['dice_result'] = {**(response.get('dice_result') or {}),
                    'attack': deepcopy(resumed['reaction_effect']['attack'])}
                response['target_state'] = deepcopy(resumed.get('target_state'))
        projected = await project_pending_reactions(db, combat)
        prompts = [state[name] for state in projected.values() for name in
            (PROMPT, 'pending_weapon_dice', 'pending_protection', 'pending_attack_reaction', 'pending_spell_reaction', 'pending_indomitable', 'pending_reaction_save', 'pending_riposte')
            if state.get(name)]
        prompt = next((item for item in prompts if str(item.get('reactor_character_id')) == req.character_id), None)
        prompt = prompt or next(iter(prompts), None)
        over, outcome = False, None
        if prompt and 'receipts' in frame:
            state = get_turn_state(combat, source_id)
            state[FRAME] = deepcopy(frame)
            save_turn_state(combat, source_id, state)
        if not prompt:
            state = get_turn_state(combat, source_id)
            state.pop(FRAME)
            save_turn_state(combat, source_id, state)
            if not frame.get('ai_turn'):
                over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
                    enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        stamp = combat_revision_after_commit(db, session)
        waiting = {'pending_save': bool(prompt), 'reaction_prompt': prompt, 'combat_over': over,
            'pending_counterspell': bool(prompt and prompt.get('instant_spell_id')),
            'outcome': outcome, 'combat_id': str(combat.id), 'combat_revision': stamp,
            'awaiting_attack': frame['phase'] in {'before_attack', 'weapon_dice'} or
                any(item.get('resolution_stage') == 'before_attack' for item in prompts)}
        if frame.get('enemy_absorb_id') or frame.get('enemy_shield_id'):
            waiting.update(pending_damage=bool(prompt and frame['phase'] == 'enemy_absorb'),
                pending_defense=bool(prompt and frame['phase'] in {'enemy_absorb', 'enemy_shield'}))
        if frame.get('ai_turn'):
            waiting['ai_turn_resumable'] = not prompt
        reaction_record = combat_receipt(session, frame.get('reaction_key', ''))
        if reaction_record:
            root = deepcopy(reaction_record.response)
            effect = root['reaction_effect']
            settled = (response.get('reaction_effect') or {}).get('incoming_attack')
            if settled and (settled.get('target_state') or {}).get('target_id') == frame.get('target_id'):
                effect.update(incoming_attack=deepcopy(settled), damage=settled['damage'], awaiting_damage=False)
            actor = await db.get(Character, frame['actor_id'])
            target = (await db.get(Character, frame['target_id'])
                if frame.get('target_id') and frame.get('target_is_enemy') is False else None)
            if actor is None or str(actor.session_id) != str(session.id) or (target and str(target.session_id) != str(session.id)):
                raise HTTPException(409, '指挥攻击的参与角色已不属于当前战役。')
            incoming = effect.get('incoming_attack')
            if incoming and target:
                target_state = {**incoming['target_state'], **build_character_target_state(target)}
                incoming['target_state'] = target_state
                check = None if rebuke_check else response.get('concentration_check')
                if check and req.character_id == str(target.id):
                    incoming['concentration_check'] = deepcopy(check)
                retaliation = target_state.get('retaliation')
                if retaliation:
                    retaliation.update(target_new_hp=actor.hp_current, target_state=build_character_target_state(actor))
                    if check and req.character_id == str(actor.id):
                        retaliation['concentration_check'] = deepcopy(check)
            root.update(**waiting, actor_state=build_character_target_state(actor),
                turn_state=public_state(get_turn_state(combat, actor.id)), dice_result=deepcopy(effect),
                class_resources=dict(actor.class_resources or {}))
            if target: root['target_state'] = build_character_target_state(target)
            if not prompt and effect.get('attack') and not effect.get('cancelled'):
                root['narration'] = (f'{actor.name}的指挥攻击结算完成，造成{effect["damage"]}点伤害。'
                    if effect['attack']['hit'] else f'{actor.name}的指挥攻击未命中，后续反应已结束。')
            if key == frame['reaction_key']: response = root
            remember_combat_response(session, key=frame['reaction_key'], combat_id=str(combat.id), actor_id=frame['actor_id'],
                payload=frame['reaction_payload'], response=root)
        origin = frame.get('maneuver_origin')
        if origin:
            record = combat_receipt(session, origin['key'])
            if record:
                source = await db.get(Character, source_id)
                original = {**deepcopy(record.response), **waiting, 'turn_state': public_state(get_turn_state(combat, source_id)),
                    'class_resources': dict(source.class_resources or {}), 'actor_state': build_character_target_state(source)}
                if frame.get('ai_turn') and reaction_record:
                    original['commanders_result'] = {name: deepcopy(root.get(name)) for name in
                        ('actor_id', 'reaction_effect', 'narration', 'target_state', 'actor_state')}
                    original['narration'] = root['narration']
                remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=source_id,
                    payload=origin['payload'], response=original)
        response.update(**waiting, turn_state=public_state(get_turn_state(combat, req.character_id)))
        reactor = await db.get(Character, req.character_id)
        response.update(actor_state=build_character_target_state(reactor),
            class_resources=dict(reactor.class_resources or {}))
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.character_id, payload=payload, response=response)
        for origin in frame.get('receipts', []):
            if origin['key'] in {key, frame.get('reaction_key')}:
                continue
            record = combat_receipt(session, origin['key'])
            if not record or record.response is None:
                continue
            child = {**deepcopy(record.response), **waiting,
                'turn_state': public_state(get_turn_state(combat, origin['actor_id']))}
            child_actor = await db.get(Character, origin['actor_id'])
            if child_actor and str(child_actor.session_id) == str(session.id):
                child.update(actor_state=build_character_target_state(child_actor),
                    class_resources=dict(child_actor.class_resources or {}))
            remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=origin['actor_id'],
                payload=origin['payload'], response=child)
    if internal:
        return response
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction', actor_id=req.character_id,
        narration=response.get('narration'), reaction_type=req.reaction_type, reaction_prompt=prompt,
        reaction_effect=response.get('reaction_effect'), actor_state=response.get('actor_state'), target_state=response.get('target_state'),
        dice_result=response.get('dice_result'), combat_over=over, outcome=outcome), db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
