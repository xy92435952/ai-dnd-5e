"""A delegated Ice Storm reacts to the original Thunderwave's entered square."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_thunderwave_enemy_ready_shield_counter_receipts_193 import saved, wave_facts
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('watching', [False, True], ids=['immediate', 'decline'])
async def test_thunderwave_delegated_ice_storm_freezes_both_original_casts(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, monkeypatch, watching):
    if directory := os.environ.get('B223_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    hold = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    hold.char_class, hold.subclass, hold.level, hold.name = 'Wizard', None, 9, 'Delegated Ice Wizard'
    hold.derived = calc_derived('Wizard', 9, hold.ability_scores)
    hold.known_spells = hold.prepared_spells = ['Ice Storm']
    hold.spell_slots, hold.equipment, hold.class_resources = {'4th': 1}, {'gear': ['Dust', 'Water']}, {}
    observer.char_class, observer.subclass, observer.level = 'Wizard', None, 5
    observer.derived = calc_derived('Wizard', 5, observer.ability_scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment, observer.class_resources = {'3rd': int(watching)}, {}, {}
    caster.known_spells = caster.prepared_spells = ['Thunderwave']
    caster.spell_slots = {'1st': 3}
    sentinel.class_resources = {'indomitable_remaining': 0}
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'sentry', 'name': 'Cold ward', 'char_class': 'Wizard',
        'level': 5, 'known_spells': ['Absorb Elements'], 'prepared_spells': ['Absorb Elements'],
        'spell_slots': {'1st': 1}, 'equipment': {}, 'class_resources': {}, 'conditions': [],
        'condition_durations': {}, 'ability_scores': {'con': 10, 'dex': 10, 'int': 16}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, 'sentry': {'x': 11, 'y': 5},
        hold.id: {'x': 6, 'y': 1}, observer.id: {'x': 15, 'y': 17}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'sentry', 'name': 'Cold ward', 'is_enemy': True},
        {'character_id': observer.id, 'name': observer.name},
        {'character_id': hold.id, 'name': hold.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    async def native(label, route, payload):
        result = await request(client, f'thunder-ice-{watching}-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    rng, rolls = recorded_dice
    rng(d20=[20, 1, 20, 1], damage=[5, 7, 4, 4, 3, 3, 3, 3])
    expected = [(20, 20), (20, 1), (8, 5), (8, 7), (20, 20), (20, 1),
        (8, 4), (8, 4), (6, 3), (6, 3), (6, 3), (6, 3)]
    declaration = await combat_turn_intent(session.id, {'entity_id': hold.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Ice Storm', 'spell_level': 4, 'aoe_center': '8_5'})
    held = await native('ready-declaration', '/ready-action', declaration)
    assert held['remaining_slots'] == {'4th': 0} and not rolls
    ended = await native('end-holder-turn', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    control = await request(client, f'thunder-ice-{watching}-actual-controller',
        f'/game/sessions/{session.id}/characters/{hold.id}/controller', headers,
        {'kind': 'ai', 'policy': 'assist'})
    assert control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    proposal = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
        'area_face_offset_ft': 5}
    proposed = await native('propose-wave', '/spell-roll', proposal)
    confirm = {'pending_spell_id': proposed['pending_spell_id']}
    first = await native('original-confirm', '/spell-confirm', confirm)
    current = await saved(db_session, push_battle)
    await db_session.refresh(hold)
    npc_state = {row['id']: row for row in current['game']['enemies']}
    assert npc_state['sentry']['spell_slots'] == {'1st': 0}
    assert current['turns'][hold.id]['reaction_used'] and hold.concentration is None
    assert hold.spell_slots == {'4th': 0} and current['caster_slots'] == {'1st': 2}
    assert current['sentinel_hp'] == 94 and rolls == expected

    if watching:
        assert first['pending_counterspell'] and first['pending_movement'] and first['pending_defense']
        assert npc_state['target']['hp_current'] == 88 and npc_state['sentry']['hp_current'] == 100
        assert current['positions']['target'] == {'x': 4, 'y': 5}
        assert current['positions']['sentry'] == {'x': 11, 'y': 5}
        assert first['reaction_prompt']['caster_id'] == 'sentry'
        frame = current['turns'][hold.id][FRAME]
        assert frame['target_id'] == 'target' and frame['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in frame['ready_action']
        assert frame['context']['pending']['area_sequence']['shared_damage']['raw'] == 20
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'sentry' and window.cast_state['movement_owner_id'] == 'target'
        assert await native('waiting-confirm-replay', '/spell-confirm', confirm) == first
        decline = counter_choice(observer, combat, first['reaction_prompt'], 'decline')
        child = await native('decline', '/reaction', decline)
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        assert await native('exact-decline-replay', '/reaction', decline) == child
    else:
        assert not first.get('pending_counterspell') and not first.get('pending_movement')

    terminal = await native('terminal-wave', '/spell-confirm', confirm)
    push = wave_facts(terminal, sentinel)['forced_movement']
    assert push['path'] == [{'x': 4, 'y': 5}, {'x': 5, 'y': 5}]
    ready, = push['ready_action_results']
    assert ready['actor_id'] == hold.id and ready['damage'] == 24
    rows = {row['target_id']: row for row in ready['target_results']}
    assert list(rows) == ['target', 'sentry']
    assert (rows['target']['damage'], rows['sentry']['damage']) == (10, 14)
    assert (rows['target']['save']['d20'], rows['sentry']['save']['d20']) == (20, 1)
    assert [(row['damage_type'], row['damage']) for row in rows['sentry']['damage_components']] == [
        ('bludgeoning', 8), ('cold', 6)]
    effect, = ready['dice_detail']['enemy_absorptions']
    assert effect['reactor_id'] == 'sentry' and effect['original_damage'] == 20 and effect['reduced_damage'] == 14
    final = await saved(db_session, push_battle)
    assert final['positions']['target'] == {'x': 5, 'y': 5} and final['sentinel_hp'] == 94
    npc_state = {row['id']: row for row in final['game']['enemies']}
    assert npc_state['target']['hp_current'] == 78 and npc_state['sentry']['hp_current'] == 86
    assert npc_state['sentry']['spell_slots'] == {'1st': 0} and 'cold_resistance' in npc_state['sentry']['conditions']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not any(key.startswith('reaction:ready-trigger:') for key in read_gameplay_state(session).adjudication.combat_commands)
    assert await native('exact-confirm-replay', '/spell-confirm', confirm) == terminal
    assert await native('exact-declaration-replay', '/ready-action', declaration) == held
    assert await saved(db_session, push_battle) == final and rolls == expected
