"""Enemy AI can select a real paid Laughter Ready and release only its saved trigger."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_ready_spell_concentration_service import READY_CONTROL_CAST
from services.combat_turn_state_service import get_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from tests.integration.test_ai_illusions import enemy_turn
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
LAUGHTER = '塔莎狂笑术'


def select_ready(monkeypatch, *, expected=True, payment=None):
    seen = []

    async def reply(messages):
        raw = messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：', 1)[1].split('\n', 1)[0]
        choices = json.loads(raw)
        seen.extend(choices)
        options = [option for option in choices if option['action_type'] == 'ready_spell'
            and option['action_name'] == LAUGHTER and (payment is None or option.get('payment') == payment)]
        assert len(options) == int(expected), choices
        selected = options[0] if expected else next(option for option in choices if option['action_type'] == 'dodge')
        return SimpleNamespace(content=json.dumps({'option_id': selected['option_id'],
            'trigger_id': 'enters_square', 'trigger_square': {'x': 19, 'y': 0, 'z': 99}, 'spell_level': 9,
            'target_id': 'invented', 'spell_save_dc': 99, '_monster_spell_grant_id': 'invented'}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=reply))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **kwargs: model)
    return model, seen


async def scene(client, db, observers, case):
    session, host_character, target, host, owner = observers
    combat, enemy_id = await enemy_turn(client, db, observers, LAUGHTER, counter=case in {'counter', 'decline'},
        prepared_spells=[LAUGHTER], source_monster_id='laughter-ready-mage')
    host_character.known_spells = host_character.prepared_spells = []
    host_character.spell_slots = {}
    target.ability_scores = {**target.ability_scores, 'wis': 10, 'int': 4 if case == 'immune' else 10}
    target.proficient_saves = []
    target.conditions = ['poisoned']
    target.derived = {**target.derived, 'saving_throws': {'wis': 0}}
    combat.entity_positions = {enemy_id: {'x': 12, 'y': 5}, host_character.id: {'x': 1, 'y': 1},
        target.id: {'x': 3 if case == 'too_far' else 5, 'y': 5}}
    enemy, = session.game_state['enemies']
    if case == 'no_slots':
        enemy = {**enemy, 'spell_slots': {'2nd': 0}}
    if case == 'components':
        enemy = {**enemy, 'equipment': {}}
    if case == 'not_prepared':
        enemy = {**enemy, 'prepared_spells': ['Shield']}
    if case == 'blind':
        enemy = {**enemy, 'conditions': ['blinded']}
    combat.grid_data = {'8_5': 'wall'} if case == 'wall' else {}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db.commit()
    return combat, enemy_id


@pytest.mark.parametrize('case', ['release', 'saved', 'immune', 'counter', 'decline', 'expired', 'replaced',
    'no_sight_on_trigger', 'lost_declaration', 'lost_movement'])
async def test_enemy_ai_readies_laughter_through_declaration_and_movement(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, host_character, target, host, owner = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, case)
    model, options = select_ready(monkeypatch)
    combat_server_dice(d20=[20 if case == 'saved' else 3])
    dice = dice_spy(monkeypatch)
    command = turn(combat)
    await post(client, session, owner, 'ai-turn', command, status=403)

    async def with_lost_response(endpoint, headers, body):
        commit = AsyncSession.commit

        async def lose_response(db):
            await commit(db)
            raise RuntimeError('ready response lost')

        with monkeypatch.context() as fault:
            fault.setattr(AsyncSession, 'commit', lose_response)
            with pytest.raises(RuntimeError, match='ready response lost'):
                await post(client, session, headers, endpoint, body)
        return await post(client, session, headers, endpoint, body)

    if case == 'lost_declaration':
        declared = await with_lost_response('ai-turn', host, command)
    else:
        declared = await post(client, session, host, 'ai-turn', command)
    assert declared['action'] == 'ready_action' and not declared['concentration_started'], declared
    legal, = [option for option in options if option.get('action_type') == 'ready_spell'
        and option.get('action_name') == LAUGHTER]
    assert legal['target_id'] == target.id and legal['spell_level'] == 2
    assert all(key not in json.dumps(declared) for key in (READY_CONTROL_CAST, 'trigger_square', 'ready_declaration_origin'))
    assert await post(client, session, host, 'ai-turn', command) == declared
    assert not dice.call_count and model.ainvoke.await_count == 1
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 0}
    first_hold = session.game_state['enemies'][0]['class_resources'][INSTANCE_KEY]['id']
    if case in {'counter', 'decline'}:
        assert declared['pending_counterspell'] and combat.current_turn_index == 0
        assert not get_turn_state(combat, enemy_id).get('ready_action')
        pending = await prompt(client, session, target, owner)
        assert pending['spell_level'] == 2
        answer = choice(target, combat, pending, 'counterspell' if case == 'counter' else 'decline')
        await post(client, session, host, 'reaction', answer, status=403)
        done = await post(client, session, owner, 'reaction', answer)
        assert await post(client, session, owner, 'reaction', answer) == done
        settled = await post(client, session, host, 'ai-turn', command)
        assert not settled['pending_counterspell'] and model.ainvoke.await_count == 1
        for row in (combat, session, target):
            await db_session.refresh(row)
        assert target.spell_slots == {'3rd': int(case != 'counter')}
        assert combat.current_turn_index == 1 and not dice.call_count
        if case == 'counter':
            assert not get_turn_state(combat, enemy_id).get('ready_action')
            assert session.game_state['enemies'][0]['concentration'] is None
            assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 0}
            assert target.conditions == ['poisoned']
            return
    else:
        assert not declared['pending_counterspell'] and declared['ready_action']['redacted']

    assert combat.current_turn_index == 1
    assert get_turn_state(combat, enemy_id).get('action_used')
    hold = get_turn_state(combat, enemy_id)['ready_action']
    assert hold['target_id'] == target.id and hold['trigger_square'] == {'x': 6, 'y': 5, 'z': 0}
    assert hold[READY_CONTROL_CAST] == {'hold_id': first_hold, 'dc': 17}
    enemy, = session.game_state['enemies']
    enemy = {**enemy, 'derived': {**enemy['derived'], 'spell_save_dc': 25}}
    if case == 'replaced':
        replacement = {**enemy['class_resources'][INSTANCE_KEY], 'id': str(uuid4())}
        enemy = {**enemy, 'class_resources': {**enemy['class_resources'], INSTANCE_KEY: replacement}}
    if case == 'no_sight_on_trigger':
        target.conditions = ['poisoned', 'invisible']
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    if case in {'release', 'expired'}:
        bypass = await post(client, session, owner, 'move', {**turn(combat), 'request_id': str(uuid4()),
            'entity_id': target.id, 'to_x': 5, 'to_y': 4})
        assert not bypass.get('ready_action_results')
        await db_session.refresh(combat)
        assert get_turn_state(combat, enemy_id)['ready_action'][READY_CONTROL_CAST]['hold_id'] == first_hold
    if case == 'expired':
        await post(client, session, owner, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        assert combat.turn_order[combat.current_turn_index]['character_id'] == host_character.id
        await post(client, session, host, 'end-turn', {**turn(combat), 'request_id': str(uuid4())})
        await db_session.refresh(combat)
        await db_session.refresh(session)
        assert not get_turn_state(combat, enemy_id).get('ready_action')
        assert session.game_state['enemies'][0]['concentration'] is None
        assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 0} and not dice.call_count
        return

    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': target.id, 'to_x': 6, 'to_y': 5}
    if case == 'lost_movement':
        released = await with_lost_response('move', owner, move)
    else:
        released = await post(client, session, owner, 'move', move)
    assert await post(client, session, owner, 'move', move) == released
    assert not released.get('pending_counterspell') and not released.get('reaction_prompt')
    await db_session.refresh(target)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    state = get_turn_state(combat, enemy_id)
    enemy, = session.game_state['enemies']
    assert enemy['spell_slots'] == {'2nd': 0}
    if case == 'no_sight_on_trigger':
        assert not released.get('ready_action_results') and not dice.call_count
        assert state['ready_action'][READY_CONTROL_CAST]['hold_id'] == first_hold
        assert not state.get('reaction_used')
        return
    assert not state.get('ready_action')
    result, = released['ready_action_results']
    if case == 'replaced':
        assert not result['applied'] and result['reason'] == 'concentration_lost'
        assert not state.get('reaction_used') and not dice.call_count
        assert enemy['class_resources'][INSTANCE_KEY]['id'] == replacement['id']
    else:
        assert result['applied'] and state.get('reaction_used')
        affected = case not in {'saved', 'immune'}
        assert set(target.conditions) == ({'poisoned', 'prone', 'incapacitated'} if affected else {'poisoned'})
        assert bool(enemy['concentration']) == affected
        if affected:
            assert target.condition_durations['incapacitated']['save_dc'] == 17
        if case == 'immune':
            assert not result.get('save_result') and not dice.call_count
        else:
            assert result['save_result']['dc'] == 17 and dice.call_args_list[0].args == (1, 20)
            assert dice.call_count == 1
    assert model.ainvoke.await_count == 1


@pytest.mark.parametrize('case', ['no_slots', 'components', 'not_prepared', 'blind', 'wall', 'too_far'])
async def test_enemy_ai_has_no_ready_option_without_a_legal_declaration(
        client, db_session, two_observers, monkeypatch, case):
    session, _, _, host, _ = two_observers
    combat, enemy_id = await scene(client, db_session, two_observers, case)
    _, options = select_ready(monkeypatch, expected=False)
    result = await post(client, session, host, 'ai-turn', turn(combat))
    assert not result.get('ready_action')
    assert not any(option.get('action_type') == 'ready_spell' and option.get('action_name') == LAUGHTER
        for option in options)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not get_turn_state(combat, enemy_id).get('ready_action')
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': int(case != 'no_slots')}
