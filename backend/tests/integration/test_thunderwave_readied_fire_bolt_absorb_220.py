"""An authored Thunderwave push and its real Ready release share one paid continuation."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_readied_fire_bolt_shield_counter_receipts_202 import mechanics_snapshot
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode,fire_damage', [('immediate', 3), ('counterspell', 7)])
async def test_forced_ready_absorb_freezes_wave_and_original_attack(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, mode, fire_damage):
    if directory := os.environ.get('B220_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    for character in (hold, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.derived = calc_derived('Wizard', 5, character.ability_scores)
        character.equipment, character.class_resources = {}, {}
    hold.name = 'Readied Fire Wizard'
    hold.known_spells, hold.prepared_spells, hold.cantrips, hold.spell_slots = [], [], ['Fire Bolt'], {}
    observer.name = 'Counterspell Observer'
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots = {'3rd': int(mode == 'counterspell')}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Displaced Absorb Wizard', char_class='Wizard', level=5, size='Medium',
        equipment={}, class_resources={}, conditions=[], condition_durations={}, immunities=['thunder'],
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1},
        concentration='Bless')
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, hold.id: {'x': 6, 'y': 4}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order, {'character_id': observer.id, 'name': observer.name},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    async def native(label, route='', payload=None):
        return await request(client, f'forced-absorb-{mode}-{label}', url + route, headers, payload)

    def wave_target(result):
        rows = result['target_results']
        assert [row['target_id'] for row in rows] == [sentinel.id, 'target']
        assert [(row['save']['ability'], row['save']['d20'], row['save']['success'], row['damage'])
            for row in rows] == [('con', 20, True, 6), ('con', 1, False, 0)]
        return rows[-1]

    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10, 11], damage=[5, 7, 3, 4])
    wave_dice = [(20, 20), (20, 1), (8, 5), (8, 7)]
    through_hit = [*wave_dice, (20, 10), (10, 3), (10, 4)]
    declare = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Fire Bolt', 'spell_level': 0})
    announced = await native('declare', '/ready-action', declare)
    assert announced['turn_state']['action_used'] and not announced['turn_state']['reaction_used']
    assert not rolls
    ended = await native('end-before-wave', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    await db_session.refresh(combat)
    proposal = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
        'area_face_offset_ft': 5}
    proposed = await native('propose-wave', '/spell-roll', proposal)
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    opened = await native('confirm-wave', '/spell-confirm', confirm)
    first_push = wave_target(opened)
    assert opened['pending_movement'] and not opened.get('pending_counterspell')
    assert first_push['forced_movement']['path'] == [{'x': 4, 'y': 5}] and first_push['damage'] == 0
    before = await mechanics_snapshot(db_session, push_battle, hold, observer)
    assert before['game']['enemies'][0]['hp_current'] == 100
    assert before['game']['enemies'][0]['spell_slots'] == {'1st': 1}
    assert before['sentinel_hp'] == 94 and before['caster_slots'] == {'1st': 2} and rolls == wave_dice
    frame = movement_frame(combat, 'target', 0)
    assert frame['kind'] == 'area_push' and frame['source']['caster_id'] == caster.id
    board = await native('trigger-board')
    trigger = board['turn_states'][hold.id]['pending_ready_trigger']
    release = ready_choice(hold, combat, trigger, 'ready_spell')
    released = await native('release', '/reaction', release)
    after = await mechanics_snapshot(db_session, push_battle, hold, observer)
    defender = after['game']['enemies'][0]
    assert defender['spell_slots'] == {'1st': 0}
    assert after['turns'][hold.id]['reaction_used'] and after['turns']['target']['reaction_used']
    assert after['hold_concentration'] is None

    if mode == 'counterspell':
        assert released['pending_counterspell'] and released['pending_movement'] and released['pending_defense']
        assert rolls == through_hit and defender['hp_current'] == 100
        assert defender['concentration'] == 'Bless' and after['positions']['target'] == {'x': 4, 'y': 5}
        assert 'fire_resistance' not in defender['conditions'] and after['observer_slots'] == {'3rd': 1}
        saved = after['turns'][hold.id][FRAME]['context']['pending']
        original = saved['single_damage']
        assert original['raw_damage'] == 7 and not original.get('application')
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'target' and window.cast_state['movement_owner_id'] == 'target'
        assert window.cast_state['parent_frame']['context']['pending']['single_damage'] == original
        still_waiting = await native('exact-waiting-root', '/spell-confirm', confirm)
        assert still_waiting['pending_counterspell'] and still_waiting['pending_movement']
        assert await native('exact-waiting-release', '/reaction', release) == released
        board = await native('counter-board')
        counter = board['turn_states'][observer.id]['pending_spell_reaction']
        child = counter_choice(observer, combat, counter, 'counterspell', spell_slot_level=3)
        settled = await native('counter', '/reaction', child)
        assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
        assert await native('exact-counter', '/reaction', child) == settled
    else:
        assert not released.get('pending_counterspell') and not released.get('pending_movement')

    terminal = await native('terminal-wave', '/spell-confirm', confirm)
    wave = wave_target(terminal)
    route = wave['forced_movement']
    ready, = route['ready_action_results']
    assert route['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}] and wave['damage'] == 0
    assert ready['attack_result']['d20'] == 10 and ready['attack_result']['hit']
    assert ready['damage'] == fire_damage and ready['target_new_hp'] == 100 - fire_damage
    effect, = ready['dice_detail']['enemy_absorptions']
    assert effect['damage_type'] == 'fire' and effect['original_damage'] == 7
    assert effect['reduced_damage'] == fire_damage and effect['counterspelled'] is (mode == 'counterspell')
    final = await mechanics_snapshot(db_session, push_battle, hold, observer)
    defender = final['game']['enemies'][0]
    assert final['positions']['target'] == {'x': 5, 'y': 5}
    assert defender['hp_current'] == 100 - fire_damage and defender['spell_slots'] == {'1st': 0}
    assert defender['concentration'] == 'Bless' and final['observer_slots'] == {'3rd': 0}
    assert ('fire_resistance' in defender['conditions']) is (mode == 'immediate')
    assert final['sentinel_hp'] == 94 and final['caster_slots'] == {'1st': 2}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [*through_hit, (20, 11)]
    final_release = await native('terminal-release', '/reaction', release)
    assert await native('exact-terminal-release', '/reaction', release) == final_release
    assert await native('exact-terminal-wave', '/spell-confirm', confirm) == terminal
    assert await mechanics_snapshot(db_session, push_battle, hold, observer) == final
    assert rolls == [*through_hit, (20, 11)]
