"""Real EK casting, resource payments and durable armor effects."""
import asyncio
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived, get_effective_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def knight(db, fixture):
    session, hero, combat, headers = fixture
    hero.level, hero.subclass = 7, 'Eldritch Knight'
    hero.ability_scores = {**hero.ability_scores, 'dex': 16}
    hero.equipment = {'armor': [{'name': 'Chain Mail', 'equipped': False}], 'gear': ['Component Pouch']}
    hero.derived = calc_derived('Fighter', 7, hero.ability_scores, hero.subclass, equipment=hero.equipment)
    hero.known_spells = ['魔法护甲']
    hero.prepared_spells = ['魔法护甲']
    hero.spell_slots = {'1st': 3, '2nd': 2}
    await db.commit()
    return f'/game/combat/{session.id}', {'combat_id': combat.id, 'entity_id': hero.id, 'caster_id': hero.id,
        'expected_turn_token': f'1:0:{hero.id}', 'spell_name': '魔法护甲', 'spell_level': 1,
        'target_id': hero.id, 'request_id': str(uuid4())}


@pytest.mark.parametrize('two_stage', [False, True])
async def test_cast_survives_reload_and_replay_once(client, db_session, fighter_battle, two_stage):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    if two_stage:
        proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        body = {'pending_spell_id': proposal.json()['pending_spell_id']}
        endpoint = '/spell-confirm'
    else:
        endpoint = '/spell'
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    again = await client.post(url+endpoint, headers=headers, json=body)
    assert again.status_code == 200, again.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == {'1st': 2, '2nd': 2}
    assert get_effective_derived(hero)['ac'] == 16
    assert hero.conditions.count('mage_armor') == 1
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4800
    assert combat.turn_states[hero.id]['action_used']
    assert not combat.turn_states[hero.id].get('war_magic_ready')  # 7th level: cantrips only.
    snap = await client.get(url, headers=headers)
    assert snap.status_code == 200, snap.text
    assert snap.json()['entities'][hero.id]['derived']['ac'] == 16


@pytest.mark.parametrize('invalid', ['armor', 'enemy', 'many', 'dead', 'silenced'])
async def test_invalid_cast_is_rejected_before_paying(client, db_session, fighter_battle, invalid):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    if invalid == 'armor':
        hero.equipment = {'armor': [{'name': 'Chain Mail', 'equipped': True}]}
    elif invalid == 'enemy':
        body['target_id'] = 'target'
    elif invalid == 'many':
        body.update(target_id=None, target_ids=[hero.id, 'target'])
    else:
        hero.conditions = [invalid]
    await db_session.commit()
    response = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3
    assert 'mage_armor' not in hero.conditions


async def test_parallel_retry_cannot_pay_or_apply_twice(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    responses = await asyncio.gather(*(client.post(url+'/spell', headers=headers, json=body) for _ in range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 2
    assert hero.conditions.count('mage_armor') == 1


@pytest.mark.parametrize('after_commit', [False, True])
async def test_confirmation_fault_and_original_retry_keep_one_payment(client, db_session,
        fighter_battle, monkeypatch, after_commit):
    from api.combat import spell_rolls
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    confirmation = {'pending_spell_id': proposed.json()['pending_spell_id']}
    original = spell_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('mage armor confirmation response lost')
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='mage armor confirmation'):
        await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    monkeypatch.setattr(spell_rolls, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == (2 if after_commit else 3)
    assert ('mage_armor' in hero.conditions) is after_commit
    retry = await client.post(url+'/spell-confirm', headers=headers, json=confirmation)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 2
    assert get_effective_derived(hero)['ac'] == 16


async def test_party_target_and_multiplayer_caster_permissions(client, db_session, fighter_battle, sample_user):
    from api.auth import create_token
    from models import Character, SessionMember, User
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    guest = User(username='mage-armor-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    ally = Character(name='Unarmored ally', user_id=guest.id, session_id=session.id, char_class='Wizard',
        level=3, race='Human', hp_current=20, equipment={}, ability_scores=hero.ability_scores,
        derived=calc_derived('Wizard', 3, hero.ability_scores, equipment={}), conditions=[], condition_durations={})
    db_session.add(ally)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    body['target_id'] = ally.id
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    forbidden = await client.post(url+'/spell-roll', headers=guest_headers, json=body)
    assert forbidden.status_code == 403, forbidden.text
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(ally)
    assert get_effective_derived(ally)['ac'] == 16
    assert ally.condition_durations['mage_armor']['source_id'] == hero.id
    snapshot = await client.get(url, headers=guest_headers)
    assert snapshot.json()['entities'][ally.id]['derived']['ac'] == 16


async def test_invalidated_proposal_cancels_without_payment(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    proposed = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposed.status_code == 200, proposed.text
    hero.equipment = {'armor': [{'name': 'Chain Mail', 'equipped': True}]}
    await db_session.commit()
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': proposed.json()['pending_spell_id']})
    assert result.status_code == 200 and result.json()['cancelled'], result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3 and 'mage_armor' not in hero.conditions


@pytest.mark.parametrize('level', [1, 2])
async def test_ai_cast_uses_same_effect_and_turn_budget(client, db_session, fighter_battle, monkeypatch, level):
    from tests.integration.test_ai_control_handoff_budget import setup, control
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    _, base, decisions = await setup(client, db_session, fighter_battle, monkeypatch)
    decisions.return_value = {'action_type': 'spell', 'action_name': '魔法护甲', 'spell_level': level,
        'target_id': hero.id, '_planned': True}
    await control(client, fighter_battle, 'ai')
    result = await client.post(url+'/ai-turn', headers=headers, json={'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.spell_slots == ({'1st': 2, '2nd': 2} if level == 1 else {'1st': 3, '2nd': 1})
    assert get_effective_derived(hero)['ac'] == 16
    assert hero.condition_durations['mage_armor']['spell_level'] == level
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4799
    assert combat.turn_states[hero.id]['action_used']


async def test_battle_cleanup_rest_and_inventory_do_not_resurrect_buff(client, db_session, fighter_battle):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.character_rest_service import advance_character_time
    from tests.integration.test_inventory_endpoints import _command_request
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    await check_and_cleanup_combat_outcome(db_session, session=session, session_id=session.id,
        enemies=[], check_combat_over=lambda *_: (True, 'victory'))
    advance_character_time(hero, 60)
    await db_session.commit()
    await db_session.refresh(hero)
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4200
    for equip in (True, False):
        result = await _command_request(client, 'patch', f'/characters/{hero.id}/equipment', headers=headers,
            json={'item_name': 'Chain Mail', 'item_category': 'armor', 'equip': equip})
        assert result.status_code == 200, result.text
        await db_session.refresh(hero)
        assert 'mage_armor' not in hero.conditions
    assert get_effective_derived(hero)['ac'] == 13


@pytest.mark.parametrize('invalid', ['range', 'wall', 'plane', 'foreign'])
async def test_touch_and_party_membership_are_authoritative(client, db_session, fighter_battle, invalid):
    from models import Character
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    ally = Character(name='Friend', race='Human', char_class='Wizard', level=3, hp_current=20,
        user_id=hero.user_id, session_id=None if invalid == 'foreign' else session.id,
        equipment={}, ability_scores=hero.ability_scores, derived=hero.derived,
        conditions=[], condition_durations={}, is_player=False)
    db_session.add(ally)
    await db_session.flush()
    if invalid != 'foreign':
        session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    if invalid == 'plane':
        ally.class_resources = {'current_plane': 'ethereal'}
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 8 if invalid == 'range' else 6}}
    if invalid == 'wall':
        combat.grid_data = {'5_6': 'wall'}
    await db_session.commit()
    body['target_id'] = ally.id
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 400, result.text
    await db_session.refresh(hero)
    await db_session.refresh(ally)
    assert hero.spell_slots['1st'] == 3 and 'mage_armor' not in ally.conditions


async def test_upcasting_does_not_raise_ac_or_duration_or_break_concentration(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await knight(db_session, fighter_battle)
    hero.concentration = 'Bless'
    hero.equipment = {**hero.equipment, 'shield': {'name': 'Shield', 'equipped': True}}
    hero.derived = calc_derived('Fighter', 7, hero.ability_scores, hero.subclass, equipment=hero.equipment)
    await db_session.commit()
    body['spell_level'] = 2
    result = await client.post(url+'/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 3, '2nd': 1}
    assert hero.condition_durations['mage_armor']['spell_level'] == 2
    assert hero.concentration == 'Bless'
    assert get_effective_derived(hero)['ac'] == 18
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4800
