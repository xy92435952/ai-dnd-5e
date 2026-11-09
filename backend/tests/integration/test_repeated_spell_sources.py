"""Two paid casts by one caster retain independent non-concentration effects."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_concentration_effect_service import _source_map
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['spell', 'spell-roll'])
@pytest.mark.parametrize('legacy_alias', [False, True])
async def test_same_caster_paid_blindness_recast_and_ai_save_preserve_old_instance(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, route, legacy_alias):
    from services import ai_combat_agent
    session, caster, combat, headers, original = spell_battle
    caster.level = 5
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['失明/耳聋']
    caster.spell_slots = {'2nd': 3}
    await db_session.commit()
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'isolated source regression'}))
    url = f'/game/combat/{session.id}'

    async def reload():
        for row in (session, caster, combat):
            await db_session.refresh(row)

    async def cast():
        await reload()
        combat_server_dice(d20=[1], damage=[1])
        body = {**original, 'spell_name': '失明/耳聋', 'spell_level': 2,
                'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
        first = await client.post(url+'/'+route, headers=headers, json=body)
        assert first.status_code == 200, first.text
        endpoint, request = route, body
        if route == 'spell-roll':
            endpoint, request = 'spell-confirm', {'pending_spell_id': first.json()['pending_spell_id']}
            first = await client.post(url+'/'+endpoint, headers=headers, json=request)
            assert first.status_code == 200, first.text
        await reload()
        saved = deepcopy((caster.spell_slots, session.game_state, combat.turn_states))
        replay = await client.post(url+'/'+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == first.json(), replay.text
        await reload()
        assert saved == (caster.spell_slots, session.game_state, combat.turn_states)
        return endpoint, request

    async def enemy_turn(d20):
        await reload()
        end = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
        assert end.status_code == 200, end.text
        await reload()
        combat_server_dice(d20=[d20], damage=[1])
        request = {'expected_turn_token': turn_token(combat)}
        done = await client.post(url+'/ai-turn', headers=headers, json=request)
        assert done.status_code == 200, done.text
        await reload()
        saved = deepcopy((caster.spell_slots, session.game_state, combat.turn_states))
        replay = await client.post(url+'/ai-turn', headers=headers, json=request)
        # A completed ordinary AI turn rejects its stale token without replaying
        # the action; the caster's paid spell has a separate durable receipt.
        assert replay.status_code == 409, replay.text
        await reload()
        assert saved == (caster.spell_slots, session.game_state, combat.turn_states)

    await cast()
    first_id = _source_map(session.game_state['enemies'][0])['blinded'][0]['condition_instance_id']
    await enemy_turn(1)
    if legacy_alias:
        # An old save used the Chinese condition label before another paid cast.
        state = deepcopy(session.game_state)
        state['enemies'][0]['conditions'] = ['目盲']
        session.game_state = state
        await db_session.commit()
    second_endpoint, second_request = await cast()
    enemy = session.game_state['enemies'][0]
    rows = _source_map(enemy)['blinded']
    assert len(rows) == 2 and rows[0]['condition_instance_id'] == first_id
    assert rows[1]['condition_instance_id'] != first_id
    assert [r['condition_clock']['duration']['duration_rounds'] for r in rows] == [9, 10]
    assert caster.spell_slots == {'2nd': 1} and not caster.concentration
    before_get = deepcopy((session.game_state, caster.class_resources, combat.turn_states))
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert 'condition_instance_id' not in public.text and 'condition_sources' not in public.text
    await reload()
    assert before_get == (session.game_state, caster.class_resources, combat.turn_states)
    from unittest.mock import Mock
    from services import combat_repeat_save_service
    roller = Mock(wraps=combat_repeat_save_service.roll_saving_throw)
    monkeypatch.setattr(combat_repeat_save_service, 'roll_saving_throw', roller)
    await enemy_turn(20)
    assert roller.call_count == 1
    enemy = session.game_state['enemies'][0]
    from services.dnd_character_rules import normalize_condition
    assert {normalize_condition(value) for value in enemy['conditions']} == {'blinded'}
    assert [r['condition_instance_id'] for r in _source_map(enemy)['blinded']] == [first_id]
    assert enemy['condition_durations']['blinded']['duration_rounds'] == 8
    # Replaying the paid second cast must not reintroduce its ended instance.
    before_replay = deepcopy((session.game_state, caster.spell_slots))
    replay = await client.post(url+'/'+second_endpoint, headers=headers, json=second_request)
    assert replay.status_code == 200, replay.text
    await reload()
    assert before_replay == (session.game_state, caster.spell_slots)


@pytest.mark.parametrize('two_stage', [False, True])
async def test_dispel_command_keeps_failed_same_caster_instance_and_replays_once(
        client, db_session, fighter_battle, monkeypatch, two_stage):
    from services.combat_spell_effect_service import _apply_condition_to_enemy
    from tests.integration.test_dispel_magic import setup
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch, d20=1)
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    target.update(conditions=[], condition_durations={}, condition_sources={})
    # Saved outcomes of two non-concentration casts. The dispel itself is a
    # normal paid player command, with no registry or admission overrides.
    for level in (2, 5):
        _apply_condition_to_enemy(target, 'blinded', 10, caster_id='same-caster',
            spell_name='Blindness/Deafness', spell_level=level)
    surviving_id = _source_map(target)['blinded'][-1]['condition_instance_id']
    session.game_state = state
    await db_session.commit()
    endpoint = '/spell'
    if two_stage:
        proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        endpoint, body = '/spell-confirm', {'pending_spell_id': proposal.json()['pending_spell_id']}
    first = await client.post(url+endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert 'dispel_results' in first.text and 'unknown_level' not in first.text
    assert 'condition_instance_id' not in first.text and surviving_id not in first.text
    assert roller.call_count == 1  # low-level source ends automatically, high-level fails.
    await db_session.refresh(session)
    await db_session.refresh(hero)
    rows = _source_map(session.game_state['enemies'][0])['blinded']
    assert [r['condition_instance_id'] for r in rows] == [surviving_id]
    assert hero.spell_slots['3rd'] == 2
    saved = deepcopy((session.game_state, hero.spell_slots))
    replay = await client.post(url+endpoint, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert saved == (session.game_state, hero.spell_slots) and roller.call_count == 1
