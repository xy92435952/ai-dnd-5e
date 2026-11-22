"""Native elemental contacts, paid defenses and real nested Counterspell windows."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.combat_banishment_service import LEDGER_KEY
from services.combat_death_save_service import turn_token
from tests.integration.test_indomitable_hazards import hazard_battle, add_passenger  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle  # noqa: F401
from tests.integration.test_banishment_return_commands import setup as setup_return
from tests.integration.test_hazard_absorb_native_156 import dice_plan, absorb_choice
from tests.integration.test_hazard_absorb_return_158 import allow_absorb, window, safe, snapshot
from tests.integration.test_long_casting_counterspell import choice as counter_choice, prompt as counter_prompt

pytestmark = pytest.mark.integration


async def add_counter_pair(db, session, ward, combat):
    scores = {'str': 10, 'dex': 10, 'con': 14, 'int': 16, 'wis': 10, 'cha': 10}
    peer = Character(id=str(uuid4()), session_id=session.id, user_id=ward.user_id,
        name='Counter witness159', is_player=False, race='Human', char_class='Wizard', level=5,
        hp_current=40, ability_scores=scores, derived=calc_derived('Wizard', 5, scores),
        equipment={}, class_resources={}, conditions=[], condition_durations={},
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    db.add(peer)
    await db.flush()
    set_character_control(session, peer, user_id=ward.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Wizard', level=5, equipment={}, class_resources={},
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1},
        ability_scores=scores, derived={**calc_derived('Wizard', 5, scores), 'hp_max': 100})
    session.game_state = {**session.game_state, 'enemies': enemies,
        'companion_ids': [*session.game_state.get('companion_ids', []), peer.id]}
    combat.entity_positions = {**combat.entity_positions,
        enemies[0]['id']: {'x': 6, 'y': 3}, peer.id: {'x': 4, 'y': 3}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': peer.id, 'name': peer.name, 'is_player': True, 'is_enemy': False}]
    combat.grid_data = {key: {**cell, 'damage_dice': '2d6'} if isinstance(cell, dict)
                        and cell.get('damage_type') == 'fire' else cell
                        for key, cell in combat.grid_data.items()}
    await db.commit()
    return peer


def safe_counter(value):
    safe(value)
    if isinstance(value, dict):
        assert not {'pending_snapshot', 'cast_state', 'target_snapshot', 'instant_counter_windows',
                    'hazard_absorb_counter'}.intersection(value)
        for child in value.values():
            safe_counter(child)
    elif isinstance(value, list):
        for child in value:
            safe_counter(child)


async def state(db, session, ward, peer, combat):
    original = await snapshot(db, session, ward, combat)
    await db.refresh(peer)
    return original, deepcopy((peer.spell_slots, peer.class_resources, peer.hp_current))


async def paid_window(client, db, session, ward, peer, combat, headers, url, absorb, parent):
    paid = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert paid.status_code == 200 and paid.json().get('pending_counterspell'), paid.text
    safe_counter(paid.json())
    for obj in (session, ward, combat):
        await db.refresh(obj)
    assert ward.hp_current == 60 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert combat.turn_states[ward.id]['reaction_used']
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    assert 'absorb_elements' not in ward.class_resources
    active = list(read_gameplay_state(session).adjudication.instant_counter_windows.values())
    assert len(active) == 1 and active[0].cast_state['parent_kind'] == 'hazard_absorb'
    initial = await counter_prompt(client, session, peer, headers)
    safe_counter(initial)
    before = await state(db, session, ward, peer, combat)
    for _ in range(2):
        response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        safe_counter(response.json())
        assert response.json()['turn_states'][peer.id]['pending_spell_reaction'] == initial
    assert await state(db, session, ward, peer, combat) == before
    again = await client.post(url + '/reaction', headers=headers, json=absorb)
    assert again.status_code == 200 and again.json() == paid.json(), again.text
    resumed_parent = await client.post(url + parent[0], headers=headers, json=parent[1])
    assert resumed_parent.status_code == 200 and resumed_parent.json().get('pending_counterspell'), resumed_parent.text
    return initial


async def assert_terminal_replays(client, db, session, ward, peer, combat, headers, url, commands):
    before = await state(db, session, ward, peer, combat)
    for endpoint, command in commands:
        one = await client.post(url + endpoint, headers=headers, json=command)
        two = await client.post(url + endpoint, headers=headers, json=command)
        assert one.status_code == two.status_code == 200, (one.text, two.text)
        assert one.json() == two.json()
        safe_counter(one.json())
        assert not any(one.json().get(key) for key in (
            'pending_counterspell', 'pending_save', 'pending_movement', 'pending_damage', 'pending_concentration'))
        assert one.json().get('reaction_prompt') is None
    assert await state(db, session, ward, peer, combat) == before


@pytest.mark.parametrize('reply,damage', [('decline', 12), ('counterspell', 6)])
async def test_move_paid_absorb_counter_or_counter_counter_preserves_original_damage(
    client, db_session, hazard_battle, monkeypatch, reply, damage,
):
    session, ward, combat, headers, move = hazard_battle
    await allow_absorb(db_session, ward)
    peer = await add_counter_pair(db_session, session, ward, combat)
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[6, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    absorb = absorb_choice(ward, combat, await window(client, url, headers, ward))
    prompt = await paid_window(client, db_session, session, ward, peer, combat, headers, url,
        absorb, ('/move', move))
    answer = counter_choice(peer, combat, prompt, reply,
        **({'spell_slot_level': 3} if reply == 'counterspell' else {}))
    if reply == 'counterspell':
        before = await state(db_session, session, ward, peer, combat)
        unauth = await client.post(url + '/reaction', json=answer)
        assert unauth.status_code in {401, 403}, unauth.text
        wrong = await client.post(url + '/reaction', headers=headers,
            json={**answer, 'target_id': ward.id})
        assert wrong.status_code == 409, wrong.text
        assert await state(db_session, session, ward, peer, combat) == before
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    await db_session.refresh(ward)
    await db_session.refresh(peer)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == 60 - damage and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': int(reply != 'counterspell')}
    assert ('absorb_elements' in ward.class_resources) is (reply == 'counterspell')
    if reply == 'counterspell':
        assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    assert combat.entity_positions[ward.id] == {'x': 3, 'y': 1}
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not any(queues.values()) and len(calls) == 3
    await assert_terminal_replays(client, db_session, session, ward, peer, combat, headers, url,
        [('/move', move), ('/reaction', absorb), ('/reaction', answer)])
    assert len(calls) == 3


async def test_noncurrent_return_nested_counter_resumes_same_concentration_end_event(
    client, db_session, turn_hazard_battle, monkeypatch,
):
    session, caster, ward, combat, headers, url = turn_hazard_battle
    await allow_absorb(db_session, ward)
    peer = await add_counter_pair(db_session, session, ward, combat)
    url, headers, endpoint, command = await setup_return(db_session, turn_hazard_battle, 'concentration')
    token = turn_token(combat)
    queues, calls = dice_plan(monkeypatch, d20=[1], damage=[6, 6])
    first = await client.post(url + endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    absorb = absorb_choice(ward, combat, await window(client, url, headers, ward))
    prompt = await paid_window(client, db_session, session, ward, peer, combat, headers, url,
        absorb, (endpoint, command))
    assert combat.turn_order[combat.current_turn_index]['character_id'] == caster.id != ward.id
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    original = deepcopy(combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event'])
    answer = counter_choice(peer, combat, prompt, 'counterspell', spell_slot_level=3)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_counterspell'), done.text
    await db_session.refresh(ward)
    await db_session.refresh(peer)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == 54 and ward.spell_slots == {'1st': 2, '3rd': 0}
    assert peer.spell_slots == {'3rd': 0} and turn_token(combat) == token
    event = combat.grid_data[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    assert event['id'] == original['id'] and event['status'] == 'complete'
    assert event['hazard_result']['rolled_damage'] == 12 and event['hazard_result']['final_damage'] == 6
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not any(queues.values()) and len(calls) == 3
    await assert_terminal_replays(client, db_session, session, ward, peer, combat, headers, url,
        [(endpoint, command), ('/reaction', absorb), ('/reaction', answer)])
    assert len(calls) == 3
