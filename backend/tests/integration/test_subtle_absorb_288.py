"""The original injury and its receipts survive a paid, imperceptible Absorb Elements."""
import pytest

from services.exploration_counter_context import budget
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_hazard_absorb_counterspell_159 import add_counter_pair, assert_terminal_replays
from tests.integration.test_hazard_absorb_native_156 import absorb_choice, dice_plan
from tests.integration.test_hazard_absorb_return_158 import allow_absorb, window
from tests.integration.test_indomitable_hazards import hazard_battle  # noqa: F401
from tests.integration.test_world_absorb_counter_165 import complete_state, world_counter  # noqa: F401

pytestmark = pytest.mark.integration


def subtle_absorber(actor):
    actor.char_class, actor.level, actor.subclass = 'Sorcerer', 5, 'Draconic Bloodline'
    actor.known_spells, actor.prepared_spells = ['Absorb Elements'], []
    actor.class_resources = {'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 5}
    actor.equipment = {'gear': [{'name': 'Chalk', 'held': True}, {'name': 'Torch', 'held': True}]}


async def test_move_subtle_absorption_keeps_the_original_roll_and_position(client, db_session,
        hazard_battle, monkeypatch):
    session, ward, combat, headers, move = hazard_battle
    await allow_absorb(db_session, ward)
    subtle_absorber(ward)
    await db_session.commit()
    peer = await add_counter_pair(db_session, session, ward, combat)
    queues, rolls = dice_plan(monkeypatch, d20=[1], damage=[6, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200 and ward.hp_current == 60, first.text
    incoming = await window(client, url, headers, ward)
    assert [(item['spell_slot_level'], item.get('metamagic')) for item in incoming['options']] == [
        (1, 'subtle'), (3, 'subtle')]
    request = {**absorb_choice(ward, combat, incoming), 'metamagic': 'subtle'}
    paid = await client.post(url + '/reaction', headers=headers, json=request)
    assert paid.status_code == 200 and not paid.json().get('pending_counterspell'), paid.text
    for item in (ward, peer, combat, session):
        await db_session.refresh(item)
    assert ward.hp_current == 54 and ward.class_resources['sorcery_points'] == 4
    assert ward.spell_slots == {'1st': 2, '3rd': 0}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 1}
    assert peer.spell_slots == {'3rd': 1}
    assert combat.entity_positions[ward.id] == {'x': 3, 'y': 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    await assert_terminal_replays(client, db_session, session, ward, peer, combat, headers, url,
        [('/move', move), ('/reaction', request)])
    assert rolls == [(1, 6, 6), (1, 6, 6), (1, 20, 1)] and not any(queues.values())


async def test_world_return_reprojects_subtle_and_replays_exact_payment(client, db_session, world_counter):
    session, hero, peer, headers, _, queues, rolls, parent = world_counter
    subtle_absorber(hero)
    await db_session.commit()
    url = f'/game/sessions/{session.id}'
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    pending = fresh.json()['game_state']['pending_exploration_reaction']
    assert [(option['spell_slot_level'], option.get('metamagic')) for option in pending['options']] == [
        (1, 'subtle'), (3, 'subtle')]
    request = {'prompt_id': pending['id'], 'character_id': hero.id, 'reaction_type': 'absorb_elements',
        'spell_slot_level': 3, 'metamagic': 'subtle'}
    result = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert result.status_code == 200 and not result.json()['exploration_reaction_prompt'], result.text
    terminal = await complete_state(db_session, session, hero, peer)
    assert hero.hp_current == 94 and hero.spell_slots == {'1st': 2, '3rd': 0}
    assert hero.class_resources['sorcery_points'] == 4 and peer.spell_slots == {'3rd': 2}
    assert set(budget(session).used) == {hero.id} and world_tick(session) == 0
    repeat = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert repeat.status_code == 200 and repeat.json() == result.json()
    changed = await client.post(url + '/exploration-reaction', headers=headers, json={**request, 'metamagic': None})
    assert changed.status_code == 409
    original = await client.post(url + '/banishment-returns', headers=headers, json=parent)
    assert original.status_code == 200 and original.json()['damage'] == 6, original.text
    assert await complete_state(db_session, session, hero, peer) == terminal
    assert sorted(rolls) == [(6, 6), (6, 6), (20, 1)] and not any(queues.values())
