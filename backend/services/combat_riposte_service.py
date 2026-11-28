"""Battle Master counterattack bound to one completed melee miss."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from services.battle_master_service import battle_master_level, known_maneuvers
from services.character_control_service import character_operator
from services.combat_action_rules_service import can_take_reaction
from services.combat_ammunition_service import character_melee_reach
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_attack_maneuver_service import spend_declared_maneuver
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_charmed_service import is_charmed_by_target
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_direct_attack_service import finish_confirmed_direct_attack, prepare_direct_attack
from services.combat_grid_service import check_attack_range
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

PENDING_RIPOSTE = 'pending_riposte'


def riposte_option(character, combat, pending):
    level = battle_master_level(character)
    if (not level or 'riposte' not in known_maneuvers(character) or not can_take_reaction(character)
            or get_turn_state(combat, character.id).get('reaction_used')
            or (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0
            or pending.get('is_ranged') is not False or (pending.get('attack') or {}).get('hit') is not False
            or str(pending.get('attacker_id')) == str(character.id)):
        return None
    if is_charmed_by_target(character.conditions or [], character.condition_durations or {}, pending['attacker_id']):
        return None
    reach = character_melee_reach(character)
    positions = combat.entity_positions or {}
    if not check_attack_range(positions.get(str(character.id)), positions.get(str(pending['attacker_id'])),
            False, melee_reach=reach)[0]:
        return None
    faces = 8 if level < 10 else 10 if level < 18 else 12
    return {'type': 'riposte', 'label': '反击', 'character_id': str(character.id),
        'target_id': str(pending['attacker_id']), 'cost': f'反应 + 1枚d{faces}优势骰（未命中也消耗）',
        'effect': f'用当前近战武器还击，命中后额外造成1d{faces}同类型伤害；反击暴击时额外骰也翻倍。',
        'faces': faces, 'reach_ft': reach}


async def offer_riposte(db, session, combat, character, *, attacker_id, attacker_name, attack, is_ranged, movement_owner_id=None, commanders_owner_id=None, active_miss_owner_id=None):
    # Only callers which can suspend their enclosing action opt in.
    from services.combat_incoming_attack_service import incoming_damage_source
    source = await incoming_damage_source(db, session, attacker_id)
    from services.combat_banishment_service import is_banished
    if is_banished(source) or is_banished(character):
        return None
    hp = source.get('hp_current', 0) if isinstance(source, dict) else getattr(source, 'hp_current', 0)
    parent_saved = movement_owner_id or (commanders_owner_id and get_turn_state(combat, commanders_owner_id).get('pending_commanders_resolution'))
    if isinstance(source, Character) and not active_miss_owner_id and (not parent_saved or not get_turn_state(combat, source.id).get('reaction_used')):
        return None  # Character Ready has spent its reaction; other attack parents still need suspension support.
    pending = {'attacker_id': str(attacker_id), 'attacker_name': attacker_name,
        'attack': deepcopy(attack), 'is_ranged': bool(is_ranged), 'turn_token': turn_token(combat)}
    option = riposte_option(character, combat, pending)
    if source is None or int(hp or 0) <= 0 or not option or not await character_operator(db, session, character):
        return None
    prompt = {**pending, 'pending_reaction_id': f'riposte_{uuid4().hex}', 'combat_id': str(combat.id),
        'trigger': 'melee_attack_missed', 'can_react': True, 'reactor_character_id': str(character.id),
        'reactor_name': character.name, 'target_id': str(attacker_id), 'options': [option],
        'context': f'{attacker_name} 的近战攻击未命中你。可消耗反应和1枚优势骰立即还击，也可以保留资源。'}
    if movement_owner_id:
        prompt['movement_owner_id'] = str(movement_owner_id)
    if commanders_owner_id:
        prompt['commanders_owner_id'] = str(commanders_owner_id)
    if active_miss_owner_id:
        prompt['active_miss_owner_id'] = str(active_miss_owner_id)
    from services.combat_ai_reaction_policy_service import automatic_riposte_choice
    automatic = await automatic_riposte_choice(db, session, combat, character, prompt)
    if automatic:
        prompt['automatic_reaction'] = automatic
    state = get_turn_state(combat, character.id)
    state[PENDING_RIPOSTE] = prompt
    save_turn_state(combat, character.id, state)
    return prompt


async def resolve_riposte(db, *, session, combat, character, req, continuation=None, enemy_parents=None):
    from services.combat_riposte_protection_service import before_riposte, waiting_response, RiposteProtectionPending
    from services.combat_reaction_weapon_dice_service import (
        offer_reaction_weapon_dice, ReactionWeaponDicePending, pause_reaction_weapon_dice, finish_saved_weapon_attack)
    state = get_turn_state(combat, character.id)
    pending = deepcopy(continuation['pending']) if continuation else state.get(PENDING_RIPOSTE) or {}
    if continuation is None and (not pending or pending.get('pending_reaction_id') != req.pending_reaction_id
            or str(combat.id) != req.combat_id or pending.get('turn_token') != turn_token(combat)
            or req.pending_spell_id
            or req.reaction_type not in {'riposte', 'decline'}
            or (req.target_id is not None and str(req.target_id) != pending['attacker_id'])):
        raise HTTPException(409, '反击触发事件已改变，请刷新战斗。')
    enemies = deepcopy((session.game_state or {}).get('enemies', []))
    target = next((item for item in enemies if str(item.get('id')) == pending['attacker_id']), None)
    if target is None:
        from services.combat_incoming_attack_service import incoming_damage_source
        target = await incoming_damage_source(db, session, pending['attacker_id'])
    from services.combat_banishment_service import is_banished
    from services.combat_reaction_attack_absence_service import cancelled_reaction_effect
    cancelled = is_banished(character) or is_banished(target)
    from services.enemy_riposte_weapon_absorb_service import (
        EnemyRiposteShieldPending, SHIELD_KIND, capture_parent, confirm_riposte_hit, remember_ai_result, stage_absorb,
    )
    from services.legendary_defense_counterspell_service import capture_riposte_parent

    if enemy_parents is None:
        boss_parent = capture_riposte_parent(session, combat, character, pending, req, continuation)
        parent = None if boss_parent else capture_parent(session, combat, character, pending,
            saved_weapon_dice=bool(continuation))
    else:
        parent, boss_parent = enemy_parents
    if continuation and cancelled:
        response = waiting_response(db, session, combat, character, req, continuation, cancelled='participant_absent')
        remember_ai_result(session, combat, parent, response)
        return response
    effect = {'type': 'reaction', 'reaction_type': req.reaction_type, 'trigger_attack': pending['attack'],
        'target_id': pending['attacker_id']}
    target_state = None
    next_prompt = None
    settled = None
    dice = None
    if req.reaction_type == 'riposte' and not cancelled:
        target_hp = target.get('hp_current', 0) if isinstance(target, dict) else getattr(target, 'hp_current', 0)
        character_ready = isinstance(target, Character)
        if continuation is None and (not target or int(target_hp or 0) <= 0 or not riposte_option(character, combat, pending)
                or (character_ready and not pending.get('active_miss_owner_id') and (not (pending.get('movement_owner_id') or pending.get('commanders_owner_id')) or not get_turn_state(combat, target.id).get('reaction_used')))):
            raise HTTPException(409, '当前已无法反击该攻击者，可以放弃本次反应。')
        maneuver = deepcopy(continuation['maneuver']) if continuation else spend_declared_maneuver(character, 'riposte')
        # Spend before the attack; a miss still costs both resources. No Attack
        # action or attack in the character's own turn is consumed by this hit.
        state['reaction_used'] = True
        state.pop(PENDING_RIPOSTE, None)
        save_turn_state(combat, character.id, state)
        frame = deepcopy(continuation) if continuation else {
            'combat_id': str(combat.id), 'turn_token': turn_token(combat), 'target_id': pending['attacker_id'],
            'request': req.model_dump(), 'payload': reaction_command_payload(req),
            'pending': deepcopy(pending), 'maneuver': deepcopy(maneuver), 'receipts': []}

        async def offer_weapon_dice(context, rolled):
            await offer_reaction_weapon_dice(session, combat, character, context, rolled,
                kind='riposte', frame=frame, req=req)

        async def confirm_hit(context, roll):
            await confirm_riposte_hit(db, session, combat, character, req, effect, frame, context, roll,
                parent=parent, boss_parent=boss_parent)

        try:
            if not target or int(target_hp or 0) <= 0:
                raise CombatAttackRollError(409, '原目标已不在场或已倒地')
            if continuation and continuation.get('phase') == 'weapon_dice_resolved':
                from services.combat_riposte_protection_service import save_frame
                continuation['phase'] = 'effects'
                save_frame(combat, character.id, continuation)
                attack = await finish_saved_weapon_attack(db, session, combat, character, enemies, continuation)
            elif enemy_parents is not None:
                attack = await finish_confirmed_direct_attack(db, combat=combat, player=character,
                    player_id=str(character.id), enemies=enemies, session=session, context=frame.pop('shield_context'),
                    attack_result=frame.pop('shield_attack_roll'), after_roll=offer_weapon_dice)
            else:
                attack = await prepare_direct_attack(db, combat=combat, player=character, player_id=str(character.id),
                    target_id=pending['attacker_id'], enemies=enemies, is_ranged=False, session=session,
                    reaction_attack=True, attack_maneuver=maneuver, defer_hit_effects=character_ready, allow_auto_enemy=False,
                    before_roll=lambda resolved: before_riposte(db, session, combat, character, resolved,
                        pending, req, maneuver, continuation),
                    confirm_hit=confirm_hit if (parent or boss_parent) else None, after_roll=offer_weapon_dice)
        except EnemyRiposteShieldPending as waiting:
            return await _record_riposte(db, session, combat, character, req, waiting.effect, waiting.prompt,
                waiting.target_state, _attack_dice(waiting.effect['attack']), str(waiting),
                parent=parent, boss_parent=boss_parent)
        except ReactionWeaponDicePending as waiting:
            return await pause_reaction_weapon_dice(db, session, combat, character, req, waiting.prompt,
                remember_parent=lambda response: remember_ai_result(session, combat, parent, response))
        except RiposteProtectionPending as waiting:
            return waiting_response(db, session, combat, character, req, waiting.frame, prompt=waiting.prompt)
        except CombatAttackRollError as exc:
            if continuation:
                return waiting_response(db, session, combat, character, req, continuation, cancelled=exc.detail)
            raise HTTPException(exc.status_code, exc.detail) from exc
        effect.update(attack=attack.attack_result, damage=attack.damage, raw_damage=attack.raw_damage,
            damage_type=attack.damage_type, damage_components=list(attack.damage_components),
            damage_roll=attack.damage_roll, riposte=attack.maneuver_damage,
            maneuver=maneuver, superiority_dice_remaining=character.class_resources['superiority_dice_remaining'])
        defense = attack.attack_result.get('defender_reaction') or {}
        if defense.get('source') == SHIELD_KIND:
            from services.combat_enemy_damage_service import enemy_target_state
            from services.enemy_shield_counterspell_service import _enemy

            effect['enemy_shield'] = defense
            target_state = enemy_target_state(_enemy(session, effect['target_id']))
        if attack.attack_result['hit'] and character_ready:
            from services.combat_incoming_attack_service import capture_incoming_hit, settle_incoming_hit, offer_incoming_reaction
            hit = capture_incoming_hit(target, attacker_id=character.id, attacker_name=character.name,
                attack_roll=attack.attack_result, damage=attack.raw_damage, damage_type=attack.damage_type,
                is_ranged=False, damage_components=attack.damage_components)
            hit.update(deferred_hit_effects=deepcopy(attack.deferred_hit_effects),
                riposte_origin={
                    'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
                    'target_id': str(target.id), 'payload': reaction_command_payload(req)})
            if pending.get('movement_owner_id'):
                hit['movement_owner_id'] = pending['movement_owner_id']
            if pending.get('active_miss_owner_id'):
                hit['active_miss_owner_id'] = pending['active_miss_owner_id']
                next_prompt = await offer_incoming_reaction(db, session, combat, target, hit)
            if not next_prompt:
                settled = await settle_incoming_hit(db, session, combat, target, hit)
                next_prompt = settled.pop('reaction_prompt')
                target_state = settled['target_state']
            else:
                target_state = build_character_target_state(target)
        elif attack.attack_result['hit']:
            if parent or boss_parent:
                next_prompt = await stage_absorb(db, session, combat, character, req, effect, target,
                    parent, boss_parent=boss_parent)
            if next_prompt:
                from services.combat_enemy_damage_service import enemy_target_state
                target_state = enemy_target_state(target)
            else:
                if effect.get('enemy_absorption') or effect.get('enemy_shield'):
                    enemies = deepcopy((session.game_state or {}).get('enemies', []))
                target_state = await settle_enemy_riposte(db, session, combat, character, effect, enemies)
        elif character_ready and pending.get('active_miss_owner_id'):
            next_prompt = await offer_riposte(db, session, combat, target, attacker_id=character.id,
                attacker_name=character.name, attack=attack.attack_result, is_ranged=False,
                active_miss_owner_id=pending['active_miss_owner_id'])
        if settled:
            effect.update(incoming_attack=settled, damage=settled['damage'])
        elif next_prompt and next_prompt.get('resolution_stage') == 'before_damage':
            effect.update(damage=None, awaiting_damage=True)
        if not character_ready:
            effect.update(attack.damage_evidence)
        dice = _attack_dice(attack.attack_result)
        narration = (f'{character.name} 使用反击，命中 {attack.target_name}，等待伤害减免选择。' if effect.get('awaiting_damage') else
            f'{character.name} 使用反击，命中 {attack.target_name}，造成 {effect["damage"]} 点伤害。'
            if attack.attack_result['hit'] else f'{character.name} 使用反击，但未命中 {attack.target_name}。')
    else:
        state.pop(PENDING_RIPOSTE)
        save_turn_state(combat, character.id, state)
        narration = f'{character.name} 放弃本次反击，保留反应和优势骰。'
        if cancelled:
            effect.update(cancelled_reaction_effect())
            narration = f'{character.name}的反击参与者已离场，结束这次机会，保留反应和优势骰。'
    return await _record_riposte(db, session, combat, character, req, effect, next_prompt, target_state, dice,
        narration, parent=parent, boss_parent=boss_parent)


def _attack_dice(roll):
    dice = [roll['d20']]
    if roll.get('other_roll') is not None:
        dice.append(roll['other_roll'])
    return {'faces': 20, 'result': roll['d20'], 'rolls': dice, 'count': len(dice), 'label': '反击攻击检定'}


async def _record_riposte(db, session, combat, character, req, effect, next_prompt, target_state, dice,
        narration, *, parent, boss_parent):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.enemy_riposte_weapon_absorb_service import remember_ai_result

    absorb_wait = bool(next_prompt and effect.get('enemy_absorption'))
    shield_wait = bool(next_prompt and effect.get('enemy_shield'))
    over, outcome = False, None
    if not (absorb_wait or shield_wait or boss_parent):
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
    db.add(GameLog(session_id=session.id, role='player', content=narration, log_type='combat', dice_result=effect))
    response = {'action': 'reaction', 'actor_id': str(character.id), 'combat_id': str(combat.id),
        'combat_revision': combat_revision_after_commit(db, session), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'reaction_prompt': next_prompt,
        'pending_save': bool(next_prompt), 'narration': narration, 'reaction_effect': effect, 'dice_result': effect,
        'dice_roll': dice, 'turn_state': get_turn_state(combat, character.id), 'target_state': target_state,
        'actor_state': build_character_target_state(character), 'class_resources': dict(character.class_resources or {}),
        'combat_over': over, 'outcome': outcome}
    if parent or boss_parent:
        response.update(pending_damage=absorb_wait, pending_defense=absorb_wait or shield_wait,
            pending_counterspell=absorb_wait or shield_wait)
    if parent:
        response['ai_turn_resumable'] = not next_prompt and not over
    remember_ai_result(session, combat, parent, response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        actor_name=character.name, narration=narration, reaction_type=req.reaction_type, reaction_effect=effect,
        target_state=target_state, actor_state=response['actor_state'], dice_result=effect, reaction_prompt=next_prompt,
        combat_over=over, outcome=outcome), db=db)
    return response


async def settle_enemy_riposte(db, session, combat, attacker, effect, enemies):
    _, _, target = await apply_attack_damage_to_target(db, session_id=str(session.id), session=session,
        enemies=enemies, target_id=effect['target_id'], target_is_enemy=True, damage=effect['damage'],
        is_critical=bool(effect['attack'].get('is_crit')), attacker_id=str(attacker.id), combat=combat)
    return target


async def refresh_riposte_receipt(db, session, combat, origin, *, reactor_id=None, concentration_check=None, movement=None, settled=None):
    """Refresh the original attack's receipt after either participant's saved check."""
    from services.combat_move_continuation_service import public_move_state
    record = combat_receipt(session, origin['key'])
    if record is None or record.response is None or str(record.actor_character_id) != origin['actor_id']:
        return
    actor = await db.get(Character, origin['actor_id'])
    target = await db.get(Character, origin['target_id'])
    response = deepcopy(record.response)
    effect = response['reaction_effect']
    if settled and (settled.get('target_state') or {}).get('target_id') == origin['target_id']:
        effect.update(incoming_attack=deepcopy(settled), damage=settled['damage'], awaiting_damage=False)
    if (actor is None or str(actor.session_id) != str(session.id)
            or ((target is None or str(target.session_id) != str(session.id)) and effect.get('resolution') != 'interrupted')):
        raise HTTPException(409, '原反击参与角色已不属于当前战役。')
    if target and str(target.session_id) != str(session.id):
        target = None
    incoming = effect.get('incoming_attack')
    target_state = build_character_target_state(target) if target else None
    if incoming:
        previous = incoming['target_state']
        retaliation = previous.get('retaliation')
        if retaliation:
            retaliation.update(target_state=build_character_target_state(actor), target_new_hp=actor.hp_current)
            if str(reactor_id) == str(actor.id) and concentration_check:
                retaliation['concentration_check'] = deepcopy(concentration_check)
        incoming['target_state'] = {**previous, **target_state}
        target_state = incoming['target_state']
        if str(reactor_id) == str(target.id) and concentration_check:
            incoming['concentration_check'] = deepcopy(concentration_check)
    prompts = [get_turn_state(combat, entity.id).get('pending_indomitable') for entity in (actor, target) if entity]
    prompt = next((item for item in prompts if item and
        ((item.get('continuation') or {}).get('pending_hit') or {}).get('riposte_origin', {}).get('key') == origin['key']), None)
    response.update(target_state=target_state, actor_state=build_character_target_state(actor),
        turn_state=public_move_state(get_turn_state(combat, actor.id)), class_resources=dict(actor.class_resources or {}),
        reaction_prompt=prompt, pending_save=bool(prompt), dice_result=deepcopy(effect),
        combat_revision=combat_revision_after_commit(db, session))
    if movement is not None:
        response.update(movement_result=deepcopy(movement), pending_movement=bool(movement.get('pending_movement')),
            reaction_prompt=movement.get('reaction_prompt'), pending_save=bool(movement.get('pending_save')),
            entity_positions=dict(combat.entity_positions or {}), combat_over=bool(movement.get('combat_over')),
            outcome=movement.get('outcome'))
    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=str(actor.id),
        payload=origin['payload'], response=response)
