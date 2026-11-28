from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from services.spell_service import SPELL_REGISTRY

pytestmark = pytest.mark.integration


async def setup(db, battle, name='Lightning Bolt'):
    session, hero, combat, headers, body = battle
    spell_name, spell = next((key, spell) for key, spell in SPELL_REGISTRY.items() if spell.get('name_en') == name)
    hero.level = 7
    hero.known_spells = hero.prepared_spells = [spell_name]
    hero.spell_slots = {'1st': 3, '2nd': 3, '3rd': 3}
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100, 'spell_save_dc': 16}
    hero.equipment = {'gear': [], 'gold': 19}
    target = hero.id if name in {'Fly', 'Invisibility'} else 'target'
    body = {**body, 'spell_name': spell_name, 'spell_level': spell['level'],
        'target_ids': [target], **({'aoe_center': '6_5'} if spell.get('aoe') else {})}
    if name == 'Slow':
        body['aoe_center'] = '5_5'
    await db.commit()
    return f'/game/combat/{session.id}', body, spell


# The nine original runtime adapters; later target/reaction paths have their own
# endpoint assertions in test_live_spell_materials/test_feather_fall_materials.
@pytest.mark.parametrize('name', ['Sleep', 'Shatter', 'Fear', 'Web',
    'Invisibility', 'Fly', 'Slow', 'Fireball', 'Lightning Bolt'])
@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_material_declarations_preserve_admission_and_paid_replay(client, db_session, spell_battle, name, route):
    session, hero, combat, headers, _ = spell_battle
    url, body, spell = await setup(db_session, spell_battle, name)
    if route == 'ready-action':
        body = {'entity_id': hero.id, 'action_type': 'spell', 'trigger': 'target_moves',
            'target_id': body['target_ids'][0], 'spell_name': body['spell_name'],
            'spell_level': spell['level'], 'expected_turn_token': body['expected_turn_token'],
            'request_id': body['request_id'], 'combat_id': combat.id}
    before = deepcopy((hero.equipment, hero.spell_slots))
    blocked = await client.post(url+'/'+route, headers=headers, json=body)
    if name in {'Invisibility', 'Fly'} or route == 'ready-action':
        assert blocked.status_code == 400, blocked.text
        hero.equipment = {'gear': ['Component Pouch']}
        await db_session.commit()
        still_blocked = await client.post(url+'/'+route, headers=headers, json=body)
        assert still_blocked.status_code == 400, still_blocked.text
        await db_session.refresh(hero); await db_session.refresh(combat)
        assert hero.spell_slots == before[1] and not combat.turn_states
        return
    assert blocked.status_code == 400 and '材料' in blocked.text, blocked.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert (hero.equipment, hero.spell_slots) == before and not combat.turn_states
    hero.equipment = {'gear': ['Component Pouch'], 'gold': 19}
    await db_session.commit()
    response = await client.post(url+'/'+route, headers=headers, json=body)
    assert response.status_code == 200, response.text
    retry_url, retry_body = url+'/'+route, body
    if route == 'spell-roll':
        retry_url, retry_body = url+'/spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
        response = await client.post(retry_url, headers=headers, json=retry_body)
        assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    slot = {1: '1st', 2: '2nd', 3: '3rd'}[spell['level']]
    assert hero.spell_slots[slot] == 2
    assert hero.equipment == {'gear': ['Component Pouch'], 'gold': 19}
    hero.equipment = {'gear': [], 'gold': 19}
    await db_session.commit()
    retry = await client.post(retry_url, headers=headers, json=retry_body)
    assert retry.status_code == 200 and retry.json() == response.json(), retry.text
    await db_session.refresh(hero)
    assert hero.spell_slots[slot] == 2


async def test_missing_one_part_cancels_unpaid_confirmation_and_keeps_original_result(client, db_session, spell_battle):
    _, hero, combat, headers, _ = spell_battle
    url, body, _ = await setup(db_session, spell_battle)
    hero.equipment = {'gear': ['Fur', 'Glass Rod'], 'gold': 19}
    await db_session.commit()
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    hero.equipment = {'gear': ['Fur'], 'gold': 19}
    await db_session.commit()
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['3rd'] == 3
    assert not combat.turn_states[hero.id].get('pending_spell') and not combat.turn_states[hero.id].get('action_used')
    hero.equipment = {'gear': ['Fur', 'Glass Rod'], 'gold': 19}
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result.json()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_actual_set_confirmation_fault_and_replay_pays_one_slot(client, db_session, spell_battle, monkeypatch, after_commit):
    import api.combat.spell_rolls as endpoint
    _, hero, _, headers, _ = spell_battle
    url, body, _ = await setup(db_session, spell_battle)
    hero.equipment = {'gear': ['Fur', 'Amber Rod'], 'gold': 19}
    await db_session.commit()
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    original = endpoint.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('ordinary component commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='ordinary component commit fault'):
            await client.post(url+'/spell-confirm', headers=headers, json=request)
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3-int(after_commit)
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 2 and hero.equipment == {'gear': ['Fur', 'Amber Rod'], 'gold': 19}
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result.json()


@pytest.mark.parametrize('has_material', [False, True])
async def test_enemy_ai_material_check_precedes_counterspell_and_slot(client, db_session, spell_battle, monkeypatch, has_material):
    from services import ai_combat_agent
    session, hero, combat, headers, _ = spell_battle
    await setup(db_session, spell_battle, 'Fireball')
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    enemy = {'id': 'target', 'name': 'Enemy mage', 'hp_current': 100,
        'known_spells': ['火球术'], 'spell_slots': {'3rd': 2},
        'equipment': {'gear': ['Component Pouch'] if has_material else [], 'weapons': [], 'gold': 99},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16}, 'conditions': []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    # A paid cast must also be legal: keep the enemy outside its own Fireball.
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 11, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火球术',
        'spell_level': 3, 'target_id': hero.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    result = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})
    assert result.status_code == 200, result.text
    assert bool(result.json().get('reaction_prompt')) is has_material, result.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 2 - int(has_material)
    assert session.game_state['enemies'][0]['equipment'] == enemy['equipment']
    assert decision.await_count == 1


@pytest.mark.parametrize('has_material', [False, True])
async def test_ai_controlled_party_character_uses_the_same_complete_set(client, db_session, spell_battle, monkeypatch, has_material):
    from tests.integration.test_ai_control_handoff_budget import setup as ai_setup, control
    _, hero, _, headers, _ = spell_battle
    await setup(db_session, spell_battle)
    url, base, decision = await ai_setup(client, db_session, spell_battle[:4], monkeypatch)
    decision.return_value = {'action_type': 'spell', 'action_name': '闪电箭',
        'spell_level': 3, 'target_id': 'target', '_planned': True}
    hero.equipment = {'gear': ['Fur', 'Glass Rod'] if has_material else ['Fur'], 'gold': 37}
    await db_session.commit()
    await control(client, spell_battle[:4], 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3-int(has_material)
    assert hero.equipment['gear'] == (['Fur', 'Glass Rod'] if has_material else ['Fur'])
    assert hero.equipment['gold'] == 37


async def test_current_multiplayer_controller_alone_can_supply_and_cast(client, db_session, spell_battle):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, _, headers, _ = spell_battle
    url, body, _ = await setup(db_session, spell_battle)
    guest = User(username='ordinary-material-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
                       SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    set_character_control(session, hero, user_id=hero.user_id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/spell', headers=guest_headers, json=body)).status_code == 403
    await db_session.refresh(session); await db_session.refresh(hero)
    set_character_control(session, hero, user_id=guest.id)
    hero.equipment = {'gear': ['Fur'], 'gold': 37}
    await db_session.commit()
    assert (await client.post(url+'/spell', headers=headers, json=body)).status_code == 403
    rejected = await client.post(url+'/spell', headers=guest_headers, json=body)
    assert rejected.status_code == 400 and '材料' in rejected.text, rejected.text
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 3
    hero.equipment = {'gear': ['Fur', 'Glass Rod'], 'gold': 37}
    await db_session.commit()
    snapshot = (await client.get(url, headers=guest_headers)).json()['entities'][hero.id]
    assert snapshot['spell_material_status']['5e_2014:spell:lightning-bolt'] is None
    assert 'equipment' not in snapshot
    cast = await client.post(url+'/spell', headers=guest_headers, json=body)
    assert cast.status_code == 200, cast.text
    assert (await client.post(url+'/spell', headers=guest_headers, json=body)).json() == cast.json()
    assert (await client.post(url+'/spell', headers=headers, json=body)).status_code == 403
    await db_session.refresh(hero)
    assert hero.spell_slots['3rd'] == 2 and hero.equipment == {'gear': ['Fur', 'Glass Rod'], 'gold': 37}
