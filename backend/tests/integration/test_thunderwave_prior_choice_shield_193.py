"""Native Thunderwave origin admission and a real pre-movement Cutting Words choice."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_thunderwave_area_148 import push_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


async def test_original_preparation_fingerprint_checked_before_any_cast_dice(
        client, db_session, push_battle, recorded_dice):
    session, caster, combat, headers, body, sentinel = push_battle
    url = f'/game/combat/{session.id}'
    body = {**body, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    rolled = await request(client, 'origin-prepared', url + '/spell-roll', headers, body)
    await db_session.refresh(session)
    good = read_gameplay_state(session)
    bad = read_gameplay_state(session)
    bad.adjudication.combat_commands[f"spell-roll:{body['request_id']}"].fingerprint = '0' * 64
    write_gameplay_state(session, bad)
    await db_session.commit()
    rng, dice = recorded_dice
    rng(d20=[20, 20], damage=[5, 7])
    confirm = {'pending_spell_id': rolled['pending_spell_id']}
    rejected = await client.post(url + '/spell-confirm', headers=headers, json=confirm)
    capture('origin-wrong-fingerprint', rejected.json(), status=rejected.status_code, request=confirm)
    assert rejected.status_code == 409 and not dice, rejected.text
    await db_session.refresh(caster)
    await db_session.refresh(sentinel)
    await db_session.refresh(session)
    assert caster.spell_slots['1st'] == 3 and sentinel.hp_current == 100
    assert session.game_state['enemies'][0]['hp_current'] == 100
    write_gameplay_state(session, good)
    await db_session.commit()
    settled = await request(client, 'origin-valid-restored', url + '/spell-confirm', headers, confirm)
    assert settled['damage'] == 12 and dice == [(20, 20), (20, 20), (8, 5), (8, 7)]
    assert await request(client, 'origin-confirm-retry', url + '/spell-confirm', headers, confirm) == settled


@pytest.mark.parametrize('prior', ['words', 'indomitable'])
async def test_earlier_area_choice_then_auto_ready_shield_retains_actual_three_parents(
        client, db_session, push_battle, combat_turn_intent, recorded_dice, prior):
    session, caster, combat, headers, body, sentinel = push_battle
    url = f'/game/combat/{session.id}'

    async def play(label, route='', payload=None):
        return await request(client, f'{prior}-{label}', url + route, headers, payload)

    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    enemies = deepcopy(session.game_state['enemies'])
    npc = enemies[0]
    npc.update(char_class='Wizard', level=5, equipment={}, class_resources={}, conditions=[],
        condition_durations={}, ability_scores={'con': 10, 'int': 16}, spell_slots={'1st': 1},
        known_spells=['Shield'], prepared_spells=['Shield'])
    npc['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    caster.known_spells = caster.prepared_spells = ['Thunderwave', 'Counterspell']
    caster.spell_slots = {'1st': 3, '3rd': 1}
    if prior == 'words':
        sentinel.char_class, sentinel.subclass, sentinel.level = 'Bard', 'Lore', 5
        sentinel.class_resources = {'bardic_inspiration_remaining': 1}
    set_character_control(session, sentinel, user_id=caster.user_id)
    combat.grid_data = {}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, sentinel.id: {'x': 3, 'y': 6},
        'target': {'x': 3, 'y': 5}, source.id: {'x': 5, 'y': 4}}
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()
    declaration = await combat_turn_intent(session.id, {'entity_id': source.id, 'action_type': 'attack',
        'target_id': 'target', 'trigger': 'target_moves', 'trigger_match': 'enters_reach'})
    await play('ready', '/ready-action', declaration)
    await play('end-ready-turn', '/end-turn', await combat_turn_intent(session.id))
    await request(client, f'{prior}-native-handoff', f'/game/sessions/{session.id}/characters/{source.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    await db_session.refresh(combat)
    rng, dice = recorded_dice
    rng(d20=[20, 1, 10] if prior == 'words' else [1, 20, 1, 10], damage=[5, 7, 3])
    body = {**body, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat), 'area_face_offset_ft': 5}
    preparation = await play('spell-roll', '/spell-roll', body)
    confirm = {'pending_spell_id': preparation['pending_spell_id']}
    waiting = await play('spell-confirm', '/spell-confirm', confirm)
    assert not waiting.get('damage')
    board = await play('board')
    if prior == 'words':
        prompt = board['turn_states'][sentinel.id]['pending_attack_reaction']
        assert prompt['trigger'] == 'area_shared_damage' and dice == [(20, 20), (20, 1), (8, 5), (8, 7)]
    else:
        prompt = board['turn_states'][sentinel.id]['pending_indomitable']
        assert prompt['trigger'] == 'failed_saving_throw' and dice == [(20, 1)]
    earlier = {'character_id': sentinel.id, 'combat_id': combat.id,
        'reaction_type': 'decline' if prior == 'words' else 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id'],
        **({'pending_spell_id': prompt['pending_spell_id']} if prompt.get('pending_spell_id') else {})}
    after = await play('choice', '/reaction', earlier)
    assert after.get('pending_counterspell') and after['pending_movement'], after
    await db_session.refresh(session)
    await db_session.refresh(sentinel)
    assert sentinel.hp_current == 94
    assert sentinel.class_resources['bardic_inspiration_remaining' if prior == 'words' else 'indomitable_remaining'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == 88
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert {row['key'] for row in window.cast_state['movement_receipts']} == {
        f"spell-roll:{body['request_id']}", f"spell-confirm:{confirm['pending_spell_id']}",
        f"reaction:{earlier['pending_reaction_id']}"}
    board = await play('shield-board')
    shield = board['turn_states'][caster.id]['pending_spell_reaction']
    choice = counter_choice(caster, combat, shield, 'counterspell', spell_slot_level=3)
    terminal = await play('counter-shield', '/reaction', choice)
    assert not terminal['pending_movement'] and not terminal['pending_counterspell']
    root = await play('terminal-spell', '/spell-confirm', confirm)
    assert root['damage'] == 18 and root['target_results'][1]['new_hp'] == 83
    assert root['target_results'][1]['forced_movement']['distance_ft'] == 10
    assert await play('final-confirm-retry', '/spell-confirm', confirm) == root
    replay = await play('final-choice-retry', '/reaction', earlier)
    assert not replay['pending_movement'] and not replay['pending_counterspell']
    assert await play('final-choice-again', '/reaction', earlier) == replay
    assert dice == ([(20, 1)] if prior == 'indomitable' else []) + [(20, 20), (20, 1), (8, 5), (8, 7), (20, 10), (8, 3)]
