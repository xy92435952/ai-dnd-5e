"""AI commands sacrifice a real attack before continuing the same Attack action."""
from copy import deepcopy
from types import SimpleNamespace

from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state


def commanded_options(actor, friends, enemies, positions, grid_data):
    from services.combat_ai_bonus_maneuver_service import available_bonus
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_rally_service import can_perceive_rally
    from services.combat_ai_perception import visible_targets
    from services.combat_weapon_range_service import check_weapon_range
    from services.combat_ammunition_service import consume_attack_weapon_resource, character_melee_reach, choose_attack_weapon
    from services.combat_attack_roll_service import CombatAttackRollError
    from services.combat_charmed_service import is_charmed_by_target
    from services.combat_banishment_service import is_banished
    if is_banished(actor) or not available_bonus(actor, 'commanders'):
        return []
    combat = SimpleNamespace(entity_positions=positions, grid_data=grid_data or {})
    source = SimpleNamespace(**{**actor, 'conditions': actor.get('conditions') or []})
    options = []
    for ally in friends:
        if (str(ally['id']) == str(actor['id']) or is_banished(ally) or not ally.get('in_combat', True)
                or ally.get('hp_current', 0) <= 0 or not can_take_reaction(ally)
                or (ally.get('turn_state') or {}).get('reaction_used')
                or ally.get('current_plane', 'material') != actor.get('current_plane', 'material')
                or not can_perceive_rally(source, SimpleNamespace(**{**ally, 'conditions': ally.get('conditions') or []}), combat)):
            continue
        for target in visible_targets(ally, enemies, positions, grid_data):
            if is_banished(target) or target.get('current_plane', 'material') != ally.get('current_plane', 'material'):
                continue
            if is_charmed_by_target(ally.get('conditions') or [], ally.get('condition_durations') or {}, target['id']):
                continue
            for ranged in (False, True):
                if not check_weapon_range(positions.get(str(ally['id'])), positions.get(str(target['id'])), ranged,
                        weapon=choose_attack_weapon(ally.get('equipment'), is_ranged=ranged), melee_reach=character_melee_reach(ally))[0]:
                    continue
                probe = SimpleNamespace(equipment=deepcopy(ally.get('equipment') or {}),
                    class_resources=deepcopy(ally.get('class_resources') or {}))
                try:
                    consume_attack_weapon_resource(probe, is_ranged=ranged)
                except CombatAttackRollError:
                    continue
                options.append({'action_type': 'attack', 'attack_maneuver': 'commanders',
                    'maneuver_target_id': str(ally['id']), 'target_id': str(target['id']),
                    'commanders_is_ranged': ranged, 'move_first': False, 'action_name': None, 'spell_level': None,
                    '_score': 45, 'reason': f"让出一次攻击并支付附赠动作和优势骰，指挥{ally.get('name', '同伴')}攻击{target.get('name', '敌人')}，然后完成其余攻击"})
    return options


async def start_ai_command(db, *, session, combat, actor, decision, total_attacks, user_id):
    from models import Character, GameLog
    from services.character_roster import CharacterRoster
    from services.character_control_service import is_ai_controlled
    from services.combat_maneuver_service import resolve_maneuver, CombatManeuverError
    from services.combat_commanders_service import FRAME, resolve_commanders_attack, finish_commanders_reaction
    from services.combat_move_continuation_service import public_move_state
    from services.dnd_rules import get_effective_derived
    from services.weapon_bond_service import plane_of
    if actor is None or decision.get('_maneuver_spent') or decision.get('attack_maneuver') != 'commanders':
        return None
    combatants = {str(row['character_id']) for row in combat.turn_order or []}
    def observed(character):
        return {'id': str(character.id), 'name': character.name, 'char_class': character.char_class,
            'subclass': character.subclass, 'level': character.level, 'hp_current': character.hp_current,
            'derived': get_effective_derived(character), 'equipment': character.equipment or {},
            'class_resources': character.class_resources or {}, 'conditions': character.conditions or [],
            'condition_durations': character.condition_durations or {}, 'in_combat': str(character.id) in combatants,
            'turn_state': get_turn_state(combat, character.id), 'current_plane': plane_of(character, session)}
    friends = [observed(member) for member in await CharacterRoster(db, session).party()]
    enemies = [{**enemy, 'current_plane': plane_of(enemy, session)}
        for enemy in (session.game_state or {}).get('enemies', [])]
    candidates = commanded_options(observed(actor), friends, enemies, combat.entity_positions or {}, combat.grid_data or {})
    chosen = next((plan for plan in candidates if plan['maneuver_target_id'] == decision.get('maneuver_target_id')
        and plan['target_id'] == decision.get('target_id')
        and plan['commanders_is_ranged'] == bool(decision.get('commanders_is_ranged'))), None)
    if not chosen:
        return None
    try:
        resolution = await resolve_maneuver(db, session=session, combat=combat,
            maneuver_name='commanders', target_id=chosen['maneuver_target_id'])
    except CombatManeuverError:
        return None
    prompt = resolution.payload['reaction_prompt']
    key = f"ai-commanders:{prompt['pending_reaction_id']}"
    payload = {'pending_reaction_id': prompt['pending_reaction_id']}
    saved_decision = {**deepcopy(decision), '_maneuver_spent': True, '_commanders_origin': key}
    state = get_turn_state(combat, actor.id)
    state[FRAME].update(ai_turn=True, maneuver_origin={'key': key, 'payload': payload})
    state['ai_attack_continuation'] = {'target_id': decision['target_id'], 'decision': saved_decision,
        'reason': decision.get('reason', ''), 'attacks_completed': state['attacks_made'], 'total_attacks': total_attacks}
    save_turn_state(combat, actor.id, state)
    root = {**resolution.payload, 'actor_id': str(actor.id), 'attack_result': {}, 'damage': 0,
        'turn_state': public_move_state(state), 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number, 'combat_over': False, 'outcome': None,
        'player_can_react': True, 'entity_positions': deepcopy(combat.entity_positions)}
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(actor.id), payload=payload, response=root)
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=resolution.narration, dice_result=resolution.log_dice_result))
    ally = await db.get(Character, chosen['maneuver_target_id'])
    if is_ai_controlled(session, ally):
        from api.combat.schemas import ReactionRequest
        request = ReactionRequest(character_id=str(ally.id), combat_id=str(combat.id),
            pending_reaction_id=prompt['pending_reaction_id'], target_id=chosen['target_id'],
            reaction_type='commanders_ranged' if chosen['commanders_is_ranged'] else 'commanders_melee')
        async def execute(session_id, req, db, user_id):
            return await resolve_commanders_attack(db, session=session, combat=combat, character=ally, req=req)
        await finish_commanders_reaction(db, session_id=str(session.id), req=request, user_id=user_id,
            resolve_reaction=execute, internal=True)
        root = deepcopy(combat_receipt(session, key).response)
        root['player_can_react'] = bool(root.get('reaction_prompt'))
    return root


def command_result(session, decision):
    key = (decision or {}).get('_commanders_origin')
    record = combat_receipt(session, key) if key else None
    return deepcopy((record.response or {}).get('commanders_result')) if record else None


async def attach_command_result(db, session, result, decision):
    if result is None or not (summary := command_result(session, decision) or result.get('commanders_result')):
        return result
    from models import Character
    from api.combat.legendary_actions import _enemy_target_state
    from services.combat_temporary_hp_service import build_character_target_state
    effect = summary.get('reaction_effect') or {}
    states = {str(row.get('target_id')): row for row in result.get('target_results') or []}
    for identity in (summary.get('actor_id'), effect.get('target_id')):
        if not identity:
            continue
        enemy = next((enemy for enemy in (session.game_state or {}).get('enemies', []) if str(enemy['id']) == str(identity)), None)
        character = None if enemy else await db.get(Character, identity)
        if enemy is not None or character is not None:
            states[str(identity)] = _enemy_target_state(enemy) if enemy is not None else build_character_target_state(character)
    dice = {**(result.get('dice_result') or {}), 'commanders_result': summary}
    if result.get('attack_result'):
        dice.update(attack=result['attack_result'], damage=result.get('damage', 0))
    return {**result, 'commanders_result': summary, 'target_results': list(states.values()), 'dice_result': dice}
