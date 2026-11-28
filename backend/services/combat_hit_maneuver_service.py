"""Hit-time maneuvers keep the original attack and damage receipt."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.battle_master_service import known_maneuvers
from services.combat_ammunition_service import character_melee_reach
from services.combat_attack_targeting_service import resolve_attack_target, get_target_conditions
from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import get_cover_analysis
from services.dnd_rules import normalize_conditions, is_dead


# The project ruling for a fresh Shield on an enemy secondary target is pending.
ENEMY_SWEEP_SHIELD_POLICY = None


async def sweeping_targets(db, *, session, combat, character, pending):
    if pending.get('is_ranged') or not pending.get('hit'):
        return []
    positions = combat.entity_positions or {}
    origin, primary = positions.get(str(character.id)), positions.get(str(pending['target_id']))
    if origin is None or primary is None:
        return []
    reach = pending.get('weapon_reach_ft', character_melee_reach(character))
    enemies = (session.game_state or {}).get('enemies') or []
    targets = []
    for entry in combat.turn_order or []:
        identity = str(entry.get('character_id'))
        position = positions.get(identity)
        if identity in {str(character.id), str(pending['target_id'])} or position is None:
            continue
        if chebyshev_distance(primary, position) > 1 or chebyshev_distance(origin, position) * 5 > reach:
            continue
        if get_cover_analysis(combat.grid_data or {}, origin, position)['blocks_target']:
            continue
        target = await resolve_attack_target(db, identity, enemies, allow_auto_enemy=False, session=session)
        if not target:
            continue
        conditions = await get_target_conditions(db, target, enemies)
        if set(normalize_conditions(conditions)) & {'dead', 'hidden', 'invisible'}:
            continue
        if target.is_enemy and next((e.get('hp_current', 0) for e in enemies if str(e.get('id')) == identity), 0) <= 0:
            continue
        if not target.is_enemy and is_dead(await db.get(Character, identity)):
            continue
        targets.append(target)
    return targets


async def offer_hit_maneuver(db, *, session, combat, character, pending, origin, allowed_maneuvers=None):
    learned = set(known_maneuvers(character))
    if allowed_maneuvers is not None:
        learned &= set(allowed_maneuvers)
    if not pending.get('hit') or pending.get('maneuver') or (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return None
    targets = await sweeping_targets(db, session=session, combat=combat, character=character, pending=pending) if 'sweeping' in learned else []
    options = [{'type': 'sweeping_attack', 'label': f"横扫攻击：{target.name}{'（友方）' if not target.is_enemy else ''}",
        'target_id': target.id, 'character_id': str(character.id),
        'cost': '消耗1枚优势骰；第二目标须被原攻击检定命中，不消耗反应'} for target in targets]
    if 'maneuvering' in learned:
        from services.combat_maneuvering_service import movement_beneficiaries
        allies = await movement_beneficiaries(db, session=session, combat=combat, character=character)
        if origin.get('kind') == 'movement_attack':
            # This hit already uses the attacker's reaction, even while its
            # release is still being staged. It cannot grant another to self.
            allies = [ally for ally in allies if str(ally.id) != str(character.id)]
        options.extend({'type': 'maneuvering_attack', 'label': f'机动攻击：{ally.name}',
            'target_id': str(ally.id), 'character_id': str(character.id),
            'cost': '消耗1枚优势骰加入伤害；受益角色可用反应移动至多半速'} for ally in allies)
    if 'distracting' in learned:
        options.append({'type': 'distracting_attack', 'label': '扰乱攻击', 'target_id': pending['target_id'],
            'character_id': str(character.id), 'cost': '消耗1枚优势骰加入伤害；其他角色的下一次攻击具有优势，至你下一回合开始；无需豁免，不消耗反应'})
    if 'trip' in learned:
        options.append({'type': 'trip_attack', 'label': '绊摔攻击', 'target_id': pending['target_id'],
            'character_id': str(character.id), 'cost': '消耗1枚优势骰加入伤害；大型及更小目标力量豁免失败倒地，不消耗反应'})
    if 'goading' in learned:
        options.append({'type': 'goading_attack', 'label': '挑衅攻击', 'target_id': pending['target_id'],
            'character_id': str(character.id), 'cost': '消耗1枚优势骰加入伤害；感知豁免失败后攻击其他人具有劣势，不消耗反应'})
    if 'menacing' in learned:
        options.append({'type': 'menacing_attack', 'label': '威吓攻击', 'target_id': pending['target_id'],
            'character_id': str(character.id), 'cost': '消耗1枚优势骰加入伤害；感知豁免失败后恐惧你，至你下一回合结束，不消耗反应'})
    if 'pushing' in learned:
        from services.combat_pushing_service import push_options
        options.extend(push_options(combat, source_id=str(character.id), target_id=pending['target_id']))
    if 'disarm' in learned:
        from services.combat_disarm_service import disarm_options
        options.extend(await disarm_options(db, session=session, combat=combat, character=character, target_id=pending['target_id']))
    if not options:
        return None
    prompt = {'trigger': 'weapon_attack_roll', 'resolution_stage': 'before_attack_effect', 'can_react': True,
        'pending_reaction_id': f"hit_maneuver_{pending['pending_attack_id']}", 'combat_id': str(combat.id),
        'reactor_character_id': str(character.id), 'reactor_name': character.name,
        'target_id': pending['target_id'], 'pending_attack_id': pending['pending_attack_id'],
        'context': f"已命中{pending['target_name']}。选择一项战技，或直接继续原攻击伤害。", 'options': options}
    pending['maneuver_prompt'] = prompt
    pending['attack_origin'] = deepcopy(origin)
    return prompt


async def choose_saving_maneuver(db, *, session, combat, character, pending, name, distance_ft=None, item_key=None):
    from services.combat_maneuver_save_service import SAVE_MANEUVERS, start_maneuver_save
    if name not in SAVE_MANEUVERS or not pending.get('hit') or pending.get('maneuver') or name not in known_maneuvers(character):
        raise HTTPException(400, '本次攻击不能使用这项战技。')
    if (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        raise HTTPException(400, '没有剩余优势骰。')
    if name == 'pushing':
        from services.combat_pushing_service import plan_push
        plan_push(combat, source_id=str(character.id), target_id=pending['target_id'], distance_ft=distance_ft)
    item = {}
    if name == 'disarm':
        from services.combat_disarm_service import select_disarm_item
        item = await select_disarm_item(db, session=session, combat=combat, character=character, pending=pending, item_key=item_key)
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    pending['maneuver'] = {**spend_declared_maneuver(character, name), 'source_id': str(character.id), **item}
    if name == 'pushing':
        pending['maneuver']['distance_ft'] = distance_ft
    return await start_maneuver_save(db, session=session, combat=combat, character=character, pending=pending)


def choose_distracting_attack(character, pending):
    if 'distracting' not in known_maneuvers(character) or pending.get('maneuver') or not pending.get('hit'):
        raise HTTPException(400, '本次攻击不能使用扰乱攻击。')
    if (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        raise HTTPException(400, '没有剩余优势骰。')
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    pending['maneuver'] = {**spend_declared_maneuver(character, 'distracting'), 'source_id': str(character.id)}


async def choose_sweeping_attack(db, *, session, combat, character, pending, target_id):
    if 'sweeping' not in known_maneuvers(character) or pending.get('maneuver'):
        raise HTTPException(400, '本次攻击不能使用横扫攻击。')
    if (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        raise HTTPException(400, '没有剩余优势骰。')
    targets = await sweeping_targets(db, session=session, combat=combat, character=character, pending=pending)
    target = next((target for target in targets if str(target.id) == str(target_id)), None)
    if not target:
        raise HTTPException(409, '横扫目标已不符合本次攻击的位置条件，请刷新。')
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    pending['maneuver'] = {**spend_declared_maneuver(character, 'sweeping'), 'target_id': target.id, 'target_name': target.name}


async def prepare_sweeping_damage(db, *, session, combat, character, pending, enemies):
    maneuver = pending.get('maneuver') or {}
    if maneuver.get('name') != 'sweeping':
        return None
    target = await resolve_attack_target(db, maneuver['target_id'], enemies, allow_auto_enemy=False, session=session)
    if not target:
        raise HTTPException(409, '横扫目标已不存在，请刷新战场。')
    from services.combat_attack_modifier_service import calculate_cover_info
    from services.combat_resistance_service import apply_character_damage_resistance, apply_enemy_damage_resistance
    from services.dnd_dice import armor_class_against_attack
    from services.dnd_rules import get_effective_derived, roll_dice
    cover = calculate_cover_info(grid_data=combat.grid_data or {}, positions=combat.entity_positions or {},
        attacker_id=str(character.id), target_id=target.id, attacker_derived=get_effective_derived(character), is_ranged=False)
    target_conditions = await get_target_conditions(db, target, enemies)
    target_ac = armor_class_against_attack(int(target.derived.get('ac', 10)), target_conditions) + cover.bonus
    roll = pending['attack_roll']
    natural_crit = roll.get('is_crit') and not roll.get('forced_crit')
    hit = bool(natural_crit or roll['attack_total'] >= target_ac)
    dice = deepcopy(pending.get('sweeping_damage_roll')) or roll_dice(maneuver['die'])
    damage_type = pending.get('damage_type') or get_effective_derived(character).get('damage_type', 'bludgeoning')
    from services.combat_damage_origin_service import magical_origin, damage_origin_fields
    origin = magical_origin(pending.get('weapon_profile'))
    raw = dice['total'] if hit else 0
    if target.is_enemy:
        entity = next(e for e in enemies if str(e['id']) == str(target.id))
        damage, resisted = apply_enemy_damage_resistance(entity, raw, damage_type, magical=origin)
    else:
        entity = await db.get(Character, target.id)
        damage, resisted = apply_character_damage_resistance(entity, raw, damage_type, magical=origin)
    return {'target_id': target.id, 'target_name': target.name, 'target_ac': target_ac,
        'target_is_enemy': target.is_enemy, 'hit': hit, 'attack_total': roll['attack_total'], 'damage_roll': dice,
        'damage_type': damage_type, 'damage_before_resistance': raw, 'total_damage': damage,
        'resistance_applied': resisted, **damage_origin_fields({'magical': origin})}


async def apply_sweeping_damage(db, *, session, combat, character, pending, enemies, prepared=None):
    summary = deepcopy(prepared) if prepared is not None else await prepare_sweeping_damage(
        db, session=session, combat=combat, character=character, pending=pending, enemies=enemies)
    if summary is None:
        return None
    from services.combat_attack_damage_service import apply_attack_damage_to_target
    target_state = None
    if summary['hit']:
        _, concentration, target_state = await apply_attack_damage_to_target(db, session_id=session.id,
            session=session, enemies=enemies, target_id=summary['target_id'], target_is_enemy=summary['target_is_enemy'], damage=summary['total_damage'],
            is_critical=False, is_melee=False, attacker_id=str(character.id), combat=combat)
        if concentration:
            db.add(concentration)
    damage, hit, name = summary['total_damage'], summary['hit'], summary['target_name']
    return {**summary, 'target_state': target_state,
        'narration': f"横扫攻击对{name}{f'造成{damage}点伤害' if hit else '未能造成伤害'}。"}
