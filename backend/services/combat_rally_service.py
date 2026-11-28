"""Rally: a bonus action that grants an aware companion non-stacking temporary HP."""
from sqlalchemy.orm.attributes import flag_modified

from services.battle_master_service import battle_master_level
from services.character_roster import CharacterRoster
from services.combat_core_spell_service import sight_blocked
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_maneuver_service import CombatManeuverError, ManeuverResolution
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived, get_temporary_hp, grant_temporary_hp, normalize_conditions, roll_dice


def can_perceive_rally(actor, target, combat):
    from services.combat_banishment_service import is_banished
    if is_banished(actor) or is_banished(target):
        return False
    conditions = set(normalize_conditions(target.conditions or []))
    if target.hp_current <= 0 or conditions & {'unconscious', 'dead', 'petrified'}:
        return False
    positions = combat.entity_positions or {}
    origin, destination = positions.get(str(actor.id)), positions.get(str(target.id))
    if not origin or not destination:
        return False
    source_conditions = set(normalize_conditions(actor.conditions or []))
    grid = combat.grid_data or {}
    can_see = not ('blinded' in conditions or source_conditions & {'invisible', 'hidden'}
        or sight_blocked(grid, origin, destination))
    sound_blocked = any(isinstance(grid.get(cell['cell']), dict) and grid[cell['cell']].get('blocks_sound')
        for cell in build_movement_path_cells(origin, destination))
    can_hear = not ('deafened' in conditions or 'silenced' in conditions or 'silenced' in source_conditions or sound_blocked)
    return can_see or can_hear


async def resolve_rally(db, *, session, combat, actor, target_id):
    state = get_turn_state(combat, actor.id)
    from services.combat_action_rules_service import slow_action_error
    if error := slow_action_error(actor, state, 'bonus'):
        raise CombatManeuverError(400, error)
    if state.get('bonus_action_used'):
        raise CombatManeuverError(400, '本回合的附赠动作已经使用。')
    party = await CharacterRoster(db, session).party()
    target = next((member for member in party if str(member.id) == str(target_id)), None)
    if not target or str(target.id) == str(actor.id):
        raise CombatManeuverError(400, '振奋需要选择一名友方同伴。')
    if not any(str(entry.get('character_id')) == str(target.id) for entry in combat.turn_order or []):
        raise CombatManeuverError(400, '同伴必须在本次战斗中。')
    if not can_perceive_rally(actor, target, combat):
        raise CombatManeuverError(400, '同伴必须能够看见或听见你。')

    level = battle_master_level(actor)
    die = 'd8' if level < 10 else 'd10' if level < 18 else 'd12'
    value = roll_dice(die)['total']
    modifier = get_effective_derived(actor).get('ability_modifiers', {}).get('cha', 0)
    amount = max(0, value + modifier)
    before = get_temporary_hp(target)
    from services.character_control_service import is_ai_controlled
    choosing = before > 0 and amount > 0 and not is_ai_controlled(session, target)
    if not choosing and amount > before:
        grant_temporary_hp(target, amount, source='rally')
        flag_modified(target, 'class_resources')
        flag_modified(target, 'condition_durations')
    target_state = build_character_target_state(target)
    target_state.update(temporary_hp_before=before, temporary_hp_after=get_temporary_hp(target),
        temporary_hp_granted=amount if not choosing and amount > before else 0,
        temporary_hp_rule='recipient_choice' if choosing else 'keep_higher',
        reason='awaiting_recipient' if choosing else None if amount > before else 'existing_temporary_hp_higher_or_equal')
    resources = dict(actor.class_resources or {})
    resources['superiority_dice_remaining'] -= 1
    actor.class_resources = resources
    flag_modified(actor, 'class_resources')
    state['bonus_action_used'] = True
    save_turn_state(combat, actor.id, state)
    narration = f'{actor.name}振奋了{target.name}：优势骰{value}{modifier:+d}，临时生命值为{max(before, amount)}（不叠加，保留较高值）。'
    log = {'type': 'maneuver', 'maneuver': 'rally', 'actor_id': str(actor.id),
        'target_id': str(target.id), 'target_name': target.name, 'target_state': target_state,
        'superiority_die': die, 'superiority_die_roll': value, 'charisma_modifier': modifier}
    payload = {**log, 'action': 'maneuver', 'actor': actor.name, 'actor_name': actor.name,
        'class_resources': resources, 'turn_state': state, 'dice_remaining': resources['superiority_dice_remaining'],
        'dice_result': log, 'special_action': log, 'narration': narration,
        'dice_roll': {'faces': int(die[1:]), 'rolls': [value], 'count': 1, 'result': value, 'label': '振奋优势骰'}}
    if choosing:
        from services.combat_rally_choice_service import offer_rally_choice
        narration = f'{actor.name}振奋了{target.name}，掷出{amount}点临时生命；等待同伴选择保留旧池或替换，不叠加。'
        payload['narration'] = narration
        payload.update(pending_maneuver=True, reaction_prompt=offer_rally_choice(
            combat, actor, target, amount, payload))
    return ManeuverResolution(narration=narration, payload=payload, log_dice_result=log)
