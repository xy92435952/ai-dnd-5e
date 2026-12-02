"""Build enemy control-spell options and execute their Ready declarations."""
from uuid import uuid4

from fastapi import HTTPException

from schemas.monster_spellcasting import MonsterSpellGrant
from services.combat_ai_budget_service import decision_allowed
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_concentration_service import READY_CONTROL_CAST, set_ready_spell_concentration_hold
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.monster_spellcasting_service import available_monster_spell_grants, pay_monster_spell_grant
from services.spell_reference_service import canonical_spell_name, character_reaction_spell_names
from services.spell_service import spell_service

SPELL = 'Hideous Laughter'
MENU = '_enemy_control_spell_options'
GRANT = '_monster_spell_grant'
GRANT_ID = '_monster_spell_grant_id'


def _spell_payments(session, caster, name, spell, participants):
    from services.combat_ai_role_decision_service import _available_spell_level
    from services.spell_material_service import material_error

    dc = (caster.get('derived') or {}).get('spell_save_dc', caster.get('spell_save_dc'))
    payments = []
    if name in character_reaction_spell_names(caster) and type(dc) is int and dc > 0:
        level = _available_spell_level(caster, spell)
        if level is not None and not material_error(caster, spell, others=participants):
            payments.append({'spell_level': level, 'payment': f'{level}环法术位'})
    for grant in available_monster_spell_grants(session, caster, spell):
        if not material_error(caster, spell, others=participants,
                waived_components=grant.waived_components, spell_resource='monster_grant'):
            payments.append({'spell_level': grant.level, GRANT_ID: grant.id, GRANT: grant.model_dump(mode='json'),
                'payment': '天生施法次数' if grant.uses_per_day is not None else '随意施放'})
    return payments


def enemy_control_spell_options(session, combat, caster, party, enemies):
    """Offer a current target for authored casts and an adjacent square for Ready."""
    from services.banishment_world_service import present_in_scene
    from services.combat_area_target_service import sphere_board_position
    from services.combat_charmed_service import is_charmed_by_target
    from services.combat_control_rules_service import spell_control_rule
    from services.combat_fear_service import can_see_fear_source
    from services.combat_grid_service import chebyshev_distance, distance_with_elevation
    from services.combat_movement_cost_service import movement_blocked_cells
    from services.combat_ready_action_service import READY_TRIGGER_MATCH_ENTERS_SQUARE, at_ready_square
    from services.dnd_rules import has_speed_zero_condition

    name = canonical_spell_name(SPELL)
    spell = spell_service.get(name)
    actor_id = str(caster['id'])
    positions, grid = combat.entity_positions or {}, combat.grid_data or {}
    origin = positions.get(actor_id)
    if not spell_control_rule(spell) or not sphere_board_position(origin) or not present_in_scene(caster, session):
        return []
    payments = _spell_payments(session, caster, name, spell, [*party, *enemies])
    if not payments:
        return []
    grant_payments = [payment for payment in payments if GRANT_ID in payment]
    turn_state = get_turn_state(combat, actor_id)
    order = combat.turn_order or []
    upcoming = [*order[combat.current_turn_index + 1:], *order[:combat.current_turn_index]]
    targets = {str(actor.id): actor for actor in party}
    options = []
    for entry in upcoming:
        target_id = str(entry.get('character_id'))
        target, point = targets.get(target_id), positions.get(target_id)
        if (target is None or target.hp_current <= 0 or not present_in_scene(target, session)
                or is_charmed_by_target(caster.get('conditions'), caster.get('condition_durations'), target_id)
                or not sphere_board_position(point) or not can_see_fear_source(caster, target, origin, point, grid)):
            continue

        if distance_with_elevation(chebyshev_distance(origin, point), origin, point) <= spell['range']:
            for payment in grant_payments:
                option = {**payment, 'action_type': 'spell', 'action_name': name, 'target_id': target_id,
                    'move_first': False, 'reason': '用当前可用的怪物施法来源控制可见对手',
                    '_score': 49 if not caster.get('concentration') else 30}
                if decision_allowed(turn_state, option, actor=caster):
                    options.append(option)
        if has_speed_zero_condition(target):
            continue
        squares = ({'x': point['x'] + dx, 'y': point['y'] + dy, 'z': point.get('z', 0)}
            for dx, dy in ((-1, 0), (0, -1), (0, 1), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1)))
        square = next((square for square in squares if sphere_board_position(square)
            and distance_with_elevation(chebyshev_distance(origin, square), origin, square) <= spell['range']
            and not any(at_ready_square(occupied, square) for occupied in positions.values())
            and not movement_blocked_cells(grid, point, square)
            and can_see_fear_source(caster, target, origin, square, grid)), None)
        if square is None:
            continue
        trigger = {'id': READY_TRIGGER_MATCH_ENTERS_SQUARE, 'target_id': target_id, 'trigger_square': square,
            'label': f"当对手进入 ({square['x']}, {square['y']})、高度 {square['z']:g} 尺的格子"}
        for payment in payments:
            option = {**payment, 'action_type': 'ready_spell', 'action_name': name,
                'target_id': target_id, 'move_first': False, 'reason': '准备控制法术，等可见对手进入所选格子',
                '_score': 36 if not caster.get('concentration') else 24, '_ready_spell_triggers': [trigger]}
            if decision_allowed(turn_state, option, actor=caster):
                options.append(option)
    return options


async def declare_enemy_control_ready(db, *, session, combat, caster, enemies, decision):
    from services.character_roster import CharacterRoster
    from services.combat_ai_ready_illusion_service import persist_enemy_ready_costs, stage_ai_ready_spell
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.enemy_reaction_slot_service import record_enemy_spell_slot
    from services.spell_material_service import material_receipt, pay_spell_material, plan_spell_material

    name = decision.get('action_name')
    if (not isinstance(caster, dict) or not decision.get('_planned') or name != canonical_spell_name(SPELL)
            or decision.get('action_type') != 'ready_spell' or type(decision.get('spell_level')) is not int):
        return None
    spell = spell_service.get(name)
    party = await CharacterRoster(db, session).party()
    level, target_id = decision['spell_level'], decision.get('target_id')
    selected = decision.get('_ready_spell_trigger')
    options = enemy_control_spell_options(session, combat, caster, party, enemies)
    option = next((option for option in options if option['action_type'] == 'ready_spell' and option['target_id'] == target_id
        and option['spell_level'] == level and option.get(GRANT_ID) == decision.get(GRANT_ID)
        and any({key: value for key, value in trigger.items() if key != 'label'} == selected
            for trigger in option['_ready_spell_triggers'])), None)
    if not option:
        return None

    grant_data = option.get(GRANT)
    grant = MonsterSpellGrant.model_validate(grant_data) if grant_data else None
    try:
        material = plan_spell_material(caster, spell, others=[*party, *enemies], target_ids=[target_id],
            waived_components=grant.waived_components if grant else (),
            spell_resource='monster_grant' if grant else None)
        if grant:
            pay_monster_spell_grant(session, caster, grant)
        else:
            slots, error = spell_service.consume_slot(dict(caster.get('spell_slots') or {}), level)
            if error:
                return None
            caster['spell_slots'] = slots
    except HTTPException:
        return None

    pay_spell_material(caster, material, session=session)
    actor_id = str(caster['id'])
    marker, updates = await set_ready_spell_concentration_hold(db, session, caster,
        spell_name=name, caster_id=actor_id, enemies=enemies)
    persist_enemy_ready_costs(session, caster)
    if not grant:
        record_enemy_spell_slot(session, caster, spell_service.slot_key(level))

    target_name = next(actor.name for actor in party if str(actor.id) == target_id)
    ready = build_ready_spell_payload(actor_id=actor_id, actor_name=caster.get('name') or actor_id,
        target_id=target_id, target_name=target_name, spell_name=name, spell_level=level,
        concentration_spell_name=marker, slot_already_consumed=not grant, trigger_match=selected['id'],
        trigger_square=selected['trigger_square'])
    dc = grant.save_dc if grant else (caster.get('derived') or {}).get('spell_save_dc', caster.get('spell_save_dc'))
    ready[READY_CONTROL_CAST] = {'hold_id': caster['class_resources'][INSTANCE_KEY]['id'], 'dc': dc}
    if grant:
        ready[GRANT] = grant_data
    if material:
        ready['material_cost'] = material_receipt(material)
    payload = {'request_id': str(uuid4()), 'entity_id': actor_id, 'combat_id': str(combat.id),
        'expected_turn_token': turn_token(combat), **{key: ready[key] for key in (
            'action_type', 'target_id', 'spell_name', 'spell_level', 'trigger', 'trigger_match', 'trigger_square')}}
    if grant:
        payload[GRANT] = grant_data
    return await stage_ai_ready_spell(db, session, combat, caster, ready, spell, payload, updates)


def require_enemy_control_dc(session, combat, caster_id, ready):
    """Release the DC and trigger that belong to the original paid command."""
    from services.combat_ready_action_service import READY_TRIGGER_MATCH_ENTERS_SQUARE, READY_TRIGGER_TARGET_MOVES

    origin = ready.get('ready_declaration_origin') or {}
    key, payload = origin.get('key'), origin.get('payload') or {}
    record = combat_receipt(session, key) if key else None
    original = ((record.response or {}).get('ready_action') or {}) if record else {}
    snapshot = ready[READY_CONTROL_CAST]
    grant = ready.get(GRANT)
    slot_paid = ready.get('slot_already_consumed') is True and original.get('slot_already_consumed') is True
    if grant is not None:
        paid = (isinstance(grant, dict) and grant.get('spell') == SPELL
            and grant.get('level') == ready.get('spell_level') and not ready.get('slot_already_consumed')
            and not original.get('slot_already_consumed'))
    else:
        paid = slot_paid
    bound = ('action_type', 'target_id', 'spell_name', 'spell_level', 'trigger', 'trigger_match', 'trigger_square', GRANT)
    if (not isinstance(snapshot, dict) or type(snapshot.get('dc')) is not int or snapshot['dc'] <= 0
            or snapshot != original.get(READY_CONTROL_CAST) or not record
            or record.actor_character_id != str(caster_id) or payload.get('entity_id') != str(caster_id)
            or record.combat_id != str(combat.id) or payload.get('combat_id') != str(combat.id)
            or record.fingerprint != combat_command_fingerprint(payload)
            or ready.get('spell_identity') != original.get('spell_identity')
            or not all(ready.get(field) == original.get(field) == payload.get(field) for field in bound)
            or ready['trigger'] != READY_TRIGGER_TARGET_MOVES or ready['trigger_match'] != READY_TRIGGER_MATCH_ENTERS_SQUARE
            or not paid or (grant is not None and grant.get('save_dc') != snapshot['dc'])):
        raise HTTPException(409, '原准备控制法术的目标、难度或费用已改变。')
    return snapshot['dc']
