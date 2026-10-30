"""Real unarmed strikes: defenses, persisted rolls, control and replay."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.dnd_rules import calc_derived
from services.character_control_service import set_character_control
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_active_typed_damage import prepare
from tests.integration.test_damage_origin_paths import stone
from tests.integration.test_ready_precision import setup_ready, declare, incoming_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_opportunity_precision import prepare as prepare_opportunity, shield_battle, spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


def make_monk(hero, level):
    hero.char_class, hero.subclass, hero.level = 'Monk', 'Way of the Open Hand', level
    hero.ability_scores = dict(str=14, dex=18, con=14, int=10, wis=14, cha=10)
    hero.derived = calc_derived('Monk', level, hero.ability_scores, hero.subclass)
    hero.equipment = {}
    hero.class_resources = {'ki_remaining': 0}
    hero.concentration = None


async def setup(db, fixture, hero, level, martial=False, kind='character'):
    session, combat, _, _, _ = fixture
    url, body, headers, target = await prepare(db, fixture, hero, kind, 'hunter')
    make_monk(hero, level)
    if target:
        target.conditions, target.class_resources = [], {}
        target.derived = {**target.derived, 'resistances': []}
        await stone(db, session, target)
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0].update(conditions=[], resistances=['nonmagical_bludgeoning'])
        session.game_state = {**session.game_state, 'enemies': enemies}
    if martial:
        combat.turn_states = {hero.id: {'action_used': True, 'attacks_made': 1}}
        body = {**body, 'action_type': 'martial_arts'}
    await db.commit()
    return url, body, headers, target


@pytest.mark.parametrize('level', [5, 6])
@pytest.mark.parametrize('martial', [False, True])
@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_saved_unarmed_origin_not_recomputed_after_reload(client, db_session, battle,
        sample_character, combat_server_dice, level, martial, kind):
    session, combat, _, _, _ = battle
    hero = sample_character
    url, body, headers, target = await setup(db_session, battle, hero, level, martial, kind)
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['hit'], first.text
    await db_session.refresh(combat)
    profile = combat.turn_states[hero.id]['pending_attack']['weapon_profile']
    assert profile['magical'] is (level >= 6)
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][hero.id]['pending_attack']['pending_attack_id'] == first.json()['pending_attack_id']
    # A pending hit retains the original class feature, even if the actor changes.
    await db_session.refresh(hero)
    hero.level = 6 if level == 5 else 5
    await db_session.commit()
    command = {'pending_attack_id': first.json()['pending_attack_id']}
    replies = await asyncio.gather(*(client.post(url+'/damage-roll', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [r.text for r in replies]
    result = replies[0].json()
    assert result == replies[1].json()
    raw = 7 if martial else 3
    damage = raw if level >= 6 else raw // 2
    assert result['raw_damage'] == raw and result['total_damage'] == damage
    assert result['damage_components'][0]['magical'] is (level >= 6)
    assert (await client.post(url+'/damage-roll', headers=headers, json=command)).json() == result
    if target:
        await db_session.refresh(target)
        assert target.hp_current == 100-damage
    else:
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 100-damage
    await db_session.refresh(hero)
    assert hero.class_resources['ki_remaining'] == 0
    await db_session.refresh(combat)
    assert bool(combat.turn_states[hero.id]['bonus_action_used']) is martial
    await db_session.refresh(session)
    set_character_control(session, hero, user_id='different-controller')
    await db_session.commit()
    assert (await client.post(url+'/damage-roll', headers=headers, json=command)).status_code == 403


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_bonus_strike_failure_recovers_original_cost_and_damage(client, db_session, battle,
        sample_character, combat_server_dice, monkeypatch, stage):
    from api.combat import attack_rolls
    url, body, headers, target = await setup(db_session, battle, sample_character, 6, True)
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    command = {'pending_attack_id': first.json()['pending_attack_id']}
    commit = attack_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if stage == 'after_commit':
            await commit(db, session, **kwargs)
        raise RuntimeError('ki origin commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='ki origin commit fault'):
        await client.post(url+'/damage-roll', headers=headers, json=command)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    await db_session.refresh(target)
    assert target.hp_current == (100 if stage == 'before_commit' else 93)
    combat_server_dice(damage=[3])
    response = await client.post(url+'/damage-roll', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['total_damage'] == 7, response.text
    assert (await client.post(url+'/damage-roll', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(target)
    assert target.hp_current == 93


@pytest.mark.parametrize('level', [5, 6])
async def test_ai_companion_unarmed_uses_same_defense_rule(client, db_session, battle,
        sample_character, combat_server_dice, monkeypatch, level):
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    session, _, _, _, _ = battle
    url, body, headers, _ = await setup(db_session, battle, sample_character, level, kind='enemy')
    set_character_control(session, sample_character, user_id=None)
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'attack', 'target_id': body['target_id']}))
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15])
    response = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': body['expected_turn_token']})
    assert response.status_code == 200, response.text
    # Monk 5+ has two attacks; both use the same provenance rule.
    assert response.json()['damage'] == (6 if level == 6 else 2), response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if level == 6 else 98)


@pytest.mark.parametrize('level', [5, 6])
async def test_legacy_direct_unarmed_attack(client, db_session, battle, sample_character,
        combat_server_dice, level):
    session, _, _, _, _ = battle
    url, body, headers, _ = await setup(db_session, battle, sample_character, level, kind='enemy')
    combat_server_dice(d20=[15])
    command = {**body, 'action_text': 'attack'}
    response = await client.post(url+'/action', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert (await client.post(url+'/action', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (97 if level == 6 else 99)


@pytest.mark.parametrize('level', [5, 6])
async def test_readied_unarmed_strike_against_stoneskin(client, db_session, incoming_battle,
        combat_server_dice, level):
    session, target, combat, headers, _ = incoming_battle
    actor, declaration, move = await setup_ready(db_session, incoming_battle, level=level, human=True)
    make_monk(actor, level)
    target.derived = {**target.derived, 'ac': 10}
    target.known_spells, target.concentration = [], None
    declaration.pop('attack_maneuver')
    await stone(db_session, session, target)
    await declare(client, incoming_battle, declaration)
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/move', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    combat_server_dice(d20=[15])
    command = choice(actor, combat, first.json()['reaction_prompt'])
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(target)
    await db_session.refresh(combat)
    assert target.hp_current == (47 if level == 6 else 49)
    assert combat.turn_states[actor.id]['reaction_used']
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == response.json()
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('level', [5, 6])
async def test_opportunity_strike_uses_monk_origin_and_resumes_ai(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, level):
    session, actor, combat, headers, url, body, decision = await prepare_opportunity(client,
        db_session, shield_battle, combat_turn_intent, monkeypatch, level=level)
    make_monk(actor, level)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['ac'] = 10
    enemies[0]['resistances'] = ['nonmagical_bludgeoning']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    combat_server_dice(d20=[15])
    command = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    response = await client.post(url+'/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url+'/reaction', headers=headers, json=command)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == (97 if level == 6 else 99)
    assert combat.turn_states[actor.id]['reaction_used']
    assert decision.await_count == 1


async def test_old_martial_pending_without_profile_is_unknown(client, db_session, battle,
        sample_character, combat_server_dice):
    _, combat, _, _, _ = battle
    url, body, headers, target = await setup(db_session, battle, sample_character, 5, True)
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    states[sample_character.id]['pending_attack'].pop('weapon_profile')
    combat.turn_states = states
    await db_session.commit()
    response = await client.post(url+'/damage-roll', headers=headers,
        json={'pending_attack_id': first.json()['pending_attack_id']})
    assert response.status_code == 200 and response.json()['total_damage'] == 7, response.text
    assert response.json()['damage_components'][0].get('magical') is None
    await db_session.refresh(target)
    assert target.hp_current == 93


async def test_pending_bonus_strike_follows_new_controller(client, db_session, battle,
        sample_character, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    session, combat, _, _, _ = battle
    url, body, host, _ = await setup(db_session, battle, sample_character, 6, True, 'enemy')
    guest = User(id='ki-new-controller', username='ki_new_controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id,
        character_id=sample_character.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    other = {'Authorization': 'Bearer '+create_token(guest.id, guest.username)}
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url+'/attack-roll', headers=host, json=body)
    assert first.status_code == 200, first.text
    command = {'pending_attack_id': first.json()['pending_attack_id']}
    assert (await client.post(url+'/damage-roll', headers=other, json=command)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, sample_character, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/damage-roll', headers=host, json=command)).status_code == 403
    restored = await client.get(url, headers=other)
    assert restored.status_code == 200
    assert restored.json()['turn_states'][sample_character.id]['pending_attack']['pending_attack_id'] == command['pending_attack_id']
    result = await client.post(url+'/damage-roll', headers=other, json=command)
    assert result.status_code == 200 and result.json()['total_damage'] == 7, result.text
    assert (await client.post(url+'/damage-roll', headers=other, json=command)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 93
    assert combat.turn_states[sample_character.id]['bonus_action_used']
