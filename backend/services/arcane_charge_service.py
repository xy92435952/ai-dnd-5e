"""Eldritch Knight's optional teleport during an Action Surge turn."""
from sqlalchemy.orm.attributes import flag_modified

from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_class_feature_service import CombatClassFeatureError, CombatClassFeatureResult
from services.combat_core_spell_service import apply_combat_teleport, validate_teleport
from services.combat_fall_move_service import TRIGGER as FALL_TRIGGER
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


def charge_destination(player, combat, destination):
    """Resolve XY on the battlefield's authored drop or the actor's current layer."""
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    point = validate_teleport(caster=player, caster_id=player.id, positions=positions,
        grid=grid, destination=destination)
    origin_height = positions[str(player.id)].get('z', 0)
    drop = (grid.get('_authored_fall_cells') or {}).get(f'{point["x"]}_{point["y"]}')
    height = origin_height if drop is None else drop.get('fall_from_z_ft')
    if any(type(value) not in (int, float) or not 0 <= value <= 10000 for value in (origin_height, height)):
        raise CombatClassFeatureError(400, '无法确认奥能冲锋的落点高度。')
    if abs(origin_height - height) > 30:
        raise CombatClassFeatureError(400, '瞬移落点必须在自身 30 尺内。')
    return {**point, 'z': height} if height else point


async def resolve_arcane_charge(db, *, session, player, combat, turn_state, destination, command=None,
                                receipt_key=None):
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise CombatClassFeatureError(exc.status_code, exc.detail) from exc
    error = arcane_charge_error(player, turn_state)
    if error:
        raise CombatClassFeatureError(400, error)
    point = charge_destination(player, combat, destination)
    enemies = list((session.game_state or {}).get('enemies') or [])
    effect = await apply_combat_teleport(db, caster_id=player.id, point=point, enemies=enemies,
        session=session, combat=combat, include_altitude=True)
    if effect.enemies_changed:
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    turn_state['arcane_charge_used'] = True
    save_turn_state(combat, player.id, turn_state)
    point = combat.entity_positions[str(player.id)]
    narration = f'{player.name}借动作如潮瞬移至({point["x"]}, {point["y"]})，不消耗移动力，不触发借机攻击。'
    # Only the consequences of the placed destination can suspend the command.
    from services.arcane_charge_fall_service import begin_charge_fall
    handled, hazard, prompt = await begin_charge_fall(db, session=session, combat=combat,
        character=player, position=point, feature_key=receipt_key, feature_request=command,
        feature_narration=narration)
    if not handled:
        hazard, prompt = await hazard_with_choice(db, session=session, combat=combat,
            entity_id=str(player.id), position=point, continuation={'source': 'arcane_charge',
                'feature_request': command, 'feature_narration': narration})
    turn_state = get_turn_state(combat, player.id)
    if hazard and hazard.get('protected'):
        narration += f'{player.name}在羽落术保护下缓慢下降。'
    elif hazard:
        narration += hazard_result_to_log_text(hazard)
    if prompt:
        narration += {
            'hazard_absorb': '已到达落点，等待处理环境元素伤害。',
            FALL_TRIGGER: '已到达落差，等待羽落术反应。',
        }.get(prompt.get('trigger'), '已结算坠落伤害，等待专注豁免。' if handled else '已到达落点，等待环境豁免选择。')
    from services.combat_move_continuation_service import public_move_state
    return CombatClassFeatureResult(narration=narration, dice_roll=None, turn_state=public_move_state(turn_state),
        class_resources=dict(player.class_resources or {}), character_class='Fighter',
        hp_max=get_effective_hp_max(player), temporary_hp=get_temporary_hp(player), target=player,
        effects={**effect.dice_detail, 'hazard_result': hazard}, reaction_prompt=prompt)
