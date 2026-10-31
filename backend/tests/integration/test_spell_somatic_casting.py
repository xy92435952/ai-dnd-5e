from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_mage_armor import knight, fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, fixture):
    _, hero, _, _ = fixture
    url, body = await knight(db, fixture)
    hero.known_spells = hero.prepared_spells = ['魔法飞弹']
    hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    await db.commit()
    return url, {**body, 'spell_name': '魔法飞弹', 'target_id': 'target'}


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_full_hands_block_before_cost_then_war_caster_allows_cast(client, db_session, fighter_battle, route):
    _, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    if route == 'ready-action': body.update(action_type='spell', trigger='target_moves')
    before = deepcopy((hero.spell_slots, hero.equipment, hero.class_resources))
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 400 and '姿势' in result.text, result.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert (hero.spell_slots, hero.equipment, hero.class_resources) == before
    assert not combat.turn_states
    snapshot = await client.get(url, headers=headers)
    assert '空手' in snapshot.json()['entities'][hero.id]['spell_material_status']['5e_2014:spell:magic-missile']
    hero.feats = ['War Caster']
    await db_session.commit()
    body['request_id'] = str(uuid4())
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if route == 'spell-roll':
        body = {'pending_spell_id': result.json()['pending_spell_id']}
        route = 'spell-confirm'
        result = await client.post(url+'/'+route, headers=headers, json=body)
        assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == before[0]['1st'] - 1
    assert (await client.post(url+'/'+route, headers=headers, json=body)).json() == result.json()


@pytest.mark.parametrize('changed', ['hands', 'verbal'])
async def test_unpaid_confirmation_revalidates_and_persists_no_cost_cancellation(client, db_session, fighter_battle, changed):
    _, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    hero.equipment = {}
    await db_session.commit()
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    if changed == 'hands':
        hero.equipment = {'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}
    else: hero.conditions = ['gagged']
    await db_session.commit()
    command = {'pending_spell_id': proposal.json()['pending_spell_id']}
    cancelled = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert cancelled.status_code == 200 and cancelled.json()['cancelled'], cancelled.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3
    assert not combat.turn_states[hero.id]['action_used']
    assert not combat.turn_states[hero.id].get('pending_spell')
    hero.equipment, hero.conditions = {}, []
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == cancelled.json()


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_gagged_cast_is_blocked_even_with_war_caster(client, db_session, fighter_battle, route):
    _, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    hero.conditions, hero.feats = ['gagged'], ['War Caster']
    await db_session.commit()
    if route == 'ready-action': body.update(action_type='spell', trigger='target_moves')
    result = await client.post(url+'/'+route, headers=headers, json=body)
    assert result.status_code == 400 and '言语' in result.text, result.text
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3 and not combat.turn_states


@pytest.mark.parametrize('enemy', [False, True])
@pytest.mark.parametrize('war_caster', [False, True])
async def test_ai_uses_the_same_hands_without_spending_an_invalid_spell(client, db_session,
        fighter_battle, monkeypatch, enemy, war_caster):
    from unittest.mock import AsyncMock, Mock
    from api.combat import ai_turn_spell
    session, hero, combat, headers = fighter_battle
    url, _ = await setup(db_session, fighter_battle)
    if enemy:
        from tests.integration.test_stoneskin_encounter_clock import enemy_cast_setup
        endpoint, request = await enemy_cast_setup(db_session, fighter_battle, monkeypatch)
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(known_spells=['魔法飞弹'], prepared_spells=['魔法飞弹'], spell_slots={'1st': 3},
            equipment=deepcopy(hero.equipment), feats=['War Caster'] if war_caster else [])
        session.game_state = {**session.game_state, 'enemies': enemies}
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
            'spell_level': 1, 'target_id': hero.id, '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    else:
        from tests.integration.test_ai_control_handoff_budget import setup as ai_setup, control
        _, base, decision = await ai_setup(client, db_session, fighter_battle, monkeypatch)
        hero.feats = ['War Caster'] if war_caster else []
        decision.return_value = {'action_type': 'spell', 'action_name': '魔法飞弹',
            'spell_level': 1, 'target_id': 'target', '_planned': True}
        await db_session.commit()
        await control(client, fighter_battle, 'ai')
        endpoint, request = url+'/ai-turn', {'expected_turn_token': base['expected_turn_token']}
    await db_session.commit()
    counterspell = Mock(wraps=ai_turn_spell.build_counterspell_prompt)
    monkeypatch.setattr(ai_turn_spell, 'build_counterspell_prompt', counterspell)
    result = await client.post(endpoint, headers=headers, json=request)
    assert result.status_code == 200, result.text
    await db_session.refresh(session); await db_session.refresh(hero)
    slots = session.game_state['enemies'][0]['spell_slots'] if enemy else hero.spell_slots
    assert slots['1st'] == 3 - int(war_caster)
    if enemy and not war_caster: counterspell.assert_not_called()


async def test_paid_ready_release_preserves_cast_despite_new_full_hands_and_gag(client, db_session,
        fighter_battle, combat_turn_intent):
    from services.character_control_service import set_character_control
    from tests.integration.test_stoneskin import friend
    from tests.ready_trigger_helpers import post_with_ready_release
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    hero.equipment = {}
    ally = await friend(db_session, fighter_battle)
    set_character_control(session, ally, user_id=hero.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': ally.id, 'name': ally.name, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 4, 'y': 6}}
    await db_session.commit()
    declared = await client.post(url+'/ready-action', headers=headers, json={**body,
        'action_type': 'spell', 'trigger': 'target_moves', 'target_id': ally.id})
    assert declared.status_code == 200, declared.text
    await db_session.refresh(hero)
    hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}
    hero.conditions = [*hero.conditions, 'gagged']
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    moved = await post_with_ready_release(client, url, '/move', headers=headers,
        json={'entity_id': ally.id, 'to_x': 5, 'to_y': 6, **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await db_session.refresh(hero); await db_session.refresh(ally)
    assert hero.spell_slots['1st'] == 2 and ally.hp_current < 50


@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancellation_commit_fault_recovers_original_result(client, db_session, fighter_battle,
        monkeypatch, after_commit):
    from api.combat import spell_rolls
    _, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    hero.equipment = {}
    await db_session.commit()
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    hero.conditions = ['gagged']
    await db_session.commit()
    command = {'pending_spell_id': proposed.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('somatic cancellation commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(spell_rolls, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='somatic cancellation'):
            await client.post(url+'/spell-confirm', headers=headers, json=command)
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3
    assert bool(combat.turn_states[hero.id].get('pending_spell')) is not after_commit
    result = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == result.json()


async def test_pending_somatic_cancel_follows_current_multiplayer_controller(client, db_session, fighter_battle):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle)
    hero.equipment = {}
    guest = User(username='somatic-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, role='host', character_id=hero.id),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    set_character_control(session, hero, user_id=hero.user_id)
    await db_session.commit()
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    command = {'pending_spell_id': proposed.json()['pending_spell_id']}
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    denied = await client.post(url+'/spell-confirm', headers=guest_headers, json=command)
    assert denied.status_code == 403, denied.text
    await db_session.refresh(session); await db_session.refresh(hero)
    hero.conditions = ['gagged']
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).status_code == 403
    result = await client.post(url+'/spell-confirm', headers=guest_headers, json=command)
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    assert (await client.post(url+'/spell-confirm', headers=guest_headers, json=command)).json() == result.json()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).status_code == 403
    await db_session.refresh(hero); await db_session.refresh(combat)
    assert hero.spell_slots['1st'] == 3 and not combat.turn_states[hero.id]['action_used']
