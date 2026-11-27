"""One optional reroll per original low weapon die, bound to a saved attack."""
from copy import deepcopy
from dataclasses import asdict
import re
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import roll_dice
from services.state_revision_service import atomic_combat_batch, commit_revisioned, combat_revision_after_commit

KEY = 'pending_weapon_dice'


class WeaponDicePending(Exception):
    def __init__(self, prompt):
        self.prompt = prompt
        super().__init__('weapon damage dice choice')


async def refresh_active_choice_response(db, session, response):
    """A later defense may have advanced the attack after this choice was saved."""
    attack_id = response.get('pending_attack_id')
    if not response.get('weapon_dice_choice') or not attack_id:
        return response
    key = f'damage:{attack_id}'
    root = combat_receipt(session, key)
    if not root or root.response is None:
        raise HTTPException(409, '本次攻击的详细回执已过期，请刷新战斗状态。')
    if root.combat_id != response.get('combat_id') or root.actor_character_id != response.get('actor_id'):
        raise HTTPException(409, '原攻击回执不匹配，请刷新战斗状态。')
    from services.enemy_active_weapon_absorb_service import require_waiting_replay
    await require_waiting_replay(db, session, key, root.response)
    return {**deepcopy(root.response), **{key: deepcopy(response[key]) for key in
        ('reaction_type', 'reaction_resolved', 'attack_roll_resumed', 'weapon_dice_choice')}}


def dice_entries(roll):
    return [{'index': index, 'value': value, 'critical': index >= len(roll.get('rolls', []))}
        for index, value in enumerate([*roll.get('rolls', []), *roll.get('critical_rolls', [])])]


def make_prompt(combat, actor, target_id, roll, sides):
    if roll.get('gwf_decided') or not any(d['value'] in (1, 2) for d in dice_entries(roll)):
        return None
    return {'trigger': 'weapon_damage_dice', 'can_react': True, 'pending_reaction_id': str(uuid4()),
        'combat_id': str(combat.id), 'reactor_character_id': str(actor.id), 'target_id': target_id,
        'reactor_name': actor.name, 'dice': dice_entries(roll), 'faces': sides,
        'context': '巨武器战斗：可以选择本次武器伤害中原值为1或2的骰子重掷一次，也可全部保留。新结果必须保留；不会重掷附加伤害，不消耗反应。',
        'options': [{'type': 'gwf_reroll', 'label': '重掷所选武器骰'}]}


def selected_dice(roll, req):
    """Validate a selection without rolling, including a cancelled old request."""
    selected = req.gwf_dice if req.reaction_type == 'gwf_reroll' else []
    entries = dice_entries(roll)
    allowed = {d['index'] for d in entries if d['value'] in (1, 2)}
    if (req.reaction_type not in {'gwf_reroll', 'decline'} or selected is None
            or len(selected) != len(set(selected)) or not set(selected).issubset(allowed)
            or roll.get('gwf_decided')):
        raise HTTPException(409, '只能选择本次原值为1或2的武器伤害骰，每颗最多重掷一次。')
    return selected


def choose_dice(roll, sides, req):
    original = deepcopy(roll)
    selected = selected_dice(original, req)
    entries = dice_entries(original)
    updated = deepcopy(original)
    updated['gwf_original_rolls'] = list(original.get('rolls', []))
    updated['critical_gwf_original_rolls'] = list(original.get('critical_rolls', []))
    history = []
    for index in sorted(selected):
        value = roll_dice(f'1d{sides}')['rolls'][0]
        critical = entries[index]['critical']
        offset = index - len(updated['rolls']) if critical else index
        updated['critical_rolls' if critical else 'rolls'][offset] = value
        history.append({'index': index, 'original': entries[index]['value'], 'result': value, 'critical': critical})
    updated.update(gwf_decided=True, gwf_rerolled=bool(history), gwf_choices=history,
        gwf_rerolls=[h for h in history if not h['critical']],
        critical_gwf_rerolls=[h for h in history if h['critical']])
    updated['total'] = max(0, sum(updated['rolls']) + updated.get('bonus', 0))
    return updated


def require_active_choice(session, combat, actor, pending, weapon_roll):
    if not (pending.get('weapon_profile') or {}).get('great_weapon_fighting') or is_ai_controlled(session, actor):
        return
    sides = int(re.search(r'd(\d+)', weapon_roll.damage_dice_expr).group(1))
    prompt = make_prompt(combat, actor, pending['target_id'], weapon_roll.damage_roll_result, sides)
    if not prompt:
        return
    state = get_turn_state(combat, actor.id)
    state['pending_attack'] = {**deepcopy(pending), 'gwf_weapon_roll': asdict(weapon_roll),
        'pending_damage': True, 'pending_save': True, 'pending_weapon_dice': True}
    state[KEY] = {**prompt, 'pending_attack_id': pending['pending_attack_id'], 'turn_token': turn_token(combat)}
    save_turn_state(combat, actor.id, state)
    raise WeaponDicePending(prompt)


async def pause_active_choice(db, *, session, combat, actor, pending, prompt):
    state = get_turn_state(combat, actor.id)
    narration = f'{actor.name}已掷出武器伤害，等待巨武器战斗逐骰选择；尚未扣除目标生命。'
    result = {'action': 'attack', 'actor_id': str(actor.id), 'target_id': pending['target_id'],
        'pending_attack_id': pending['pending_attack_id'], 'pending_damage': True, 'pending_weapon_dice': True,
        'reaction_prompt': prompt, 'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'turn_state': state, 'narration': narration,
        'dice_result': {'type': 'weapon_dice_pending', 'weapon_dice': prompt['dice']}}
    remember_combat_response(session, key=f"damage:{pending['pending_attack_id']}", combat_id=str(combat.id),
        actor_id=str(actor.id), payload={'pending_attack_id': pending['pending_attack_id']}, response=result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='weapon_dice_pending', actor_id=str(actor.id),
        narration=narration, reaction_prompt=prompt), db=db)
    return result


async def resolve_active_choice(db, *, session, combat, character, req):
    from services.combat_attack_damage_service import resolve_pending_attack_damage
    from services.combat_active_damage_service import stage_active_damage
    from api.combat.attack_rolls import finish_attack_damage
    from api.combat._shared import _has_ally_adjacent_to
    state = get_turn_state(combat, character.id)
    prompt, pending = state.get(KEY) or {}, deepcopy(state.get('pending_attack') or {})
    if (not prompt or req.pending_reaction_id != prompt.get('pending_reaction_id') or req.combat_id != str(combat.id)
            or req.pending_spell_id or prompt.get('turn_token') != turn_token(combat)
            or pending.get('pending_attack_id') != prompt.get('pending_attack_id')
            or req.target_id not in {None, pending.get('target_id')}):
        raise HTTPException(409, '武器伤害选择已变化，请刷新。')
    with atomic_combat_batch(db):
        from services.combat_attack_absence_service import attack_entities_available, cancel_unavailable_attack
        rolled = None
        if not await attack_entities_available(db, session, character, pending):
            result = cancel_unavailable_attack(db, session, combat, character, pending)
        else:
            saved = pending['gwf_weapon_roll']
            rolled = choose_dice(saved['damage_roll_result'], prompt['faces'], req)
            saved.update(damage_roll_result=rolled, damage_rolls=rolled['rolls'], crit_extra=sum(rolled.get('critical_rolls', [])),
                damage=max(0, sum(rolled['rolls']) + rolled.get('bonus', 0) + sum(rolled.get('critical_rolls', []))))
            state.pop(KEY)
            for flag in ('pending_damage', 'pending_save', 'pending_weapon_dice'):
                pending.pop(flag, None)
            state['pending_attack'] = pending
            save_turn_state(combat, character.id, state)
            resolution = await resolve_pending_attack_damage(db, session=session, combat=combat, player=character,
                attacker_entity_id=str(character.id), pending=pending, enemies=list((session.game_state or {}).get('enemies', [])),
                damage_values=None, has_ally_adjacent_to=_has_ally_adjacent_to)
            result = await stage_active_damage(db, session=session, combat=combat, character=character, pending=pending,
                resolution=resolution, origin={'key': f"damage:{pending['pending_attack_id']}", 'payload': {'pending_attack_id': pending['pending_attack_id']}})
            if result is None:
                result = await finish_attack_damage(db, session=session, combat=combat, player=character, pending=pending, damage_resolution=resolution)
        result = {**result, 'reaction_type': req.reaction_type, 'reaction_resolved': True,
            'attack_roll_resumed': True, 'weapon_dice_choice': rolled}
        from services.combat_active_aftermath_service import track_active_defense
        track_active_defense(combat, str(character.id), req)
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, None if result.get('combat_over') else combat,
        CombatUpdate(action='attack', actor_id=str(character.id), actor_name=character.name,
            reaction_type=req.reaction_type, reaction_resolved=True, attack_roll_resumed=True,
            **{key: result[key] for key in ('narration', 'target_id', 'target_name', 'target_new_hp',
                'target_state', 'actor_state', 'total_damage', 'damage_roll', 'dice_result', 'reaction_prompt',
                'reaction_effect', 'pending_attack_id', 'pending_defense', 'pending_counterspell',
                'pending_damage', 'pending_save', 'pending_concentration', 'pending_retaliation',
                'pending_after_damage', 'pending_pushing', 'pending_movement', 'combat_over', 'outcome') if key in result}), db=db)
    return result


def offer_movement_choice(session, combat, actor, context, attack, *, ready=None, hit_pending=None):
    from services.combat_movement_precision_service import FRAME, PROMPT
    profile = context['attack_attacker_derived'].get('_weapon_profile') or {}
    if not profile.get('great_weapon_fighting') or is_ai_controlled(session, actor) or not attack.attack_roll.get('hit'):
        return None
    sides = int(re.search(r'd(\d+)', profile['base_dice']).group(1))
    prompt = make_prompt(combat, actor, context['target_id'], attack.damage_roll, sides)
    if not prompt:
        return None
    owner = ready['_movement_owner_id'] if ready else context['target_id']
    depth = ready.get('_movement_depth', 0) if ready else context.get('movement_depth', 0)
    prompt.update(movement_owner_id=owner, maneuver_stage='gwf')
    state = get_turn_state(combat, actor.id)
    state[PROMPT] = prompt
    state['reaction_used'] = True
    state[FRAME] = {'pending_reaction_id': prompt['pending_reaction_id'], 'source': 'ready' if ready else 'opportunity',
        'movement_owner_id': owner, 'movement_depth': depth, 'maneuver_stage': 'gwf', 'turn_token': turn_token(combat),
        'context': deepcopy(context), 'attack_roll': deepcopy(attack.attack_roll),
        'hit_pending': deepcopy(hit_pending), 'rolled_attack': deepcopy(vars(attack)),
        **({'ready': deepcopy(ready)} if ready else {})}
    save_turn_state(combat, actor.id, state)
    return prompt


async def resolve_movement_choice(db, *, session, combat, character, req):
    from services.combat_movement_precision_service import FRAME, PROMPT
    from services.combat_movement_frame_service import movement_frame
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    frame, prompt = deepcopy(state.get(FRAME) or {}), state.get(PROMPT) or {}
    if (frame.get('maneuver_stage') != 'gwf' or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.pending_reaction_id != prompt.get('pending_reaction_id')
            or frame.get('pending_reaction_id') != req.pending_reaction_id or frame.get('turn_token') != turn_token(combat)
            or req.target_id not in {None, frame.get('context', {}).get('target_id')}
            or not movement_frame(combat, frame.get('movement_owner_id'), frame.get('movement_depth', 0))):
        raise HTTPException(409, '原准备／借机攻击的武器伤害选择已变化。')
    attack = frame['rolled_attack']
    before = attack['damage_roll']
    updated = choose_dice(before, prompt['faces'], req)
    # Recompute the weapon contribution before the zero floor; keep non-weapon riders intact.
    profile = frame['context']['attack_attacker_derived']['_weapon_profile']
    rider = (before.get('maneuver_damage') or {}).get('total', 0)
    attack['damage'] = max(0, sum(updated['rolls']) + sum(updated.get('critical_rolls', [])) + profile['modifier']
        + profile.get('dueling_bonus', 0) + rider)
    attack['damage_roll'] = updated
    frame['decision'] = req.reaction_type
    state[FRAME] = frame
    state.pop(PROMPT)
    save_turn_state(combat, character.id, state)
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'reaction_resolved': True, 'pending_reaction_id': req.pending_reaction_id,
        'narration': f'{character.name}完成巨武器战斗逐骰选择，继续原攻击。',
        'weapon_dice_choice': updated, 'turn_state': public_move_state(state),
        'dice_result': {'type': 'weapon_dice_choice', 'weapon_dice': updated}}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=result['narration'], dice_result=result['dice_result']))
    return result  # The existing movement parent resumes and commits this decision atomically.
