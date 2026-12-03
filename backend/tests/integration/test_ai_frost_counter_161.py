"""Native Frost -> paid Absorb -> original caster Counterspell, plus Shield order."""
from copy import deepcopy

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from services.ray_of_frost_service import sources
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice as defense_choice  # noqa: F401
from tests.integration.test_ai_spell_hit_shield import ai_shield_battle  # noqa: F401
from tests.integration.test_ai_spell_defense_counterspell import ai_defense_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.fixture
async def frost_counter_battle(db_session, ai_defense_battle):
    session, combat, headers, ward, decision, peer = ai_defense_battle
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 3, '3rd': 2}
    # A real initial Counterspell choice is explicitly declined below. No spell
    # is learned or prepared between the original cast and its defensive child.
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(cantrips=['霜能射线'], known_spells=['霜能射线', 'Counterspell'],
        prepared_spells=['Counterspell'])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    decision.return_value.update(action_name='霜能射线', spell_level=0)
    await db_session.commit()
    return session, combat, headers, ward, decision, peer


def record_rng(monkeypatch, combat_server_dice, *, d20=10):
    from services import dnd_dice
    combat_server_dice(d20=[d20], damage=[3, 4])
    original = dnd_dice.random.randint
    calls = []

    def recorded(low, high):
        value = original(low, high)
        calls.append((low, high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', recorded)
    return calls


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


def private_snapshot(session, combat, ward, peer):
    return deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, ward.hp_current, ward.spell_slots, ward.class_resources,
        peer.spell_slots))


@pytest.mark.parametrize('reply', ['decline', 'counterspell'])
async def test_ai_frost_paid_absorb_counter_uses_original_hit_damage_and_receipts(
        client, db_session, frost_counter_battle, combat_server_dice, monkeypatch, reply):
    session, combat, headers, ward, decision, peer = frost_counter_battle
    calls = record_rng(monkeypatch, combat_server_dice)
    url = f'/game/combat/{session.id}'
    ai_request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    initial = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert initial.status_code == 200 and initial.json()['pending_counterspell'], initial.text
    assert calls == []
    initial_prompt = await prompt(client, session, peer, headers)
    original_counter = choice(peer, combat, initial_prompt, 'decline')
    first = await react(client, session, headers, original_counter)
    assert first.get('pending_defense'), first
    assert calls == [(1, 20, 10), (1, 8, 3), (1, 8, 4)]
    public = (await client.get(url, headers=headers)).json()
    damage_prompt = public['turn_states'][ward.id]['pending_attack_reaction']
    assert damage_prompt['resolution_stage'] == 'before_damage'
    assert any(option['type'] == 'absorb_elements' and option['spell_slot_level'] == 3
        for option in damage_prompt['options'])
    await refresh(db_session, session, combat, ward, peer)
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 3, '3rd': 2}
    assert combat.current_turn_index == 0 and not sources(ward)
    original_parent = deepcopy(get_turn_state(combat, 'target')['ai_spell_continuation'])
    original_hit = deepcopy(original_parent['hit_resolution']['attack_roll'])
    assert original_hit['d20'] == 10 and original_hit['hit']
    absorb = {**defense_choice(ward, combat, damage_prompt, 'absorb_elements'), 'spell_slot_level': 3}
    waiting = await react(client, session, headers, absorb)
    assert waiting.get('pending_counterspell'), waiting
    await refresh(db_session, session, combat, ward, peer)
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 3, '3rd': 1}
    assert 'absorb_elements' not in ward.class_resources and not sources(ward)
    assert get_turn_state(combat, ward.id)['reaction_used']
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2, '2nd': 2, '3rd': 1}
    assert combat.current_turn_index == 0 and decision.await_count == 1
    nested_prompt = await prompt(client, session, peer, headers)
    pending_ids = {initial_prompt['pending_reaction_id'], damage_prompt['pending_reaction_id'],
        nested_prompt['pending_reaction_id']}
    assert len(pending_ids) == 3
    assert nested_prompt['caster_id'] == 'target'
    assert calls == [(1, 20, 10), (1, 8, 3), (1, 8, 4)]
    for request in (original_counter, absorb):
        assert (await react(client, session, headers, request)).get('pending_counterspell')
    repeat_ai = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert repeat_ai.status_code == 200 and repeat_ai.json().get('pending_counterspell'), repeat_ai.text
    answer = choice(peer, combat, nested_prompt, reply,
        **({'spell_slot_level': 3} if reply == 'counterspell' else {}))
    done = await react(client, session, headers, answer)
    expected = 7 if reply == 'decline' else 3
    assert done['damage'] == expected and not done.get('pending_counterspell')
    assert not done.get('pending_defense') and not done.get('pending_save')
    assert done['reaction_effect']['counterspelled'] == (reply == 'decline')
    await refresh(db_session, session, combat, ward, peer)
    assert ward.hp_current == 100 - expected
    assert ward.spell_slots == {'1st': 3, '3rd': 1}
    assert peer.spell_slots == {'3rd': int(reply == 'decline'), '4th': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2, '2nd': 2, '3rd': 1}
    assert ('absorb_elements' in ward.class_resources) == (reply == 'counterspell')
    assert len(sources(ward)) == 1 and sources(ward)[0]['caster_id'] == 'target'
    assert get_turn_state(combat, ward.id)['movement_max'] == 4
    assert combat.current_turn_index == 1 and decision.await_count == 1
    assert not get_turn_state(combat, 'target').get('ai_spell_continuation')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    before = private_snapshot(session, combat, ward, peer)
    for request in (original_counter, absorb, answer):
        replay = await react(client, session, headers, request)
        assert replay['damage'] == expected and not replay.get('pending_save')
    replay_ai = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert replay_ai.status_code == 200 and replay_ai.json()['damage'] == expected, replay_ai.text
    public_response = await client.get(url, headers=headers)
    assert public_response.status_code == 200
    for private_key in ('ai_spell_continuation', 'pending_defense_cast', 'ray_of_frost_damage_snapshot',
                        'condition_sources', 'ray_frost_clock'):
        assert private_key not in public_response.text and private_key not in str(done)
    await refresh(db_session, session, combat, ward, peer)
    assert private_snapshot(session, combat, ward, peer) == before
    assert calls == [(1, 20, 10), (1, 8, 3), (1, 8, 4)] and decision.await_count == 1


@pytest.mark.parametrize('mode', ['shield', 'miss'])
async def test_ai_frost_prehit_shield_or_miss_never_rolls_damage_or_slows(
        client, db_session, frost_counter_battle, combat_server_dice, monkeypatch, mode):
    session, combat, headers, ward, decision, peer = frost_counter_battle
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    peer.known_spells = peer.prepared_spells = []
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['霜能射线'], 'prepared_spells': []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    d20 = 10 if mode == 'shield' else 1
    calls = record_rng(monkeypatch, combat_server_dice, d20=d20)
    url = f'/game/combat/{session.id}'
    ai_request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    response = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    assert response.status_code == 200, response.text
    result = response.json()
    answer = None
    if mode == 'shield':
        assert result.get('pending_defense') and not result.get('pending_counterspell')
        public = (await client.get(url, headers=headers)).json()
        prehit = public['turn_states'][ward.id]['pending_attack_reaction']
        assert prehit['resolution_stage'] == 'before_hit_confirmation'
        assert {option['type'] for option in prehit['options']} == {'shield'}
        await refresh(db_session, ward, combat)
        assert ward.hp_current == 100 and not sources(ward)
        assert calls == [(1, 20, d20)]
        answer = {**defense_choice(ward, combat, prehit), 'spell_slot_level': 1}
        result = await react(client, session, headers, answer)
        assert result['reaction_effect']['hit_blocked']
    assert result['damage'] == 0 and not result.get('pending_defense')
    assert not result.get('pending_save') and not result.get('pending_counterspell')
    await refresh(db_session, session, combat, ward, peer)
    assert ward.hp_current == 100 and not sources(ward)
    assert ward.spell_slots == {'1st': 2 if mode == 'shield' else 3, '3rd': 2}
    assert 'absorb_elements' not in ward.class_resources
    assert not get_turn_state(combat, ward.id).get('pending_attack_reaction')
    assert combat.current_turn_index == 1 and decision.await_count == 1
    assert calls == [(1, 20, d20)]
    before = private_snapshot(session, combat, ward, peer)
    if answer:
        assert (await react(client, session, headers, answer))['damage'] == 0
    replay = await client.post(url + '/ai-turn', headers=headers, json=ai_request)
    if mode == 'miss':
        # No reaction/counter parent was created; the old completed AI token is
        # rejected rather than inventing a root receipt for this legacy branch.
        assert replay.status_code == 409, replay.text
    else:
        assert replay.status_code == 200 and replay.json()['damage'] == 0, replay.text
    await refresh(db_session, session, combat, ward, peer)
    assert private_snapshot(session, combat, ward, peer) == before
    assert calls == [(1, 20, d20)] and decision.await_count == 1
