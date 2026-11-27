"""Continue the real carrier route through NPC, Character, then NPC area defenses."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_voluntary_drag_follows_saved_npc_then_character_then_npc_defenses(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch):
    if directory := os.environ.get('B225_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for wizard, level in ((holder, 9), (observer, 5)):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, level
        wizard.ability_scores = {**wizard.ability_scores, 'dex': 10, 'int': 16}
        wizard.derived = {**calc_derived('Wizard', level, wizard.ability_scores), 'hp_max': 100}
        wizard.class_resources = {}
    holder.known_spells = holder.prepared_spells = ['Ice Storm']
    holder.spell_slots, holder.equipment = {'4th': 1}, {'gear': ['Dust', 'Water']}
    observer.known_spells = observer.prepared_spells = ['Counterspell', 'Absorb Elements']
    observer.spell_slots, observer.equipment = {'3rd': 1, '1st': 1}, {}
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.equipment = {}
    passenger = deepcopy(session.game_state['enemies'][0])
    passenger_id = passenger['id']
    passenger.update(char_class='Wizard', level=5, size='Medium', conditions=[], condition_durations={},
        class_resources={}, equipment={}, ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    sentry = {**deepcopy(passenger), 'id': 'sentry', 'name': 'Cold sentry'}
    session.game_state = {**session.game_state, 'enemies': [passenger, sentry]}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == carrier.id),
        *[row for row in combat.turn_order if row['character_id'] != carrier.id],
        {'character_id': observer.id, 'name': observer.name, 'is_enemy': False},
        {'character_id': 'sentry', 'name': 'Cold sentry', 'is_enemy': True}]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 4, 'y': 3}, carrier.id: {'x': 8, 'y': 5},
        passenger_id: {'x': 8, 'y': 6}, 'sentry': {'x': 10, 'y': 9},
        holder.id: {'x': 10, 'y': 4}, observer.id: {'x': 11, 'y': 10}}
    combat.grid_data = {}
    await db_session.commit()

    async def native(label, route='', payload=None):
        result = await request(client, f'drag-mixed-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 20, 1, 1], damage=[4, 4, 3, 3, 3, 3])
    dice = [(20, 19), (20, 1), (20, 20), (20, 1), (20, 1),
        (8, 4), (8, 4), (6, 3), (6, 3), (6, 3), (6, 3)]
    declare = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': passenger_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Ice Storm', 'spell_level': 4, 'aoe_center': '8_9'})
    declared = await native('declare', '/ready-action', declare)
    assert declared['remaining_slots'] == {'4th': 0} and declared['pending_counterspell']
    initial = await native('declaration-board')
    first_prompt = initial['turn_states'][observer.id]['pending_spell_reaction']
    declined = await native('decline-declaration', '/reaction', counter_choice(observer, combat, first_prompt, 'decline'))
    assert not declined.get('pending_counterspell') and not rolls
    assert (await native('end', '/end-turn', await combat_turn_intent(session.id)))['next_turn_index'] == 1
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': passenger_id})
    assert (await native('grapple', '/grapple-shove', grapple))['condition_result']['applied']
    move = await combat_turn_intent(session.id, {'entity_id': carrier.id, 'to_x': 6, 'to_y': 5})
    first = await native('move', '/move', move)
    assert first['pending_movement'] and first['movement_used'] == 2
    ready = ready_choice(holder, combat, first['reaction_prompt'], 'ready_spell')
    enemy_wait = await native('release', '/reaction', ready)
    assert enemy_wait['pending_counterspell'] and enemy_wait['reaction_prompt']['caster_id'] == passenger_id
    assert rolls == dice
    first_choice = counter_choice(observer, combat, enemy_wait['reaction_prompt'], 'decline')
    character_wait = await native('decline-first-enemy', '/reaction', first_choice)
    assert character_wait['pending_movement'] and character_wait['pending_defense']
    assert not character_wait.get('pending_counterspell')
    for row in (session, combat, observer):
        await db_session.refresh(row)
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 100] and observer.hp_current == 100
    assert [enemy['spell_slots']['1st'] for enemy in session.game_state['enemies']] == [0, 1]
    assert combat.entity_positions[carrier.id] == {'x': 7, 'y': 5} and rolls == dice
    current = await native('observer-board')
    prompt = current['turn_states'][observer.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage' and prompt['options'][0]['type'] == 'absorb_elements'
    exact_wait = await native('replay-move-during-character-defense', '/move', move)
    assert exact_wait['pending_movement'] and exact_wait['pending_defense'] and not exact_wait.get('pending_counterspell')
    assert exact_wait['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    defense = {'character_id': observer.id, 'combat_id': combat.id, 'target_id': holder.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    resolved = await native('character-real-absorb', '/reaction', defense)
    assert not resolved.get('pending_movement') and not resolved.get('pending_counterspell')
    terminal = await native('terminal-move', '/move', move)
    ready_result, = terminal['ready_action_results']
    assert [(row['target_id'], row['damage']) for row in ready_result['target_results']] == [
        (passenger_id, 7), (observer.id, 14), ('sentry', 14)]
    assert [row['reactor_id'] for row in ready_result['dice_detail']['enemy_absorptions']] == [passenger_id, 'sentry']
    for row in (session, combat, observer):
        await db_session.refresh(row)
    assert [enemy['spell_slots']['1st'] for enemy in session.game_state['enemies']] == [0, 0]
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [93, 86] and observer.hp_current == 86
    assert observer.spell_slots == {'3rd': 1, '1st': 0} and combat.turn_states[observer.id]['reaction_used']
    assert combat.entity_positions[carrier.id] == {'x': 6, 'y': 5} and terminal['movement_used'] == 4
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    for route, payload in [('/move', move), ('/reaction', ready), ('/reaction', first_choice), ('/reaction', defense)]:
        first_replay = await native(f"terminal-{payload.get('reaction_type') or 'move'}", route, payload)
        assert await native(f"repeat-{payload.get('reaction_type') or 'move'}", route, payload) == first_replay
        assert not first_replay.get('pending_movement')
    assert rolls == dice
