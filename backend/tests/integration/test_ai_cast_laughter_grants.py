"""Native enemy turns pay an authored control spell once at declaration."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_turn_state_service import get_turn_state
from services.monster_spellcasting_service import SPENT_FIELD
from tests.integration.test_ai_ready_laughter_grants import (
    AT_WILL, GRANT, GRANT_ID, INNATE, LAUGHTER, assert_costs, grant_scene,
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
PRIVATE = (GRANT, GRANT_ID, SPENT_FIELD, 'npc_spell_grant_spent')


def pick_cast(monkeypatch, case, *, expected=True):
    observed = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：', 1)[1].split('\n', 1)[0]
        menu = json.loads(raw)
        observed.extend(menu)
        payment = AT_WILL if case == 'at_will' else INNATE
        candidates = [option for option in menu if option['action_type'] == 'spell'
            and option['action_name'] == LAUGHTER and option.get('payment') == payment]
        assert len(candidates) == int(expected), menu
        selected = candidates[0] if candidates else next(option for option in menu if option['action_type'] == 'dodge')
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id'], 'target_id': 'invented',
            'spell_level': 9, 'spell_save_dc': 99, '_monster_spell_grant_id': 'invented',
            '_monster_spell_grant': {'id': 'invented', 'waived_components': ['V', 'S', 'M']}}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **kwargs: model)
    return model, observed


async def cast_scene(client, db, observers, case):
    session, _, target, _, _ = observers
    combat, enemy_id = await grant_scene(client, db, observers, 'decline' if case in {'decline', 'target_left'} else case)
    if case != 'range':
        height = 31 if case == 'height' else 0
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 6, 'y': 5, 'z': height}}
    if case == 'wall':
        combat.grid_data = {'8_5': 'wall'}
    if case == 'invisible':
        target.conditions = ['poisoned', 'invisible']
    if case == 'charmer':
        enemy, = session.game_state['enemies']
        enemy = {**enemy, 'conditions': [*enemy['conditions'], 'charmed'],
            'condition_durations': {'charmed_source_id': target.id}}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    if case == 'immune':
        target.ability_scores = {**target.ability_scores, 'int': 4}
    if case in {'saved', 'default_dc'}:
        enemy, = session.game_state['enemies']
        grant, = enemy['spellcasting_grants']
        grant = dict(grant)
        if case == 'saved':
            grant['save_dc'] = 18
        else:
            grant.pop('save_dc')
        session.game_state = {**session.game_state, 'enemies': [{**enemy, 'spellcasting_grants': [grant]}]}
    await db.commit()
    return combat, enemy_id


@pytest.mark.parametrize('case', ['at_will', 'countered', 'decline', 'ordinary_also_available', 'immune', 'saved',
    'default_dc', 'target_left', 'lost_response', 'failed_commit'])
async def test_enemy_casts_granted_laughter_on_its_own_turn(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, _, target, host, owner = two_observers
    combat, enemy_id = await cast_scene(client, db_session, two_observers, case)
    model, options = pick_cast(monkeypatch, case)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[20 if case == 'saved' else 3])
    dice = dice_spy(monkeypatch)
    command = turn(combat)
    original_hp = target.hp_current

    if case in {'lost_response', 'failed_commit'}:
        commit = AsyncSession.commit

        async def interrupt(db):
            if case == 'lost_response':
                await commit(db)
            raise RuntimeError('grant cast interrupted')

        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', interrupt)
            with pytest.raises(RuntimeError, match='grant cast interrupted'):
                await post(client, session, host, 'ai-turn', command)
        await db_session.refresh(session)
        await db_session.refresh(combat)
        await db_session.refresh(target)
        published = case == 'lost_response'
        assert_costs(session, case, spent=published)
        assert combat.current_turn_index == int(published)
        assert ('incapacitated' in target.conditions) is published

    declared = await post(client, session, host, 'ai-turn', command)
    assert await post(client, session, host, 'ai-turn', command) == declared
    await post(client, session, owner, 'ai-turn', command, status=403)
    assert model.ainvoke.await_count == (2 if case == 'failed_commit' else 1)
    assert all(key not in json.dumps(options) for key in PRIVATE)
    assert all(key not in json.dumps(declared) for key in PRIVATE)
    assert declared['target_id'] == target.id
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert_costs(session, case)
    assert not get_turn_state(combat, enemy_id).get('ready_action')

    if case in {'countered', 'decline', 'target_left'}:
        assert declared['pending_counterspell'] and not declared.get('reaction_prompt')
        assert combat.current_turn_index == 0 and not dice.call_count
        pending = await prompt(client, session, target, owner)
        assert pending['spell_level'] == (1 if case == 'countered' else 3)
        answer = choice(target, combat, pending, 'counterspell' if case == 'countered' else 'decline')
        await post(client, session, host, 'reaction', answer, status=403)
        if case == 'target_left':
            await db_session.refresh(target)
            target.class_resources = {**target.class_resources, 'current_location_id': 'another-location'}
        if case == 'decline':
            enemy, = session.game_state['enemies']
            session.game_state = {**session.game_state, 'enemies': [{**enemy, 'spellcasting_grants': [],
                'derived': {**enemy['derived'], 'spell_save_dc': 5}}]}
        await db_session.commit()
        reply = await post(client, session, owner, 'reaction', answer)
        assert reply == await post(client, session, owner, 'reaction', answer)
        settled = await post(client, session, host, 'ai-turn', command)
        assert settled == await post(client, session, host, 'ai-turn', command)
        assert model.ainvoke.await_count == 1
    else:
        settled = declared
        assert not settled.get('pending_counterspell')

    for row in (session, combat, target):
        await db_session.refresh(row)
    assert all(key not in json.dumps(settled) for key in PRIVATE)
    assert_costs(session, case)
    assert combat.current_turn_index == 1 and get_turn_state(combat, enemy_id)['action_used']
    assert target.spell_slots == {'3rd': int(case != 'countered')} and target.hp_current == original_hp
    effective = case not in {'countered', 'target_left', 'immune', 'saved'}
    assert set(target.conditions) == ({'poisoned', 'incapacitated', 'prone'} if effective else {'poisoned'})
    assert bool(session.game_state['enemies'][0]['concentration']) == effective
    spell_result = settled['spell_result']
    assert spell_result['spell']['spell_level'] == (3 if case in {'decline', 'target_left'} else 1)
    if case in {'countered', 'target_left', 'immune'}:
        assert not spell_result.get('save_result') and not dice.call_count
    else:
        dc = {'saved': 18, 'default_dc': 17}.get(case, 21)
        assert spell_result['save_result']['dc'] == dc
        assert [call.args for call in dice.call_args_list] == ([(1, 20), (1, 20)] if case == 'failed_commit' else [(1, 20)])
        if effective:
            assert target.condition_durations['incapacitated']['save_dc'] == dc


@pytest.mark.parametrize('case', ['invalid_grant', 'invalid_rank', 'stale_aim', 'stale_charmer', 'range', 'height',
    'wall', 'invisible', 'charmer', 'exhausted', 'missing_material'])
async def test_enemy_control_grant_rejects_invalid_or_unpayable_cast(
        client, db_session, two_observers, monkeypatch, case):
    session, _, target, host, _ = two_observers
    scene_case = {'stale_aim': 'range', 'stale_charmer': 'charmer'}.get(case, case)
    combat, enemy_id = await cast_scene(client, db_session, two_observers, scene_case)
    if case in {'invalid_grant', 'invalid_rank', 'stale_aim', 'stale_charmer'}:
        # Simulate an expired internal plan. HTTP callers cannot submit these fields.
        decision = {'action_type': 'spell', 'action_name': LAUGHTER, 'target_id': target.id,
            'spell_level': 4 if case == 'invalid_rank' else 1, '_planned': True,
            '_monster_spell_grant_id': 'unavailable' if case == 'invalid_grant' else GRANT_ID}
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value=decision))
    else:
        pick_cast(monkeypatch, case, expected=False)
    dice = dice_spy(monkeypatch)
    response = await post(client, session, host, 'ai-turn', turn(combat))
    assert response.get('action') == 'dodge' and not response.get('spell_result')
    for row in (session, combat, target):
        await db_session.refresh(row)
    assert 'incapacitated' not in target.conditions and not dice.call_count
    assert not get_turn_state(combat, enemy_id).get('ai_spell_continuation')
    if case != 'exhausted':
        assert_costs(session, case, spent=False)
    else:
        assert not session.game_state['enemies'][0].get(SPENT_FIELD)


@pytest.mark.parametrize('counter', [False, True])
async def test_granted_enemy_cast_replays_original_save_when_defender_uses_indomitable(
        client, db_session, two_observers, combat_server_dice, monkeypatch, counter):
    session, host_character, target, host, owner = two_observers
    combat, enemy_id = await cast_scene(client, db_session, two_observers, 'decline' if counter else 'indomitable')
    if counter:
        host_character.char_class, host_character.level = 'Wizard', 5
        host_character.known_spells = host_character.prepared_spells = ['Counterspell']
        host_character.spell_slots = {'3rd': 1}
        target.known_spells = target.prepared_spells = []
        target.spell_slots = {}
        combat.entity_positions = {**combat.entity_positions, host_character.id: {'x': 2, 'y': 5}}
    target.char_class, target.level = 'Fighter', 9
    target.ability_scores = {**target.ability_scores, 'wis': 14}
    target.derived = {**target.derived, 'saving_throws': {'wis': 2}}
    target.class_resources = {**target.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    model, _ = pick_cast(monkeypatch, 'indomitable')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[3, 20])
    dice = dice_spy(monkeypatch)
    command = turn(combat)
    waiting = await post(client, session, host, 'ai-turn', command)
    if counter:
        assert waiting['pending_counterspell'] and not dice.call_count
        counter_prompt = await prompt(client, session, host_character, host)
        counter_answer = choice(host_character, combat, counter_prompt, 'decline')
        await post(client, session, host, 'reaction', counter_answer)
        waiting = await post(client, session, host, 'ai-turn', command)
    assert waiting['pending_save'] and not waiting.get('pending_counterspell') and waiting['reaction_prompt'] is None
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(target)
    assert_costs(session, 'indomitable')
    assert combat.current_turn_index == 0 and target.conditions == ['poisoned']
    assert [call.args for call in dice.call_args_list] == [(1, 20)]
    assert await post(client, session, host, 'ai-turn', command) == waiting
    view = await client.get(f'/game/combat/{session.id}', headers=owner)
    assert view.status_code == 200 and all(key not in view.text for key in PRIVATE)
    pending = view.json()['turn_states'][target.id]['pending_indomitable']
    assert pending['save_result']['dc'] == 21
    answer = {'character_id': target.id, 'combat_id': combat.id, 'target_id': target.id,
        'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'indomitable'}
    await post(client, session, host, 'reaction', answer, status=403)
    reply = await post(client, session, owner, 'reaction', answer)
    assert reply == await post(client, session, owner, 'reaction', answer)
    settled = await post(client, session, host, 'ai-turn', command)
    assert settled == await post(client, session, host, 'ai-turn', command)
    assert settled['spell_result']['save_result']['success']
    assert settled['spell_result']['save_result']['dc'] == 21 and model.ainvoke.await_count == 1
    if counter:
        original_reaction = await post(client, session, host, 'reaction', counter_answer)
        assert not original_reaction.get('pending_save')
        assert original_reaction['spell_result']['save_result'] == settled['spell_result']['save_result']
    assert [call.args for call in dice.call_args_list] == [(1, 20), (1, 20)]
    for row in (session, combat, target):
        await db_session.refresh(row)
    assert_costs(session, 'indomitable')
    assert target.conditions == ['poisoned'] and target.class_resources['indomitable_remaining'] == 0
    assert session.game_state['enemies'][0]['concentration'] is None and combat.current_turn_index == 1
    assert not get_turn_state(combat, target.id).get('reaction_used')
    assert not get_turn_state(combat, enemy_id).get('ai_spell_continuation')
