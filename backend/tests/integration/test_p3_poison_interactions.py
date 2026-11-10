"""Antitoxin uses the admitted item command; elapsed time remains authoritative."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_campaign_character_commands import intent
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip
from tests.integration.test_c208_poison_spray import poison_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_antitoxin_http_drink_preserves_poison_and_original_receipt_then_world_time(
        client, db_session, spell_battle):
    session, hero, combat, headers, _ = spell_battle
    equip(hero)
    hero.equipment = {**hero.equipment, 'gear':[
        *(hero.equipment.get('gear') or []), {'name':'Antitoxin'}, {'name':'Antitoxin'}]}
    hero.conditions = ['poisoned']
    hero.condition_durations = {'poisoned': 10}
    enter_combat_clock(session, combat)
    await db_session.commit()
    body = await intent(client, hero, headers, item_name='Antitoxin')
    url = f'/characters/{hero.id}/use-item'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    await db_session.refresh(hero)
    assert 'poisoned' in hero.conditions
    assert hero.condition_durations['antitoxin']['rounds'] == 600
    assert 'removed_condition' not in result
    assert 'condition_sources' not in response.text
    assert len([g for g in hero.equipment['gear'] if isinstance(g,dict) and g.get('name') == 'Antitoxin']) == 1
    saved = deepcopy((hero.conditions, hero.condition_durations, hero.equipment))
    assert (await client.post(url, headers=headers, json=body)).json() == result
    await db_session.refresh(hero)
    assert saved == (hero.conditions, hero.condition_durations, hero.equipment)
    tick = world_tick(session)
    ended = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id':combat.id, 'request_id':str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert world_tick(session) == tick + 1
    assert hero.condition_durations['antitoxin']['rounds'] == 599
    before_read = deepcopy((hero.conditions, hero.condition_durations, hero.class_resources))
    read = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert read.status_code == 200 and '_condition_time_bookmarks' not in read.text
    await db_session.refresh(hero)
    assert before_read == (hero.conditions, hero.condition_durations, hero.class_resources)
    _, first = await start_mending(client, session, hero, headers)
    assert first['credited_rounds'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert world_tick(session) == tick + 2
    assert hero.condition_durations['antitoxin']['rounds'] == 598
    assert 'poisoned' in hero.conditions


@pytest.mark.parametrize('protection', ['dwarf', 'antitoxin'])
async def test_poison_spray_http_uses_poison_advantage_and_replay_keeps_original_save(
        client, db_session, poison_battle, combat_server_dice, protection):
    session, hero, combat, headers, body = poison_battle
    from services.item_effects import apply_item_effect
    hero.hp_current = 100
    hero.race = 'Dwarf' if protection == 'dwarf' else 'Human'
    if protection == 'antitoxin':
        # Effect setup here; the separate admitted item HTTP case proves paying
        # and saving the dose. This case isolates the actual spell save route.
        apply_item_effect(actor=hero, item_name='Antitoxin',
            item_data={'consumable':True, 'effect':'antitoxin'})
    await db_session.commit()
    combat_server_dice(d20=[1,20], damage=[5])
    body = {**body, 'target_ids':[hero.id]}
    url = f'/game/combat/{session.id}/spell'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == 0, result
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 100 and combat.turn_states[hero.id]['action_used']
    assert hero.spell_slots == {'1st':3}
    # Paid replay cannot consult a new race, a disappeared dose or fresh dice.
    hero.race, hero.conditions, hero.condition_durations = 'Human', [], {}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[12])
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    await db_session.refresh(hero)
    assert hero.hp_current == 100
