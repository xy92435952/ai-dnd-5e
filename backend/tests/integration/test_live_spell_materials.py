from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_banishment_cast import setup as banish_setup
from tests.integration.test_ordinary_spell_materials import setup as ordinary_setup

pytestmark = pytest.mark.integration


def token(target='target'):
    return {'name': 'Rejected Emblem', 'distasteful_to': [target]}


@pytest.mark.parametrize('two_stage', [False, True])
async def test_upcast_banishment_checks_every_selected_target(client, db_session, spell_battle, monkeypatch, two_stage):
    session, hero, combat, headers, _ = spell_battle
    url, body = await banish_setup(db_session, spell_battle, monkeypatch)
    enemy = {**deepcopy(session.game_state['enemies'][0]), 'id': 'target-two', 'name': 'Second target'}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.entity_positions = {**combat.entity_positions, 'target-two': {'x': 7, 'y': 5}}
    hero.equipment = {'gear': [token()]}
    body.update(target_id=None, target_ids=['target', 'target-two'], spell_level=5)
    await db_session.commit()
    endpoint = '/spell-roll' if two_stage else '/spell'
    rejected = await client.post(url+endpoint, headers=headers, json=body)
    assert rejected.status_code == 400 and '目标' in rejected.text, rejected.text
    await db_session.refresh(hero)
    assert hero.spell_slots['5th'] == 2
    hero.equipment = {'gear': [{**token(), 'distasteful_to': ['target', 'target-two']}]}
    await db_session.commit()
    response = await client.post(url+endpoint, headers=headers, json=body)
    assert response.status_code == 200, response.text
    if two_stage:
        response = await client.post(url+'/spell-confirm', headers=headers,
            json={'pending_spell_id': response.json()['pending_spell_id']})
        assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.spell_slots['5th'] == 1


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_banishment_validates_actual_target_before_any_cost(client, db_session, spell_battle, monkeypatch, route):
    _, hero, combat, headers, _ = spell_battle
    url, body = await banish_setup(db_session, spell_battle, monkeypatch)
    if route == 'ready-action':
        body.update(action_type='spell', trigger='target_moves')
    hero.equipment = {'gear': [token('unrelated')], 'gold': 37}
    await db_session.commit()
    snapshot = (await client.get(url, headers=headers)).json()['entities'][hero.id]
    assert snapshot['spell_material_status']['5e_2014:spell:banishment'] is None
    assert 'equipment' not in snapshot
    rejected = await client.post(url+'/'+route, headers=headers, json=body)
    assert rejected.status_code == 400 and '目标' in rejected.text, rejected.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['4th'] == 2 and not combat.turn_states
    hero.equipment = {'gear': [token()], 'gold': 37}
    await db_session.commit()
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if route == 'spell-roll':
        route = 'spell-confirm'
        body = {'pending_spell_id': result.json()['pending_spell_id']}
        result = await client.post(url+'/'+route, headers=headers, json=body)
        assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 1 and hero.equipment == {'gear': [token()], 'gold': 37}
    hero.equipment = {'gear': [], 'gold': 37}
    await db_session.commit()
    assert (await client.post(url+'/'+route, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 1


async def test_banishment_unpaid_confirmation_revalidates_material_link(client, db_session, spell_battle, monkeypatch):
    _, hero, combat, headers, _ = spell_battle
    url, body = await banish_setup(db_session, spell_battle, monkeypatch)
    hero.equipment = {'gear': [token()]}
    await db_session.commit()
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    hero.equipment = {'gear': [token('unrelated')]}
    await db_session.commit()
    cancelled = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert cancelled.status_code == 200 and cancelled.json()['cancelled'], cancelled.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['4th'] == 2
    assert not combat.turn_states[hero.id].get('pending_spell')
    assert not combat.turn_states[hero.id].get('action_used')
    hero.equipment = {'gear': [token()]}
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == cancelled.json()


@pytest.mark.parametrize('matched', [False, True])
async def test_enemy_banishment_material_precedes_counterspell_window(client, db_session, spell_battle, monkeypatch, matched):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    await banish_setup(db_session, spell_battle, monkeypatch)
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 2}
    state = deepcopy(session.game_state)
    state['enemies'][0].update(known_spells=['驱逐术'], spell_slots={'4th': 2},
        equipment={'gear': [token(hero.id if matched else 'unrelated')]})
    session.game_state = state
    combat.turn_order = list(reversed(combat.turn_order))
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '驱逐术',
        'spell_level': 4, 'target_id': hero.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target', 'request_id': str(uuid4())})
    assert result.status_code == 200, result.text
    assert bool(result.json().get('reaction_prompt')) is matched, result.text
    await db_session.refresh(session); await db_session.refresh(hero)
    # Legal casting pays before the counterspell window; missing material never pays.
    assert hero.spell_slots['3rd'] == 2
    assert session.game_state['enemies'][0]['spell_slots']['4th'] == 2 - int(matched)
    assert decision.await_count == 1


@pytest.mark.parametrize('matched', [False, True])
async def test_party_ai_banishment_validates_selected_target(client, db_session, spell_battle, monkeypatch, matched):
    from tests.integration.test_ai_control_handoff_budget import setup as ai_setup, control
    _, hero, _, headers, _ = spell_battle
    await banish_setup(db_session, spell_battle, monkeypatch)
    url, base, decision = await ai_setup(client, db_session, spell_battle[:4], monkeypatch)
    decision.return_value = {'action_type': 'spell', 'action_name': '驱逐术',
        'spell_level': 4, 'target_id': 'target', '_planned': True}
    hero.equipment = {'gear': [token('target' if matched else 'unrelated')]}
    await db_session.commit()
    await control(client, spell_battle[:4], 'ai')
    response = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 2-int(matched)


@pytest.mark.parametrize('two_stage', [False, True])
async def test_ice_storm_requires_dust_and_water_and_replays_without_materials(client, db_session, spell_battle, two_stage):
    _, hero, _, headers, _ = spell_battle
    url, body, _ = await ordinary_setup(db_session, spell_battle, 'Ice Storm')
    hero.spell_slots = {'4th': 2}
    hero.equipment = {'gear': ['Dust'], 'gold': 37}
    await db_session.commit()
    route = '/spell-roll' if two_stage else '/spell'
    rejected = await client.post(url+route, headers=headers, json=body)
    assert rejected.status_code == 400 and '材料' in rejected.text, rejected.text
    hero.equipment = {'gear': ['Dust', 'Water'], 'gold': 37}
    await db_session.commit()
    result = await client.post(url+route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if two_stage:
        route, body = '/spell-confirm', {'pending_spell_id': result.json()['pending_spell_id']}
        result = await client.post(url+route, headers=headers, json=body)
        assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 1 and hero.equipment == {'gear': ['Dust', 'Water'], 'gold': 37}
    hero.equipment = {'gear': [], 'gold': 37}
    await db_session.commit()
    assert (await client.post(url+route, headers=headers, json=body)).json() == result.json()


async def test_paid_ready_banishment_releases_after_materials_are_removed(client, db_session, shield_battle,
        monkeypatch, combat_turn_intent, combat_server_dice):
    from tests.integration.test_banishment_ready_saves import setup
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source = await setup(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    await db_session.refresh(caster)
    assert caster.spell_slots['4th'] == 1
    caster.equipment = {'gear': []}
    await db_session.commit()
    combat_server_dice(d20=[20])
    released = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    await db_session.refresh(caster); await db_session.refresh(combat)
    assert caster.spell_slots['4th'] == 1 and caster.equipment == {'gear': []}
    assert combat.turn_states[source]['reaction_used']
    assert ward.id in combat.entity_positions
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == released.json(), replay.text
