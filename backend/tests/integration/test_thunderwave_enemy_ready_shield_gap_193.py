"""Native Thunderwave pushes an enemy into a genuinely declared Ready weapon."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('controller,cast_mode', [('human', 'direct'), ('ai', 'split')])
async def test_native_thunderwave_enemy_shield_waits_after_shared_damage_and_first_push(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, controller, cast_mode):
    session, caster, combat, headers, spell_body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    enemy_id = 'target'
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Shield wizard', char_class='Wizard', level=5, size='Medium',
                  equipment={}, class_resources={}, conditions=[], condition_durations={},
                  ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
                  known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    caster.known_spells = caster.prepared_spells = ['Thunderwave', 'Counterspell']
    caster.spell_slots = {'1st': 3, '3rd': 1}
    sentinel.class_resources = {'indomitable_remaining': 0}
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
                               enemy_id: {'x': 3, 'y': 5}, source.id: {'x': 5, 'y': 4}}
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declaration = await combat_turn_intent(session.id, {'entity_id': source.id, 'action_type': 'attack',
        'target_id': enemy_id, 'trigger': 'target_moves', 'trigger_match': 'enters_reach'})
    armed = await request(client, f'{controller}-real-ready', url + '/ready-action', headers, declaration)
    assert armed['turn_state']['action_used'] and not armed['turn_state']['reaction_used']
    ended = await request(client, f'{controller}-end-ready-turn', url + '/end-turn', headers,
                          await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    if controller == 'ai':
        control = await request(client, 'ai-real-handoff', f'/game/sessions/{session.id}/characters/{source.id}/controller',
                                headers, {'kind': 'ai', 'policy': 'assist'})
        assert control['character_id'] == source.id and control['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    assert combat.turn_states[source.id]['ready_action']['trigger_match'] == 'enters_reach'

    rng, rolls = recorded_dice
    rng(d20=[20, 1, 10], damage=[5, 7, 3])
    command = {**spell_body, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4()),
               'area_face_offset_ft': 5}
    if cast_mode == 'split':
        prepared = await request(client, 'ai-native-spell-roll', url + '/spell-roll', headers, command)
        route, payload = '/spell-confirm', {'pending_spell_id': prepared['pending_spell_id']}
    else:
        route, payload = '/spell', command
    root = await request(client, f'{controller}-original-wave', url + route, headers, payload)
    assert [r['target_id'] for r in root['target_results']] == [sentinel.id, enemy_id]
    rows = {r['target_id']: r for r in root['target_results']}
    assert rows[sentinel.id]['save']['ability'] == rows[enemy_id]['save']['ability'] == 'con'
    assert rows[sentinel.id]['save']['d20'] == 20 and rows[sentinel.id]['save']['success']
    assert rows[enemy_id]['save']['d20'] == 1 and not rows[enemy_id]['save']['success']
    assert rows[sentinel.id]['damage'] == 6 and rows[enemy_id]['damage'] == 12
    for item in (session, combat, caster, sentinel):
        await db_session.refresh(item)
    assert sentinel.hp_current == 94 and combat.entity_positions[sentinel.id] == {'x': 3, 'y': 6}
    assert combat.entity_positions[source.id] == {'x': 5, 'y': 4}
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    release = root
    if controller == 'human':
        assert root['pending_movement']
        board = await request(client, 'human-owned-ready-board', url, headers)
        prompt = board['turn_states'][source.id]['pending_ready_trigger']
        assert prompt['trigger'] == 'readied_attack'
        assert prompt['target_id'] == enemy_id and prompt['reactor_character_id'] == source.id
        assert rows[enemy_id]['forced_movement']['distance_ft'] == 5
        assert combat.entity_positions[enemy_id] == {'x': 4, 'y': 5}
        assert session.game_state['enemies'][0]['hp_current'] == 88
        assert await request(client, 'human-exact-wave-before-weapon-release', url + route, headers, payload) == root
        release_body = ready_choice(source, combat, prompt)
        release = await request(client, 'human-original-ready-release', url + '/reaction', headers, release_body)

    for item in (session, combat, caster):
        await db_session.refresh(item)
    replay = await request(client, f'{controller}-original-wave-after-weapon', url + route, headers, payload)
    row = next(entry for entry in replay['target_results'] if entry['target_id'] == enemy_id)
    forced = row['forced_movement']
    ready, = forced['ready_action_results']
    assert ready['target_id'] == enemy_id and ready['actor_id'] == source.id and ready['attack_result']['d20'] == 10
    assert ready['attack_result']['attack_total'] == 17
    assert tuple(value for sides, value in rolls if sides == 8) == (5, 7, 3)
    assert tuple(value for sides, value in rolls if sides == 20) == (20, 1, 10)
    stored = session.game_state['enemies'][0]
    facts = {'npc_hp': stored['hp_current'], 'npc_slots': stored['spell_slots'],
        'npc_position': combat.entity_positions[enemy_id], 'watch_position': combat.entity_positions[sentinel.id],
        'watch_hp': sentinel.hp_current, 'primary_slots': caster.spell_slots, 'ready_damage': ready.get('damage', 0),
        'ready_total': ready['attack_result']['attack_total'], 'wave_damage': row['damage'],
        'displacement_distance_ft': forced['distance_ft'], 'dice': rolls,
        'receipt_keys': sorted(read_gameplay_state(session).adjudication.combat_commands)}
    capture(f'{controller}-observed', facts)
    assert release.get('pending_counterspell') and release['pending_movement'], facts
    assert stored['hp_current'] == 88 and stored['spell_slots'] == {'1st': 0}
    assert combat.entity_positions[enemy_id] == {'x': 4, 'y': 5}
