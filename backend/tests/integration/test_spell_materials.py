"""Real spell commands must validate the caster's materials before paying."""
from copy import deepcopy
from uuid import uuid4
import pytest
from tests.integration.test_mage_armor import knight, fighter_battle  # noqa: F401
from tests.integration.test_mage_armor_commands import setup as armor_setup

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action', 'exploration'])
async def test_missing_materials_never_pay(client, db_session, fighter_battle, route):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    if route == 'exploration':
        url, body = await armor_setup(client, db_session, fighter_battle)
    else:
        url += '/'+route
        if route == 'ready-action':
            body.update(action_type='spell', trigger='target_moves')
    hero.equipment = {'gold': 1000, 'gear': ['Arcane Focus']}
    await db_session.commit()
    before = deepcopy((hero.equipment, hero.spell_slots, hero.class_resources))
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 400 and '材料' in response.json()['detail'], response.text
    await db_session.refresh(hero)
    assert (hero.equipment, hero.spell_slots, hero.class_resources) == before
    assert 'mage_armor' not in hero.conditions
    if route != 'exploration':
        await db_session.refresh(combat)
        assert not combat.turn_states.get(hero.id, {}).get('action_used')


async def test_confirmation_rechecks_unpaid_material_but_replay_does_not(client, db_session, fighter_battle):
    _, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    hero.equipment = {'gear':['Component Pouch'], 'gold':5}
    await db_session.commit()
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id':proposal.json()['pending_spell_id']}
    hero.equipment = {'gear':[], 'gold':5}
    await db_session.commit()
    rejected = await client.post(url+'/spell-confirm',headers=headers,json=request)
    assert rejected.status_code == 200 and rejected.json()['cancelled'] and '材料' in rejected.json()['narration'], rejected.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3 and not combat.turn_states[hero.id].get('pending_spell')
    hero.equipment = {'gear':['鞣制皮革'], 'gold':5}
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm',headers=headers,json=request)).json() == rejected.json()
    proposal = await client.post(url+'/spell-roll',headers=headers,json={**body,'request_id':str(uuid4())})
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id':proposal.json()['pending_spell_id']}
    accepted = await client.post(url+'/spell-confirm',headers=headers,json=request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(hero)
    assert hero.equipment == {'gear':['鞣制皮革'], 'gold':5}
    assert hero.spell_slots['1st'] == 2
    hero.equipment = {'gear':[]}
    await db_session.commit()
    replay = await client.post(url+'/spell-confirm',headers=headers,json=request)
    assert replay.status_code == 200 and replay.json() == accepted.json(), replay.text


async def test_exploration_options_explain_missing_materials_read_only(client, db_session, fighter_battle):
    _, hero, _, headers = fighter_battle
    url, _ = await armor_setup(client, db_session, fighter_battle)
    hero.equipment = {}
    await db_session.commit()
    result = await client.get(url, headers=headers)
    assert result.status_code == 200 and '材料' in result.json()['cast_reason']
    await db_session.refresh(hero)
    assert hero.equipment == {} and hero.spell_slots['1st'] == 3


async def test_purchase_material_pouch_then_cast_and_dismiss_through_real_commands(client, db_session, fighter_battle):
    from tests.integration.test_inventory_endpoints import _command_request
    from tests.integration.test_mage_armor_commands import command
    from services.gameplay_domain import read_gameplay_state
    session, hero, _, headers = fighter_battle
    url, _ = await armor_setup(client, db_session, fighter_battle)
    hero.equipment = {'gear': [], 'gold': 100}
    await db_session.commit()
    result = await _command_request(client, 'post', f'/characters/{hero.id}/shop/buy', headers=headers,
        json={'item_name': 'Component Pouch', 'item_category': 'gear', 'quantity': 1})
    assert result.status_code == 200, result.text
    assert result.json()['gold_remaining'] == 75
    cast = await command(client, url, headers, operation='cast', target_id=hero.id, spell_level=1)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(hero)
    assert hero.equipment['gear'][0]['name'] == 'Component Pouch'
    assert hero.equipment['gold'] == 75 and hero.spell_slots['1st'] == 2
    effect_id = hero.condition_durations['mage_armor']['effect_id']
    hero.equipment = {'gear': [], 'gold': 75}
    await db_session.commit()
    dismiss = await command(client, url, headers, operation='dismiss', target_id=hero.id, effect_id=effect_id)
    assert dismiss.status_code == 200, dismiss.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert 'mage_armor' not in hero.conditions
    assert hero.spell_slots['1st'] == 2 and read_gameplay_state(session).world.clock.subminute_rounds == 2


@pytest.mark.parametrize('legacy', [False, True])
async def test_paid_ready_survives_material_removal_and_replays_once(client, db_session, fighter_battle,
        combat_turn_intent, legacy):
    from models import Character
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    ally = Character(name='Ready ally', user_id=hero.user_id, session_id=session.id, is_player=True,
        char_class='Fighter', race='Human', level=1, hp_current=20, ability_scores=hero.ability_scores,
        derived=hero.derived, equipment={}, conditions=[], condition_durations={})
    db_session.add(ally)
    await db_session.flush()
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    set_character_control(session, ally, user_id=hero.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    body.update(action_type='spell', trigger='target_moves', target_id=ally.id)
    declared = await client.post(url+'/ready-action', headers=headers, json=body)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    ready = combat.turn_states[hero.id]['ready_action']
    assert ready['material_cost']['item_name'] == 'Component Pouch'
    if legacy:
        states = deepcopy(combat.turn_states)
        states[hero.id]['ready_action'].pop('material_cost')
        combat.turn_states = states
    hero.equipment = {'gear': []}
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': ally.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert hero.spell_slots['1st'] == 2 and hero.equipment == {'gear': []}
    assert ally.condition_durations['mage_armor']['source_id'] == hero.id
    replay = await client.post(url+'/ready-action', headers=headers, json=body)
    assert replay.status_code == 200, replay.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 2


async def test_ai_cannot_execute_a_stale_material_eligible_decision(client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    _, hero, _, headers = fighter_battle
    url, _ = await knight(db_session, fighter_battle)
    _, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    decisions.return_value = {'action_type': 'spell', 'action_name': '魔法护甲', 'spell_level': 1,
        'target_id': hero.id, '_planned': True}
    hero.equipment = {'gear': ['Arcane Focus'], 'gold': 99}
    await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3 and 'mage_armor' not in hero.conditions
    assert hero.equipment == {'gear': ['Arcane Focus'], 'gold': 99}


async def test_battle_material_preview_is_read_only_and_does_not_expose_inventory(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, _ = await knight(db_session, fighter_battle)
    hero.equipment = {'gear': [], 'gold': 123}
    await db_session.commit()
    before = deepcopy((hero.equipment, hero.spell_slots, session.game_state, combat.turn_states))
    for _ in range(2):
        snapshot = await client.get(url, headers=headers)
        actor = snapshot.json()['entities'][hero.id]
        assert '材料' in actor['spell_material_status']['5e_2014:spell:mage-armor']
        assert 'equipment' not in actor
    await db_session.refresh(hero)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert (hero.equipment, hero.spell_slots, session.game_state, combat.turn_states) == before
