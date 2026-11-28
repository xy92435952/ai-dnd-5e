"""Shield for a real enemy spellcaster in the current encounter."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.banishment_world_service import present_in_scene
from services.combat_action_rules_service import can_take_reaction
from services.combat_death_save_service import turn_token
from services.combat_reaction_component_service import reaction_component_error
from services.combat_reaction_service import SLOT_LEVELS, calculate_shield_prevention, character_knows_shield
from services.combat_reaction_spell_timing_service import is_own_turn, reaction_spell_error, record_reaction_spell
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class, normalize_conditions


PAID_SLOTS = '_shield_paid_slot_levels'


def _saved_enemy(session, combat, enemy_id):
    if (not enemy_id or not session.combat_active or str(combat.session_id) != str(session.id)
            or not any(str(row.get('character_id')) == enemy_id for row in combat.turn_order or [])):
        return None
    rows = [row for row in (session.game_state or {}).get('enemies', []) if str(row.get('id')) == enemy_id]
    return rows[0] if len(rows) == 1 else None


def _shield_available(session, combat, enemy, state):
    identity = str(enemy['id'])
    resources = enemy.get('class_resources') or {}
    if (not present_in_scene(enemy, session) or not can_take_reaction(enemy) or state.get('reaction_used')
            or reaction_spell_error(combat, identity, state) or resources.get('wild_shape_active')
            or 'shield_spell' in normalize_conditions(enemy.get('conditions') or [])):
        return False
    if SPELL_PREPARATION_TYPE.get(_normalize_class(enemy.get('char_class') or '')) in {'prepared', 'spellbook'}:
        # An explicit prepared caster needs a prepared spell. Generic monster
        # stat blocks that supply only known spells retain their source shape.
        return character_knows_shield({**enemy, 'known_spells': []})
    return character_knows_shield(enemy)


def enemy_shield_payment_choice(session, combat, enemy, roll, *, component_others=(), magic_missile=False):
    """Choose the lowest actual slot for a blockable hit or a confirmed Magic Missile target."""
    if magic_missile is not True:
        if roll is None:
            return None
        d20 = roll.get('selected_d20') or roll.get('d20')
        if (roll.get('hit') is not True or type(d20) is not int or not 2 <= d20 <= 20
                or type(roll.get('target_ac')) is not int or type(roll.get('attack_total')) is not int):
            return None
        forecast = {'events': [{**roll, 'selected_d20': d20}]}
        if not calculate_shield_prevention(forecast)['blocked_attacks']:
            return None
    identity = str(enemy.get('id') or '')
    live = _saved_enemy(session, combat, identity)
    if (live is None or not _shield_available(session, combat, live, get_turn_state(combat, identity))
            or reaction_component_error(live, 'shield', others=component_others)):
        return None
    slots = live.get('spell_slots') or {}
    return next(((key, level) for key, level in SLOT_LEVELS.items()
                 if type(slots.get(key)) is int and slots[key] > 0), None)


def _persist_enemy_fields(session, enemy, updates):
    identity = str(enemy['id'])
    game = session.game_state or {}
    rows = [{**row, **deepcopy(updates)} if str(row.get('id')) == identity else row
            for row in game.get('enemies', [])]
    session.game_state = {**game, 'enemies': rows}
    flag_modified(session, 'game_state')
    enemy.update(deepcopy(updates))


def pay_enemy_shield(session, combat, enemy, choice, *, component_others=()):
    """Spend the accepted slot and reaction, even when Shield is countered."""
    if not isinstance(choice, (list, tuple)) or len(choice) != 2:
        raise HTTPException(409, '原护盾术未选定有效的敌方法术位。')
    identity = str(enemy.get('id') or '')
    live = _saved_enemy(session, combat, identity)
    state = get_turn_state(combat, identity)
    slot, level = choice
    slots = (live or {}).get('spell_slots') or {}
    if (live is None or not _shield_available(session, combat, live, state)
            or reaction_component_error(live, 'shield', others=component_others)
            or not isinstance(slot, str) or type(level) is not int or SLOT_LEVELS.get(slot) != level
            or type(slots.get(slot)) is not int or slots[slot] <= 0):
        raise HTTPException(409, '原护盾术的敌方反应或所选法术位已不可用。')
    from services.combat_ai_spell_service import consume_named_spell_slot
    paid = dict(live)
    consume_named_spell_slot(paid, slot)
    paid_slots = sorted({*(live.get(PAID_SLOTS) or ()), slot})
    _persist_enemy_fields(session, enemy, {'spell_slots': paid['spell_slots'], PAID_SLOTS: paid_slots})
    record_reaction_spell(combat, identity, state)
    save_turn_state(combat, identity, state)
    return {'slot_used': slot, 'slot_level': level}


def restore_enemy_shield_slots(session, enemies):
    """Keep spent slots for the same explicitly bound NPC on roster replacement."""
    from services.gameplay_domain import read_gameplay_state
    from services.stoneskin_presence_service import explicit_world_npc_id

    previous = (session.game_state or {}).get('enemies') or []
    paid = [enemy for enemy in previous if enemy.get(PAID_SLOTS)]
    if not paid:
        return
    world = read_gameplay_state(session)
    by_npc = {npc_id: enemy for enemy in paid
        if (npc_id := explicit_world_npc_id(world, enemy, previous))}
    for enemy in enemies:
        earlier = by_npc.get(explicit_world_npc_id(world, enemy, enemies))
        if not earlier:
            continue
        before, after = earlier.get('spell_slots') or {}, dict(enemy.get('spell_slots') or {})
        unchanged_slots = [slot for slot in earlier[PAID_SLOTS]
            if slot in SLOT_LEVELS and type(before.get(slot)) is int and type(after.get(slot)) is int]
        if unchanged_slots:
            for slot in unchanged_slots:
                after[slot] = min(after[slot], before[slot])
            enemy.update({'spell_slots': after, PAID_SLOTS: unchanged_slots})


def apply_enemy_shield(session, combat, enemy, level):
    """Apply the completed spell to the saved enemy without charging again."""
    live = _saved_enemy(session, combat, str(enemy.get('id') or ''))
    if live is None or not present_in_scene(live, session):
        raise HTTPException(409, '原护盾术施法者已离开当前战场。')
    conditions = list(live.get('conditions') or [])
    if 'shield_spell' in normalize_conditions(conditions):
        return
    durations = {**(live.get('condition_durations') or {}), 'shield_spell': {
        'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': turn_token(combat), 'spell_level': level}}
    _persist_enemy_fields(session, enemy, {'conditions': [*conditions, 'shield_spell'], 'condition_durations': durations})


def expire_enemy_shield_at_turn_start(session, combat, enemy_id):
    enemy = _saved_enemy(session, combat, enemy_id)
    if enemy is None or not is_own_turn(combat, enemy_id) or 'shield_spell' not in (enemy.get('conditions') or []):
        return
    durations = dict(enemy.get('condition_durations') or {})
    duration = durations.get('shield_spell')
    if isinstance(duration, dict) and duration.get('applied_turn_token') == turn_token(combat):
        return
    durations.pop('shield_spell', None)
    _persist_enemy_fields(session, enemy, {
        'conditions': [condition for condition in enemy['conditions'] if condition != 'shield_spell'],
        'condition_durations': durations})
