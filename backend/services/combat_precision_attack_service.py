"""Resolve a saved weapon-attack maneuver choice before its damage."""
from copy import deepcopy
from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.battle_master_service import battle_master_level, known_maneuvers
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_command_service import remember_combat_response
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import roll_dice
from services.state_revision_service import commit_revisioned, combat_revision_after_commit


def offer_precision_attack(character, combat, pending, *, origin):
    roll = pending['attack_roll']
    if (roll.get('hit') or roll.get('is_fumble') or pending.get('maneuver')
            or 'precision' not in known_maneuvers(character)
            or (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0):
        return None
    prompt = {'trigger': 'weapon_attack_roll', 'resolution_stage': 'before_attack_effect',
        'can_react': True, 'pending_reaction_id': f"precision_{pending['pending_attack_id']}",
        'combat_id': str(combat.id), 'reactor_character_id': str(character.id), 'reactor_name': character.name,
        'target_id': pending['target_id'], 'pending_attack_id': pending['pending_attack_id'],
        'context': f"攻击总值{roll['attack_total']}，未达到AC{roll['target_ac']}。是否使用精准攻击？",
        'options': [{'type': 'precision_attack', 'label': '精准攻击', 'character_id': str(character.id),
            'cost': '消耗1枚优势骰；不消耗额外动作或反应'}]}
    pending['maneuver_prompt'] = prompt
    pending['attack_origin'] = deepcopy(origin)
    return prompt


async def resolve_precision_attack(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    pending = deepcopy(state.get('pending_attack') or {})
    prompt = pending.get('maneuver_prompt') or {}
    offered = any(option.get('type') == req.reaction_type and
        (str(option['target_id']) == str(req.target_id) if option.get('target_id') else req.target_id in {None, pending.get('target_id')})
        and (option.get('maneuver_distance_ft') == req.maneuver_distance_ft)
        and (option.get('maneuver_item_key') == req.maneuver_item_key)
        for option in prompt.get('options', []))
    declining = req.reaction_type == 'decline' and req.target_id in {None, pending.get('target_id')}
    if (prompt.get('pending_reaction_id') != req.pending_reaction_id or req.combat_id != str(combat.id)
            or pending.get('turn_token') != turn_token(combat)
            or req.pending_spell_id or not (offered or declining)):
        raise HTTPException(409, '本次攻击的战技选择已经改变，请刷新。')
    dice = None
    save_prompt = None
    if req.reaction_type == 'precision_attack':
        if 'precision' not in known_maneuvers(character) or pending.get('maneuver'):
            raise HTTPException(400, '本次攻击不能使用精准攻击。')
        resources = dict(character.class_resources or {})
        if resources.get('superiority_dice_remaining', 0) <= 0:
            raise HTTPException(400, '没有剩余优势骰。')
        level = battle_master_level(character)
        die = '1d8' if level < 10 else '1d10' if level < 18 else '1d12'
        value = roll_dice(die)['total']
        resources['superiority_dice_remaining'] -= 1
        character.class_resources = resources
        flag_modified(character, 'class_resources')
        roll = pending['attack_roll']
        info = {'name': 'precision', 'die': die, 'roll': value, 'original_total': roll['attack_total']}
        roll['attack_total'] += value
        roll['hit'] = not roll.get('is_fumble') and (bool(roll.get('is_crit')) or roll['attack_total'] >= roll['target_ac'])
        roll['precision_attack'] = info
        if roll['hit'] and roll.get('critical_on_hit'):
            roll['is_crit'], roll['forced_crit'] = True, roll['critical_on_hit']
        pending['hit'], pending['maneuver'] = roll['hit'], info
        pending['is_crit'] = bool(roll.get('is_crit'))
        dice = {'faces': int(die[2:]), 'count': 1, 'rolls': [value], 'result': value, 'label': '精准攻击优势骰'}
    elif req.reaction_type == 'maneuvering_attack':
        from services.combat_maneuvering_service import choose_maneuvering_attack
        await choose_maneuvering_attack(db, session=session, combat=combat, character=character,
            pending=pending, target_id=req.target_id)
    elif req.reaction_type == 'distracting_attack':
        from services.combat_hit_maneuver_service import choose_distracting_attack
        choose_distracting_attack(character, pending)
    elif req.reaction_type == 'sweeping_attack':
        from services.combat_hit_maneuver_service import choose_sweeping_attack
        await choose_sweeping_attack(db, session=session, combat=combat, character=character, pending=pending, target_id=req.target_id)
    elif req.reaction_type in {'trip_attack', 'goading_attack', 'menacing_attack', 'pushing_attack', 'disarm_attack'}:
        from services.combat_hit_maneuver_service import choose_saving_maneuver
        save_prompt = await choose_saving_maneuver(db, session=session, combat=combat, character=character,
            pending=pending, name=req.reaction_type.removesuffix('_attack'), distance_ft=req.maneuver_distance_ft,
            item_key=req.maneuver_item_key)
    origin = pending.pop('attack_origin')
    if req.reaction_type == 'sweeping_attack' and origin.get('kind') is None:
        pending['_sweeping_maneuver_origin'] = {'key': f'reaction:{req.pending_reaction_id}',
            'payload': reaction_command_payload(req), 'attack': origin}
    if req.reaction_type == 'pushing_attack' and origin.get('kind') is None:
        pending['_pushing_maneuver_origin'] = {'key': f'reaction:{req.pending_reaction_id}',
            'actor_id': str(character.id), 'payload': reaction_command_payload(req)}
    pending.pop('maneuver_prompt', None)
    defense_prompt = None
    riposte_prompt = None
    from services.combat_active_hit_service import stage_active_hit, save_active_attack
    if req.reaction_type == 'precision_attack' and pending['hit']:
        defense_prompt, _ = await stage_active_hit(db, session=session, combat=combat, character=character,
            pending=pending, origin=origin, receipts=[{'key': f'reaction:{req.pending_reaction_id}',
                'payload': reaction_command_payload(req)}])
    enemy_shield = pending.pop('_enemy_shield_effect', None)
    enemy_shield_narration = pending.pop('_enemy_shield_narration', '')
    counterspell_waiting = bool(pending.get('pending_counterspell'))
    if not pending['hit']:
        from services.combat_active_miss_service import stage_active_miss
        riposte_prompt = await stage_active_miss(db, session=session, combat=combat, character=character,
            pending=pending, origin=origin, receipts=[{'key': f'reaction:{req.pending_reaction_id}',
                'payload': reaction_command_payload(req)}])
    state = get_turn_state(combat, character.id)  # A self-targeted save may have installed a prompt.
    if pending['hit']:
        state['pending_attack'] = pending
    else:
        state.pop('pending_attack', None)
    state = save_active_attack(combat, character.id, state, pending)
    roll = pending['attack_roll']
    narration = f"{character.name}的攻击{'命中' if pending['hit'] else '未命中'}（{roll['attack_total']} vs AC{roll['target_ac']}）。"
    if req.reaction_type == 'maneuvering_attack':
        narration += f"已选择机动攻击；伤害结算后由{pending['maneuver']['beneficiary_name']}选择移动。"
    elif req.reaction_type == 'distracting_attack':
        narration += '已选择扰乱攻击，等待伤害结算。'
    elif req.reaction_type == 'sweeping_attack':
        narration += f"已选择横扫{pending['maneuver']['target_name']}，等待伤害结算。"
    elif req.reaction_type in {'trip_attack', 'goading_attack', 'menacing_attack', 'pushing_attack', 'disarm_attack'}:
        from services.combat_maneuver_save_service import SAVE_MANEUVERS
        label = SAVE_MANEUVERS[req.reaction_type.removesuffix('_attack')][0]
        narration += f'已选择{label}，' + ('等待目标选择豁免。' if save_prompt else '等待伤害结算。')
    result = {**deepcopy(roll), 'action': 'attack_roll', 'attack_maneuver_resolved': True,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'pending_attack_id': pending['pending_attack_id'], 'pending_attack': state.get('pending_attack'),
        'attacker_name': character.name, 'actor_id': str(character.id), 'target_id': pending['target_id'],
        'target_name': pending['target_name'], 'damage_dice': pending['damage_dice'],
        'class_resources': dict(character.class_resources or {}), 'turn_state': state,
        'attacks_made': state.get('attacks_made', 0), 'attacks_max': state.get('attacks_max', 1),
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'reaction_prompt': None, 'pending_maneuver': False,
        'narration': narration, 'dice_roll': dice,
        'maneuver': pending.get('maneuver'),
        'pending_save': bool(save_prompt or defense_prompt or riposte_prompt), 'pending_defense': bool(defense_prompt),
        'pending_riposte': bool(riposte_prompt),
        **({'pending_counterspell': counterspell_waiting} if counterspell_waiting or enemy_shield else {}),
        **({'reaction_effect': enemy_shield} if enemy_shield else {}),
        'dice_result': {'type': 'attack_maneuver', 'attack': deepcopy(roll), 'maneuver': pending.get('maneuver'),
            **({'reaction_effect': enemy_shield} if enemy_shield else {})}}
    if save_prompt and str(save_prompt['reactor_character_id']) == str(character.id):
        from services.combat_maneuver_save_service import public_save_prompt
        result['reaction_prompt'] = public_save_prompt(save_prompt)
    if defense_prompt:
        result['reaction_prompt'] = defense_prompt
        result['narration'] += (' 敌方已施放护盾术，等待反制。' if counterspell_waiting
            else ' 等待目标选择护盾术。')
    elif enemy_shield:
        result['narration'] += ' ' + enemy_shield_narration
    if riposte_prompt:
        result['reaction_prompt'] = riposte_prompt
        result['narration'] += ' 等待目标选择是否反击。'
    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=str(character.id),
        payload=origin['payload'], response=result)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat',
        content=result['narration'], dice_result=result['dice_result']))
    await commit_revisioned(db, session,
        session_changed=bool(req.reaction_type == 'disarm_attack' or counterspell_waiting or enemy_shield),
        combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='attack_roll', actor_id=str(character.id),
        actor_name=character.name, target_id=pending['target_id'], target_name=pending['target_name'],
        attack_result=roll, narration=result['narration'], dice_result=result['dice_result'],
        class_resources=dict(character.class_resources or {}), reaction_prompt=defense_prompt or riposte_prompt,
        pending_riposte=bool(riposte_prompt),
        **({'pending_counterspell': counterspell_waiting} if counterspell_waiting or enemy_shield else {}),
        **({'reaction_effect': enemy_shield} if enemy_shield else {})), db=db)
    return result
