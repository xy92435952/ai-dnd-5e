"""Value-aware cost transactions under the existing internal Stoneskin gate."""
import asyncio
from copy import deepcopy
from uuid import uuid4
import pytest
from tests.integration.test_stoneskin import (
    fighter_battle, internal_stoneskin, prepare, friend, consent_to,  # noqa: F401
)
from services.spell_priced_material_service import descriptor
from services.spell_material_provider_service import quantity

pytestmark = pytest.mark.integration


async def setup(db, fixture):
    url, body = await prepare(db, fixture)
    hero = fixture[1]
    hero.equipment = {'gear': [{'name': '鉴定后的钻石粉', 'material_kind': 'diamond_dust',
        'material_value_cp': 7500, 'quantity': 3, 'note': 'authored treasure'}], 'gold': 321}
    await db.commit()
    return url, body


def value(hero):
    return sum(descriptor(item)[1] * quantity(item) for item in hero.equipment['gear']
               if descriptor(item)[0] == 'diamond_dust')


@pytest.mark.parametrize('two_stage', [False, True])
async def test_exact_value_consumption_concurrent_confirmation_and_replay(client, db_session,
        fighter_battle, internal_stoneskin, two_stage):
    _, hero, _, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    endpoint = '/spell'
    if two_stage:
        proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposed.status_code == 200, proposed.text
        body = {'pending_spell_id': proposed.json()['pending_spell_id']}
        endpoint = '/spell-confirm'
        await db_session.refresh(hero)
        assert value(hero) == 22500
    responses = await asyncio.gather(*(client.post(url+endpoint, headers=headers, json=body) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(hero)
    assert value(hero) == 12500 and hero.spell_slots['4th'] == 1
    assert hero.equipment['gold'] == 321 and hero.conditions.count('stoneskin') == 1
    gear = deepcopy(hero.equipment['gear'])
    assert (await client.post(url+endpoint, headers=headers, json=body)).json() == responses[0].json()
    await db_session.refresh(hero)
    assert hero.equipment['gear'] == gear


@pytest.mark.parametrize('after_commit', [False, True])
async def test_value_plan_commit_fault_is_atomic_and_recoverable(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, after_commit):
    import api.combat.spell_rolls as endpoint
    _, hero, _, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    answer = {'pending_spell_id': proposed.json()['pending_spell_id']}
    original = endpoint.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('priced material commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='priced material commit fault'):
            await client.post(url+'/spell-confirm', headers=headers, json=answer)
    await db_session.refresh(hero)
    assert value(hero) == (12500 if after_commit else 22500)
    result = await client.post(url+'/spell-confirm', headers=headers, json=answer)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert value(hero) == 12500 and hero.spell_slots['4th'] == 1
    assert (await client.post(url+'/spell-confirm', headers=headers, json=answer)).json() == result.json()


async def test_changed_value_cancels_unpaid_confirmation_without_consuming(client, db_session,
        fighter_battle, internal_stoneskin):
    _, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    hero.equipment = {'gear': [{'name': 'Diamond Dust', 'material_value_cp': 9999}], 'gold': 321}
    await db_session.commit()
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    cancelled = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert cancelled.status_code == 200 and cancelled.json()['cancelled'], cancelled.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert value(hero) == 9999 and hero.spell_slots['4th'] == 2
    assert not combat.turn_states[hero.id].get('pending_spell') and not combat.turn_states[hero.id]['action_used']
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == cancelled.json()


@pytest.mark.parametrize('legacy_receipt', [False, True])
async def test_paid_ready_releases_without_rechecking_or_recharging_remaining_value(client, db_session,
        fighter_battle, internal_stoneskin, combat_turn_intent, legacy_receipt):
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    ally = await friend(db_session, fighter_battle)
    set_character_control(session, ally, user_id=hero.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    await consent_to(client, fighter_battle, ally)
    body.update(action_type='spell', trigger='target_moves', target_id=ally.id)
    declared = await client.post(url+'/ready-action', headers=headers, json=body)
    assert declared.status_code == 200, declared.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert value(hero) == 12500 and hero.spell_slots['4th'] == 1
    receipt = combat.turn_states[hero.id]['ready_action']['material_cost']
    assert receipt['version'] == 2 and sum(x['value_cp'] for x in receipt['items']) == 10000
    if legacy_receipt:
        states = deepcopy(combat.turn_states)
        saved = states[hero.id]['ready_action']['material_cost']
        saved.pop('items'); saved['version'] = 1
        combat.turn_states = states
    hero.equipment = {'gear': [], 'gold': 321}
    await db_session.commit()
    assert (await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))).status_code == 200
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': ally.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await db_session.refresh(hero); await db_session.refresh(ally)
    assert 'stoneskin' in ally.conditions and hero.spell_slots['4th'] == 1
    assert hero.equipment == {'gear': [], 'gold': 321}
    assert (await client.post(url+'/ready-action', headers=headers, json=body)).status_code == 200


@pytest.mark.parametrize('enough', [False, True])
async def test_ai_party_cast_uses_intrinsic_material_value(client, db_session, fighter_battle,
        internal_stoneskin, monkeypatch, enough):
    from tests.integration.test_ai_control_handoff_budget import setup as ai_setup, control
    _, hero, _, headers = fighter_battle
    url, _ = await setup(db_session, fighter_battle)
    _, body, decision = await ai_setup(client, db_session, fighter_battle, monkeypatch)
    decision.return_value = {'action_type': 'spell', 'action_name': '石皮', 'spell_level': 4,
        'target_id': hero.id, '_planned': True}
    if not enough:
        hero.equipment = {'gear': [{'name': 'Diamond Dust', 'material_value_cp': 9999}], 'gold': 321}
        await db_session.commit()
    await control(client, fighter_battle, 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': body['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert value(hero) == (12500 if enough else 9999)
    assert hero.spell_slots['4th'] == (1 if enough else 2)


async def test_multiplayer_handoff_keeps_private_value_and_current_controller_receipts(client, db_session,
        fighter_battle, internal_stoneskin):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, _, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    guest = User(id=str(uuid4()), username='priced-guest', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, role='host', character_id=hero.id),
                       SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/spell', headers=headers, json=body)).status_code == 403
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'equipment' not in snapshot['entities'][hero.id]
    assert 'material_value_cp' not in str(snapshot)
    done = await client.post(url+'/spell', headers=guest_headers, json=body)
    assert done.status_code == 200, done.text
    assert (await client.post(url+'/spell', headers=guest_headers, json=body)).json() == done.json()
    assert (await client.post(url+'/spell', headers=headers, json=body)).status_code == 403
    await db_session.refresh(hero)
    assert value(hero) == 12500 and hero.spell_slots['4th'] == 1


async def test_sell_selected_valued_lot_through_real_character_command_and_replay(client, db_session,
        sample_character, sample_user, sample_session):
    from tests.integration.test_inventory_endpoints import _auth_headers
    hero = sample_character
    hero.session_id = sample_session.id
    sample_session.player_character_id = hero.id
    sample_session.combat_active = False
    hero.equipment = {'gold': 1, 'gear': ['Rope',
        {'name': 'Diamond Dust', 'material_kind': 'diamond_dust', 'material_value_cp': 7500, 'quantity': 3},
        {'name': 'Diamond Dust', 'material_kind': 'diamond_dust', 'material_value_cp': 5000}]}
    await db_session.commit()
    headers = await _auth_headers(client, sample_user)
    url = f'/characters/{hero.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    body = {**snapshot['command_context'], 'request_id': str(uuid4()),
        'item_name': 'Diamond Dust', 'item_category': 'gear', 'item_index': 1}
    result = await client.post(url+'/shop/sell', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['sell_price'] == 25, result.text
    assert (await client.post(url+'/shop/sell', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    assert value(hero) == 22500 and hero.equipment['gold'] == 26 and len(hero.equipment['gear']) == 2
