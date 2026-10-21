"""Battle Master counterattack bound to one completed enemy melee miss."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.battle_master_service import battle_master_level, known_maneuvers
from services.character_control_service import character_operator
from services.combat_action_rules_service import can_take_reaction
from services.combat_ammunition_service import character_melee_reach
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_attack_maneuver_service import spend_declared_maneuver
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_charmed_service import is_charmed_by_target
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_direct_attack_service import prepare_direct_attack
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


async def offer_riposte(db, session, combat, character, *, attacker_id, attacker_name, attack, is_ranged, movement_owner_id=None):
    # Only callers which can suspend their enclosing action opt in.
    enemy = next((item for item in (session.game_state or {}).get('enemies', [])
        if str(item.get('id')) == str(attacker_id) and int(item.get('hp_current', 0) or 0) > 0), None)
    pending = {'attacker_id': str(attacker_id), 'attacker_name': attacker_name,
        'attack': deepcopy(attack), 'is_ranged': bool(is_ranged), 'turn_token': turn_token(combat)}
    option = riposte_option(character, combat, pending)
    if enemy is None or not option or not await character_operator(db, session, character):
        return None
    prompt = {**pending, 'pending_reaction_id': f'riposte_{uuid4().hex}', 'combat_id': str(combat.id),
        'trigger': 'melee_attack_missed', 'can_react': True, 'reactor_character_id': str(character.id),
        'reactor_name': character.name, 'target_id': str(attacker_id), 'options': [option],
        'context': f'{attacker_name} 的近战攻击未命中你。可消耗反应和1枚优势骰立即还击，也可以保留资源。'}
    if movement_owner_id:
        prompt['movement_owner_id'] = str(movement_owner_id)
    state = get_turn_state(combat, character.id)
    state[PENDING_RIPOSTE] = prompt
    save_turn_state(combat, character.id, state)
    return prompt


async def resolve_riposte(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    pending = state.get(PENDING_RIPOSTE) or {}
    if (not pending or pending.get('pending_reaction_id') != req.pending_reaction_id
            or str(combat.id) != req.combat_id or pending.get('turn_token') != turn_token(combat)
            or req.reaction_type not in {'riposte', 'decline'}
            or (req.target_id is not None and str(req.target_id) != pending['attacker_id'])):
        raise HTTPException(409, '反击触发事件已改变，请刷新战斗。')
    enemies = deepcopy((session.game_state or {}).get('enemies', []))
    target = next((item for item in enemies if str(item.get('id')) == pending['attacker_id']), None)
    effect = {'type': 'reaction', 'reaction_type': req.reaction_type, 'trigger_attack': pending['attack'],
        'target_id': pending['attacker_id']}
    target_state = None
    dice = None
    if req.reaction_type == 'riposte':
        if not target or int(target.get('hp_current', 0) or 0) <= 0 or not riposte_option(character, combat, pending):
            raise HTTPException(409, '当前已无法反击该攻击者，可以放弃本次反应。')
        maneuver = spend_declared_maneuver(character, 'riposte')
        # Spend before the attack; a miss still costs both resources. No Attack
        # action or attack in the character's own turn is consumed by this hit.
        state['reaction_used'] = True
        state.pop(PENDING_RIPOSTE)
        save_turn_state(combat, character.id, state)
        try:
            attack = await prepare_direct_attack(db, combat=combat, player=character, player_id=str(character.id),
                target_id=pending['attacker_id'], enemies=enemies, is_ranged=False, session=session,
                reaction_attack=True, attack_maneuver=maneuver)
        except CombatAttackRollError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        if attack.attack_result['hit']:
            _, _, target_state = await apply_attack_damage_to_target(db, session_id=str(session.id),
                session=session, enemies=enemies, target_id=attack.target_id, target_is_enemy=True,
                damage=attack.damage, is_critical=bool(attack.attack_result.get('is_crit')),
                attacker_id=str(character.id))
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        effect.update(attack=attack.attack_result, damage=attack.damage, raw_damage=attack.raw_damage,
            damage_type=attack.damage_type, damage_components=list(attack.damage_components),
            damage_roll=attack.damage_roll, riposte=attack.maneuver_damage,
            maneuver=maneuver, superiority_dice_remaining=character.class_resources['superiority_dice_remaining'])
        attack_dice = [attack.attack_result['d20']]
        if attack.attack_result.get('other_roll') is not None:
            attack_dice.append(attack.attack_result['other_roll'])
        dice = {'faces': 20, 'result': attack.attack_result['d20'], 'rolls': attack_dice,
            'count': len(attack_dice), 'label': '反击攻击检定'}
        narration = (f'{character.name} 使用反击，命中 {attack.target_name}，造成 {attack.damage} 点伤害。'
            if attack.attack_result['hit'] else f'{character.name} 使用反击，但未命中 {attack.target_name}。')
    else:
        state.pop(PENDING_RIPOSTE)
        save_turn_state(combat, character.id, state)
        narration = f'{character.name} 放弃本次反击，保留反应和优势骰。'
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
        enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
    db.add(GameLog(session_id=session.id, role='player', content=narration, log_type='combat', dice_result=effect))
    response = {'action': 'reaction', 'actor_id': str(character.id), 'combat_id': str(combat.id),
        'combat_revision': combat_revision_after_commit(db, session), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'reaction_prompt': None,
        'pending_save': False, 'narration': narration, 'reaction_effect': effect, 'dice_result': effect,
        'dice_roll': dice, 'turn_state': get_turn_state(combat, character.id), 'target_state': target_state,
        'actor_state': build_character_target_state(character), 'class_resources': dict(character.class_resources or {}),
        'combat_over': over, 'outcome': outcome}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        actor_name=character.name, narration=narration, reaction_type=req.reaction_type, reaction_effect=effect,
        target_state=target_state, actor_state=response['actor_state'], dice_result=effect,
        combat_over=over, outcome=outcome), db=db)
    return response
