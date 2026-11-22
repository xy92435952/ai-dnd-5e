"""Eldritch Knight's optional teleport during an Action Surge turn."""
from sqlalchemy.orm.attributes import flag_modified

from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_class_feature_service import CombatClassFeatureError, CombatClassFeatureResult
from services.combat_core_spell_service import apply_core_spell, validate_teleport
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_hazard_decision_service import hazard_with_choice
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived, get_effective_hp_max, get_temporary_hp


def arcane_charge_error(character, turn_state):
    if not get_effective_derived(character).get('subclass_effects', {}).get('arcane_charge'):
        return '奥能冲锋需要至少15级奥法骑士。'
    if not turn_state.get('action_surge_used_this_turn'):
        return '请先在本回合使用动作如潮。'
    if turn_state.get('arcane_charge_used'):
        return '本次动作如潮的瞬移已经使用。'
    # The extra action is promoted only when the original action finishes.
    if (not turn_state.get('additional_actions_remaining') and turn_state.get('actions_completed', 0)
            and turn_state.get('attacks_made', 0) and not turn_state.get('action_used')):
        return '请先完成额外攻击动作，再进行瞬移。'
    return None


async def resolve_arcane_charge(db, *, session, player, combat, turn_state, destination, command=None):
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise CombatClassFeatureError(exc.status_code, exc.detail) from exc
    error = arcane_charge_error(player, turn_state)
    if error:
        raise CombatClassFeatureError(400, error)
    validate_teleport(caster=player, caster_id=player.id, positions=combat.entity_positions or {},
        grid=combat.grid_data or {}, destination=destination)
    enemies = list((session.game_state or {}).get('enemies') or [])
    effect = await apply_core_spell(db, kind='teleport', caster_id=str(player.id), spell_level=0,
        enemies=enemies, target_ids=[], session=session, combat=combat, destination=destination)
    if effect.enemies_changed:
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    turn_state['arcane_charge_used'] = True
    save_turn_state(combat, player.id, turn_state)
    point = combat.entity_positions[str(player.id)]
    narration = f'{player.name}借动作如潮瞬移至({point["x"]}, {point["y"]})，不消耗移动力，不触发借机攻击。'
    # The teleport and its cost are final; only the destination's hazard waits.
    hazard, prompt = await hazard_with_choice(db, session=session, combat=combat,
        entity_id=str(player.id), position=point, continuation={'source': 'arcane_charge',
            'feature_request': command, 'feature_narration': narration})
    turn_state = get_turn_state(combat, player.id)
    if hazard:
        narration += hazard_result_to_log_text(hazard)
    if prompt:
        narration += ('已到达落点，等待处理环境元素伤害。' if prompt.get('trigger') == 'hazard_absorb'
                      else '已到达落点，等待环境豁免选择。')
    from services.combat_move_continuation_service import public_move_state
    return CombatClassFeatureResult(narration=narration, dice_roll=None, turn_state=public_move_state(turn_state),
        class_resources=dict(player.class_resources or {}), character_class='Fighter',
        hp_max=get_effective_hp_max(player), temporary_hp=get_temporary_hp(player), target=player,
        effects={**effect.dice_detail, 'hazard_result': hazard}, reaction_prompt=prompt)
