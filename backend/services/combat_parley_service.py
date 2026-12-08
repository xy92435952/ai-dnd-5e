"""Resolve morale and surrender from the committed roster and served dice."""
from math import isfinite

from fastapi import HTTPException

from schemas.enemy_behavior import behavior_profile
from services.character_roster import CharacterRoster
from services.combat_banishment_service import is_banished
from services.combat_core_spell_service import sight_blocked
from services.combat_enemy_damage_service import apply_enemy_injury
from services.combat_grid_service import chebyshev_distance
from services.combat_prop_service import character_roll_view
from services.dnd_rules import get_incapacitating_reasons, roll_skill_check
from services.world_entity_reconciliation import enemy_is_combatant, enemy_life_state

UNYIELDING = {'construct', 'undead', 'ooze', '构装体', '不死生物', '泥怪'}
LANGUAGE_REQUIRED = {'beast', 'monstrosity', '野兽', '怪兽', '异怪'}


def _maximum(enemy):
    return int(enemy.get('hp_max') or (enemy.get('derived') or {}).get('hp_max') or 1)


def _challenge(enemy):
    value = enemy.get('cr', enemy.get('challenge_rating', enemy.get('level', 0)))
    try:
        if isinstance(value, str) and '/' in value:
            numerator, denominator = value.split('/', 1)
            value = float(numerator) / float(denominator)
        else:
            value = float(value or 0)
        return max(0, min(6, int(value // 2))) if isfinite(value) else 0
    except (ValueError, ZeroDivisionError, TypeError, OverflowError):
        return 0


def parley_dc(target, enemies, standing_party):
    hp = int(target['hp_current'])
    maximum = _maximum(target)
    wisdom = (target.get('derived') or {}).get('ability_modifiers', {}).get('wis')
    if wisdom is None:
        wisdom = (int((target.get('ability_scores') or {}).get('wis', 10)) - 10) // 2
    losses = any(enemy_life_state(enemy) in {'dead', 'unconscious', 'stable', 'surrendered'} for enemy in enemies)
    active = sum(enemy_is_combatant(enemy) and not is_banished(enemy) for enemy in enemies)
    breakdown = {
        'base': 12, 'wisdom': max(0, int(wisdom)), 'challenge': _challenge(target),
        'injury': -5 if hp <= max(1, maximum // 4) else -3 if hp <= maximum // 2 else 0,
        'pressure': -2 if losses or standing_party > active else 0,
        'resolve': 4 if hp >= maximum and not losses else 0,
    }
    return max(8, min(24, sum(breakdown.values()))), breakdown


def surrender_refusal(enemy, approach):
    kind = str(enemy.get('type') or '').strip().lower()
    behavior = behavior_profile(enemy)
    if kind in UNYIELDING or behavior['never_surrender'] or behavior['archetype'] == 'mindless':
        return '该敌人没有可动摇的士气，或会战斗到底。'
    if approach == 'persuade' and kind in LANGUAGE_REQUIRED and not enemy.get('languages'):
        return '该敌人没有可理解交涉的语言。'
    return None


def _leader(enemy):
    return behavior_profile(enemy)['archetype'] == 'leader' or enemy.get('tactical_role') in {'boss', 'leader'} or bool(enemy.get('legendary_actions'))


def _same_faction(first, second):
    return (first.get('faction') or first.get('side') or 'enemy') == (second.get('faction') or second.get('side') or 'enemy')


async def resolve_parley(db, session, combat, actor, req):
    positions = combat.entity_positions or {}
    origin = positions.get(str(actor.id))
    if not origin or is_banished(actor):
        raise HTTPException(400, '行动者不在这个战场。')
    enemies = list((session.game_state or {}).get('enemies') or [])
    present = [enemy for enemy in enemies if str(enemy['id']) in positions and not is_banished(enemy)]
    eligible = [enemy for enemy in present if enemy_is_combatant(enemy)
        and not get_incapacitating_reasons(enemy) and not sight_blocked(combat.grid_data or {}, origin, positions[str(enemy['id'])])]
    if req.target_id is not None:
        target = next((enemy for enemy in eligible if str(enemy['id']) == req.target_id), None)
    else:
        target = min(eligible, key=lambda enemy: chebyshev_distance(origin, positions[str(enemy['id'])]), default=None)
    if target is None:
        raise HTTPException(400, '没有可交涉的在场敌人。')
    refusal = surrender_refusal(target, req.approach)
    if refusal:
        raise HTTPException(400, refusal)
    standing = sum(str(char.id) in positions and not get_incapacitating_reasons(char) and not is_banished(char)
                   for char in await CharacterRoster(db, session).present_party())
    dc, breakdown = parley_dc(target, [enemy for enemy in enemies if enemy in present or not enemy_is_combatant(enemy)], standing)
    skill = 'intimidation' if req.approach == 'intimidate' else 'persuasion'
    check = roll_skill_check(character_roll_view(actor), skill, dc)
    submitted = []
    states = []
    if check['success']:
        submitted.append(target)
        if (req.approach == 'intimidate' and req.target_id is None) or _leader(target):
            submitted.extend(enemy for enemy in eligible if enemy is not target and not _leader(enemy)
                and _same_faction(target, enemy) and not surrender_refusal(enemy, req.approach)
                and int(enemy['hp_current']) <= max(1, _maximum(enemy) // 4))
        for enemy in submitted:
            enemy.update(surrendered=True, dead=False, life_state='surrendered')
            result = await apply_enemy_injury(db, session=session, combat=combat, enemies=enemies, enemy=enemy, damage=0)
            states.append(result['target_state'])
    names = [enemy.get('name') or '敌人' for enemy in submitted]
    target_name = target.get('name') or '敌人'
    outcome = '、'.join(names) + ' 放下武器。' if names else f'{target_name} 拒绝停火。'
    return {'narration': f"{actor.name}{'威吓' if req.approach == 'intimidate' else '说服'} {target_name}，{outcome}",
        'target_id': str(target['id']), 'target_name': target_name, 'target_state': states[0] if states else None,
        'target_states': states, 'surrendered_names': names,
        'dice_result': {'kind': 'parley', 'approach': req.approach, 'target_id': str(target['id']),
            'argument': req.argument.strip(), 'dc_breakdown': breakdown, **check}}
