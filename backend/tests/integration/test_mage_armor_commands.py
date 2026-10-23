"""Preparation and dismissal share the authoritative character command ledger."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import get_effective_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.mage_armor_service import apply_mage_armor
from tests.integration.test_mage_armor import knight, fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(client, db, fixture, *, combat_active=False):
    session, hero, combat, headers = fixture
    await knight(db, fixture)
    if not combat_active:
        session.combat_active = False
        await db.delete(combat)
    await db.commit()
    url = f'/characters/{hero.id}/mage-armor'
    snapshot = await client.get(f'/characters/{hero.id}', headers=headers)
    context = snapshot.json()['command_context']
    body = {key: context.get(key) for key in ('combat_id', 'expected_turn_token', 'expected_session_revision')}
    return url, {**body, 'request_id': str(uuid4()), 'operation': 'cast', 'target_id': hero.id, 'spell_level': 1}


async def command(client, url, headers, **intent):
    context = (await client.get(url.removesuffix('/mage-armor'), headers=headers)).json()['command_context']
    body = {key: context.get(key) for key in ('combat_id', 'expected_turn_token', 'expected_session_revision')}
    body.update(intent, request_id=str(uuid4()))
    return await client.post(url, headers=headers, json=body)


@pytest.mark.parametrize('level', [1, 2])
async def test_exploration_cast_and_replay_keep_one_slot_one_clock_step(client, db_session, fighter_battle, level):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    hero.conditions, hero.condition_durations = ['blessed'], {'blessed': 8}
    body['spell_level'] = level
    await db_session.commit()
    first, again = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots == ({'1st': 2, '2nd': 2} if level == 1 else {'1st': 3, '2nd': 1})
    assert hero.condition_durations['mage_armor']['spell_level'] == level
    assert hero.condition_durations['blessed'] == 7
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4800
    clock = read_gameplay_state(session).world.clock
    assert clock.elapsed_minutes == 0 and clock.subminute_rounds == 1
    assert get_effective_derived(hero)['ac'] == 16
    assert first.json()['target_state']['condition_durations']['mage_armor']['effect_id'] == again.json()['target_state']['condition_durations']['mage_armor']['effect_id']


async def test_dismiss_after_unlearning_spends_action_not_slot_and_replays(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle, combat_active=True)
    apply_mage_armor(hero, hero.id)
    old_effect = hero.condition_durations['mage_armor']['effect_id']
    hero.known_spells, hero.prepared_spells = [], []
    await db_session.commit()
    options = await client.get(url, headers=headers)
    assert options.status_code == 200 and not options.json()['can_cast'], options.text
    assert options.json()['effects'][0]['effect_id'] == old_effect
    body.update(operation='dismiss', effect_id=old_effect)
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    replay = await client.post(url, headers=headers, json=body)
    assert replay.status_code == 200, replay.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert 'mage_armor' not in hero.conditions
    assert hero.spell_slots['1st'] == 3
    assert combat.turn_states[hero.id]['action_used']
    assert not combat.turn_states[hero.id].get('war_magic_ready')
    assert 'backstory' not in result.json()['target_state']


@pytest.mark.parametrize('invalid', ['unknown', 'armored', 'silenced', 'no_slot', 'dead', 'incapacitated', 'foreign'])
async def test_failed_exploration_cast_never_pays_or_advances_time(client, db_session, fighter_battle, invalid):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    if invalid == 'unknown':
        hero.known_spells = []
    elif invalid == 'armored':
        hero.equipment = {'armor': [{'name': 'Chain Mail', 'equipped': True}]}
    elif invalid == 'no_slot':
        hero.spell_slots = {'1st': 0}
    elif invalid == 'foreign':
        body['target_id'] = str(uuid4())
    else:
        hero.conditions = [invalid]
    await db_session.commit()
    before = deepcopy(hero.spell_slots)
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code in (400, 409), response.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots == before
    assert read_gameplay_state(session).world.clock.subminute_rounds == 0
    assert 'mage_armor' not in hero.conditions


async def test_cannot_cast_through_exploration_route_during_combat(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle, combat_active=True)
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 409, result.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3


@pytest.mark.parametrize('spent', [{'action_used': True}, {'attacks_made': 1}])
async def test_dismiss_requires_complete_main_action(client, db_session, fighter_battle, spent):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle, combat_active=True)
    apply_mage_armor(hero, hero.id)
    body.update(operation='dismiss', effect_id=hero.condition_durations['mage_armor']['effect_id'])
    combat.turn_states = {hero.id: spent}
    await db_session.commit()
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 400, result.text
    await db_session.refresh(hero)
    assert 'mage_armor' in hero.conditions
    options = (await client.get(url, headers=headers)).json()
    assert options['dismiss_reason']


async def test_old_dismiss_intent_cannot_remove_recast_effect(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    apply_mage_armor(hero, hero.id)
    old_id = hero.condition_durations['mage_armor']['effect_id']
    apply_mage_armor(hero, hero.id)
    new_id = hero.condition_durations['mage_armor']['effect_id']
    await db_session.commit()
    response = await command(client, url, headers, operation='dismiss', target_id=hero.id, effect_id=old_id)
    assert response.status_code == 409, response.text
    await db_session.refresh(hero)
    assert hero.condition_durations['mage_armor']['effect_id'] == new_id


async def test_legacy_effect_has_stable_dismissal_token(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    hero.conditions = ['mage_armor']
    hero.condition_durations = {'mage_armor': {'source_id': hero.id, 'duration_rounds': 4700}}
    await db_session.commit()
    options = (await client.get(url, headers=headers)).json()
    effect = options['effects'][0]
    response = await command(client, url, headers, operation='dismiss', target_id=hero.id, effect_id=effect['effect_id'])
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert 'mage_armor' not in hero.conditions


async def test_six_second_carry_runs_world_event_once_and_preserves_new_duration(client, db_session, fighter_battle):
    from schemas.gameplay import WorldEvent
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    state = read_gameplay_state(session)
    state.world.clock.subminute_rounds = 9
    state.world.events['bell'] = WorldEvent(id='bell', due_minute=1, description='钟响')
    write_gameplay_state(session, state)
    await db_session.commit()
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    state = read_gameplay_state(session)
    assert state.world.clock.elapsed_minutes == 1 and state.world.clock.subminute_rounds == 0
    assert state.world.events['bell'].fired
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4800


@pytest.mark.parametrize('after_commit', [False, True])
async def test_character_command_commit_fault_recovers_once(client, db_session, fighter_battle, monkeypatch, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    original = AsyncSession.commit
    async def fault(db):
        if after_commit:
            await original(db)
        raise RuntimeError('lost armor command result')
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    with pytest.raises(RuntimeError, match='lost armor command'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(AsyncSession, 'commit', original)
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == (2 if after_commit else 3)
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots['1st'] == 2
    assert read_gameplay_state(session).world.clock.subminute_rounds == 1


@pytest.mark.parametrize('prepared', [False, True])
async def test_wizard_needs_prepared_spell_not_just_spellbook(client, db_session, fighter_battle, prepared):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    hero.char_class, hero.subclass = 'Wizard', None
    hero.prepared_spells = ['Mage Armor'] if prepared else []
    await db_session.commit()
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == (200 if prepared else 400), response.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == (2 if prepared else 3)


async def test_magic_initiate_free_use_is_explicit_and_cannot_be_reused(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    hero.subclass = 'Champion'
    hero.known_spells, hero.prepared_spells, hero.spell_slots = [], [], {}
    hero.feats = [{'name': 'Magic Initiate', 'spell': 'Mage Armor'}]
    hero.class_resources = {'magic_initiate_spell_uses_remaining': 1}
    await db_session.commit()
    options = (await client.get(url, headers=headers)).json()
    assert options['resources'] == [{'level': 1, 'remaining': 1, 'label': '魔法学徒免费次数'}]
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    again = await command(client, url, headers, operation='cast', target_id=hero.id)
    assert again.status_code == 400, again.text
    await db_session.refresh(hero)
    assert hero.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert hero.spell_slots == {}


@pytest.mark.parametrize('where', ['elsewhere', 'other_plane'])
async def test_exploration_target_must_be_present_and_same_plane(client, db_session, fighter_battle, where):
    from models import Character
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    ally = Character(name='Remote companion', race='Human', char_class='Wizard', level=3,
        hp_current=20, user_id=hero.user_id, session_id=session.id, is_player=False, equipment={},
        derived=hero.derived, ability_scores=hero.ability_scores, conditions=[], condition_durations={},
        class_resources={'current_location_id': 'remote'} if where == 'elsewhere' else {'current_plane': 'ethereal'})
    db_session.add(ally)
    await db_session.flush()
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    await db_session.commit()
    body['target_id'] = ally.id
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 3
    options = (await client.get(url, headers=headers)).json()
    assert next(item for item in options['targets'] if item['id'] == ally.id)['reason']


async def test_multiplayer_recipient_cannot_dismiss_another_casters_spell(client, db_session, fighter_battle, sample_user):
    from models import User, Character, SessionMember
    from api.auth import create_token
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    guest = User(username='mage-armor-recipient', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    ally = Character(name='Guest', race='Human', char_class='Wizard', level=3, hp_current=20,
        session_id=session.id, user_id=guest.id, equipment={}, derived=hero.derived,
        ability_scores=hero.ability_scores, conditions=[], condition_durations={})
    db_session.add(ally)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    forbidden = await client.post(url, headers=guest_headers, json=body)
    assert forbidden.status_code == 403, forbidden.text
    body['target_id'] = ally.id
    cast = await client.post(url, headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    await db_session.refresh(ally)
    token = ally.condition_durations['mage_armor']['effect_id']
    guest_url = f'/characters/{ally.id}/mage-armor'
    assert (await client.get(guest_url, headers=guest_headers)).json()['effects'] == []
    wrong_owner = await command(client, guest_url, guest_headers, operation='dismiss', target_id=ally.id, effect_id=token)
    assert wrong_owner.status_code == 400, wrong_owner.text
    # Dismissing one's own spell has no touch/range restriction.
    ally.class_resources = {'current_location_id': 'far_away', 'current_plane': 'ethereal'}
    await db_session.commit()
    removed = await command(client, url, headers, operation='dismiss', target_id=ally.id, effect_id=token)
    assert removed.status_code == 200, removed.text
    await db_session.refresh(ally)
    assert 'mage_armor' not in ally.conditions


async def test_dismissal_can_use_main_action_then_action_surge_for_attack(client, db_session, fighter_battle):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle, combat_active=True)
    apply_mage_armor(hero, hero.id)
    token = hero.condition_durations['mage_armor']['effect_id']
    await db_session.commit()
    surge = await client.post(f'/game/combat/{session.id}/class-feature', headers=headers,
        json={'feature_name': 'action_surge', 'request_id': str(uuid4()), 'entity_id': hero.id,
              'combat_id': combat.id, 'expected_turn_token': body['expected_turn_token']})
    assert surge.status_code == 200, surge.text
    result = await command(client, url, headers, operation='dismiss', target_id=hero.id, effect_id=token)
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    assert not combat.turn_states[hero.id]['action_used']
    attack = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers,
        json={'request_id': str(uuid4()), 'entity_id': hero.id, 'combat_id': combat.id,
              'expected_turn_token': body['expected_turn_token'], 'target_id': 'target', 'action_type': 'melee'})
    assert attack.status_code == 200, attack.text


@pytest.mark.parametrize('blocker', ['stale_turn', 'other_turn', 'pending_spell'])
async def test_dismissal_obeys_battle_command_fences(client, db_session, fighter_battle, blocker):
    session, hero, combat, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle, combat_active=True)
    apply_mage_armor(hero, hero.id)
    body.update(operation='dismiss', effect_id=hero.condition_durations['mage_armor']['effect_id'])
    if blocker == 'stale_turn':
        body['expected_turn_token'] = '0:0:obsolete'
    elif blocker == 'other_turn':
        combat.current_turn_index = 1
    else:
        combat.turn_states = {hero.id: {'pending_spell': {'id': 'pending', 'spell_name': '火焰射线'}}}
    await db_session.commit()
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code in (400, 403, 409), response.text
    await db_session.refresh(hero)
    assert 'mage_armor' in hero.conditions
