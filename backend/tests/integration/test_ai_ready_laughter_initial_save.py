"""A monster's released Laughter pauses the exact move for the defender's first save."""
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_ai_ready_laughter import scene, select_ready
from tests.integration.test_ai_ready_laughter_grants import AT_WILL, INNATE, assert_costs, grant_scene
from tests.integration.test_banishment_ready_release import assert_public
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_laughter_initial_bardic import KEY, private_choice
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('case', ['slot_bardic', 'at_will_decline', 'daily_bardic_then_indomitable',
    'daily_after_counter', 'immune', 'lost_response', 'rollback'])
async def test_enemy_ready_laughter_defender_saves_at_trigger_square(
        client, db_session, two_observers, combat_server_dice, monkeypatch, case):
    session, bard, target, host, owner = two_observers
    slot = case == 'slot_bardic'
    grant = 'at_will' if case == 'at_will_decline' else 'decline' if case == 'daily_after_counter' else 'daily'
    combat, enemy_id = await (scene(client, db_session, two_observers, 'release') if slot
        else grant_scene(client, db_session, two_observers, grant))
    target.char_class, target.level = 'Fighter', 9
    target.ability_scores = {**target.ability_scores,
        'int': 4 if case == 'immune' else 10, 'wis': 14}
    target.derived = {**target.derived, 'saving_throws': {'wis': 2}}
    target.class_resources = {**target.class_resources, 'indomitable_remaining': int(case == 'daily_bardic_then_indomitable'),
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1, 'source_character_id': bard.id}}
    await db_session.commit()
    model, _ = select_ready(monkeypatch, payment=None if slot else AT_WILL if grant == 'at_will' else INNATE)

    d20 = 11 if slot else 3 if case in {'at_will_decline', 'daily_bardic_then_indomitable'} else 15
    combat_server_dice(d20=[d20, 20], damage=[4])
    dice = dice_spy(monkeypatch)
    declaration = turn(combat)
    declared = await post(client, session, host, 'ai-turn', declaration)
    assert declared['action'] == 'ready_action' and not dice.call_count
    if case == 'daily_after_counter':
        assert declared['pending_counterspell']
        cast_prompt = await prompt(client, session, target, owner)
        counter = choice(target, combat, cast_prompt, 'decline')
        await post(client, session, owner, 'reaction', counter)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and not dice.call_count
    move = {**turn(combat), 'request_id': str(uuid4()), 'entity_id': target.id, 'to_x': 7, 'to_y': 5}
    waiting = await post(client, session, owner, 'move', move)
    assert_public(waiting)
    if case == 'immune':
        assert not waiting.get('pending_movement') and not dice.call_count
        assert not waiting['ready_action_results'][0].get('save_result')
    else:
        assert waiting['pending_movement'] and waiting['reaction_prompt']['trigger'] == 'spell_save'
        assert not waiting['ready_action_results'][0].get('save_result')
        await db_session.refresh(target)
        await db_session.refresh(combat)
        assert combat.entity_positions[target.id] == {'x': 6, 'y': 5}
        assert target.conditions == ['poisoned']
        assert get_turn_state(combat, enemy_id)['reaction_used']
        assert await post(client, session, owner, 'move', move) == waiting
        answer = await private_choice(client, session, combat, target, host, owner, d20)
        await post(client, session, host, 'reaction', answer, status=403)
        assert [call.args for call in dice.call_args_list] == [(1, 20)]
        if case == 'at_will_decline':
            answer['reaction_type'] = 'decline'
        if case in {'lost_response', 'rollback'}:
            original_commit = AsyncSession.commit

            async def interrupt(db):
                if case == 'lost_response':
                    await original_commit(db)
                raise RuntimeError('Ready save response interrupted')

            with monkeypatch.context() as fault:
                fault.setattr(AsyncSession, 'commit', interrupt)
                with pytest.raises(RuntimeError, match='Ready save response interrupted'):
                    await post(client, session, owner, 'reaction', answer)
            await db_session.refresh(target)
            await db_session.refresh(combat)
            if case == 'rollback':
                assert target.class_resources['bardic_inspiration']['uses_remaining'] == 1
                assert combat.entity_positions[target.id] == {'x': 6, 'y': 5}
                assert await post(client, session, owner, 'move', move) == waiting
            else:
                assert target.class_resources['bardic_inspiration']['uses_remaining'] == 0
                assert combat.entity_positions[target.id] == {'x': 7, 'y': 5}

        reply = await post(client, session, owner, 'reaction', answer)
        assert_public(reply)
        if answer['reaction_type'] == 'bardic_spell_save':
            assert reply['reaction_effect']['bardic_inspiration']['roll'] == 4
        assert await post(client, session, owner, 'reaction', answer) == reply
        if case == 'daily_bardic_then_indomitable':
            next_prompt = reply['reaction_prompt']
            assert next_prompt['save_result']['d20'] == 3 and next_prompt['save_result']['total'] == 9
            reroll = {**answer, 'pending_reaction_id': next_prompt['pending_reaction_id'], 'reaction_type': 'indomitable'}
            final = await post(client, session, owner, 'reaction', reroll)
            assert not final.get('pending_movement')
            assert final['reaction_effect']['save']['success']
            assert await post(client, session, owner, 'reaction', reroll) == final
            earlier = await post(client, session, owner, 'reaction', answer)
            assert not earlier.get('pending_movement') and earlier['reaction_effect']['bardic_inspiration']['roll'] == 4
        expected = [(1, 20)] + ([] if case == 'at_will_decline' else [(1, 6)])
        if case == 'daily_bardic_then_indomitable':
            expected.append((1, 20))
        if case == 'rollback':
            expected.append((1, 6))
        assert [call.args for call in dice.call_args_list] == expected

    settled = await post(client, session, owner, 'move', move)
    assert_public(settled)
    assert not settled.get('pending_movement') and await post(client, session, owner, 'move', move) == settled
    for row in (session, combat, target):
        await db_session.refresh(row)
    save = settled['ready_action_results'][0].get('save_result')
    if case != 'immune':
        assert save['success'] == (case != 'at_will_decline') and save['dc'] == (17 if slot else 21)
    if slot:
        assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 0}
    else:
        assert_costs(session, grant)
    assert model.ainvoke.await_count == 1 and combat.current_turn_index == 1
    assert get_turn_state(combat, enemy_id)['reaction_used']
    assert not any(row.get(FRAME) or row.get(PENDING_MOVE) or row.get(KEY) for row in combat.turn_states.values())
    assert not get_turn_state(combat, target.id).get('reaction_used')
    assert target.class_resources['bardic_inspiration']['uses_remaining'] == int(case in {'at_will_decline', 'immune'})
    if case == 'at_will_decline':
        assert combat.entity_positions[target.id] == {'x': 6, 'y': 5}
        assert set(target.conditions) == {'poisoned', 'prone', 'incapacitated'}
        assert session.game_state['enemies'][0]['concentration']
    else:
        assert combat.entity_positions[target.id] == {'x': 7, 'y': 5}
        assert target.conditions == ['poisoned']
        assert not session.game_state['enemies'][0]['concentration']
