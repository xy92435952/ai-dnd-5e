"""An initial Laughter save offers its player the rolled total before the outcome."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_turn_state_service import get_turn_state
from tests.integration.test_ai_cast_laughter_grants import assert_costs, cast_scene, pick_cast
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene  # noqa: F401
from tests.integration.test_hideous_laughter_414 import post
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_slow_ai_spell_delay import turn

pytestmark = pytest.mark.integration
KEY = 'pending_bardic_spell_save_reaction'
SPELL = "Tasha's Hideous Laughter"


async def private_choice(client, session, combat, target, host, owner, d20):
    path = f'/game/combat/{session.id}'
    host_view = await client.get(path, headers=host)
    owner_view = await client.get(path, headers=owner)
    assert host_view.status_code == owner_view.status_code == 200
    assert KEY not in host_view.json()['turn_states'].get(target.id, {})
    prompt = owner_view.json()['turn_states'][target.id][KEY]
    assert 'continuation' not in prompt and 'save_result' not in prompt and 'save_dc' not in prompt
    assert f'd20={d20}' in prompt['context']
    return {'combat_id': combat.id, 'character_id': target.id, 'target_id': target.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'bardic_spell_save'}


@pytest.mark.parametrize('case', ['use', 'both', 'decline', 'replaced', 'success', 'immune', 'counter'])
async def test_enemy_laughter_initial_bardic_choice(client, db_session, two_observers,
        combat_server_dice, monkeypatch, case):
    session, counterer, target, host, owner = two_observers
    scene = 'decline' if case == 'counter' else 'immune' if case == 'immune' else 'indomitable'
    combat, enemy_id = await cast_scene(client, db_session, two_observers, scene)
    target.char_class, target.level = 'Fighter', 9
    target.ability_scores = {**target.ability_scores, 'wis': 14}
    target.derived = {**target.derived, 'saving_throws': {'wis': 2}}
    target.class_resources = {'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1,
        'source_character_id': counterer.id}, 'indomitable_remaining': int(case == 'both')}
    if case == 'counter':
        counterer.char_class, counterer.level = 'Wizard', 5
        counterer.known_spells = counterer.prepared_spells = ['Counterspell']
        counterer.spell_slots = {'3rd': 1}
        target.known_spells = target.prepared_spells = []
        target.spell_slots = {}
        combat.entity_positions = {**combat.entity_positions, counterer.id: {'x': 2, 'y': 5}}
    await db_session.commit()

    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    model, _ = pick_cast(monkeypatch, scene)
    d20 = 20 if case == 'success' else 3 if case in {'both', 'decline', 'replaced'} else 15
    combat_server_dice(d20=[d20, 20], damage=[4])
    dice = dice_spy(monkeypatch)
    request = turn(combat)
    waiting = await post(client, session, host, 'ai-turn', request)
    if case == 'counter':
        assert waiting['pending_counterspell'] and not dice.call_count
        counter_prompt = await prompt(client, session, counterer, host)
        counter_answer = choice(counterer, combat, counter_prompt, 'decline')
        await post(client, session, host, 'reaction', counter_answer)
        waiting = await post(client, session, host, 'ai-turn', request)

    if case == 'immune':
        assert not waiting['spell_result'].get('save_result')
        assert not waiting.get('pending_save') and not dice.call_count
    else:
        assert waiting['pending_save'] and waiting.get('reaction_prompt') is None
        assert await post(client, session, host, 'ai-turn', request) == waiting
        answer = await private_choice(client, session, combat, target, host, owner, d20)
        assert [call.args for call in dice.call_args_list] == [(1, 20)]
        await post(client, session, host, 'reaction', answer, status=403)
        await post(client, session, owner, 'reaction', {**answer, 'target_id': counterer.id}, status=409)
        if case == 'replaced':
            await db_session.refresh(target)
            target.class_resources = {**target.class_resources, 'bardic_inspiration': {
                'die': 'd6', 'uses_remaining': 1, 'source_character_id': target.id}}
            await db_session.commit()
            await post(client, session, owner, 'reaction', answer, status=409)
        if case in {'decline', 'replaced', 'success'}:
            answer['reaction_type'] = 'decline'
        reply = await post(client, session, owner, 'reaction', answer)
        if answer['reaction_type'] == 'bardic_spell_save':
            assert reply['reaction_effect']['bardic_inspiration']['roll'] == 4
        assert await post(client, session, owner, 'reaction', answer) == reply
        if case == 'both':
            pending = reply['reaction_prompt']
            assert pending['save_result']['d20'] == 3 and pending['save_result']['total'] == 9
            reroll = {**answer, 'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'indomitable'}
            await post(client, session, owner, 'reaction', reroll)
            earlier = await post(client, session, owner, 'reaction', answer)
            assert not earlier['pending_save'] and earlier['reaction_effect']['bardic_inspiration']['roll'] == 4
        settled = await post(client, session, host, 'ai-turn', request)
        assert await post(client, session, host, 'ai-turn', request) == settled
        save = settled['spell_result']['save_result']
        assert save['dc'] == 21 and save['success'] == (case not in {'decline', 'replaced'})
        expected = [(1, 20)]
        if answer['reaction_type'] == 'bardic_spell_save':
            expected.append((1, 6))
        if case == 'both':
            expected.append((1, 20))
        assert [call.args for call in dice.call_args_list] == expected

    for row in (session, combat, target):
        await db_session.refresh(row)
    assert_costs(session, scene)
    assert combat.current_turn_index == 1 and model.ainvoke.await_count == 1
    assert ('prone' in target.conditions) == (case in {'decline', 'replaced'})
    assert not get_turn_state(combat, target.id).get('reaction_used')
    assert not get_turn_state(combat, enemy_id).get('ai_spell_continuation')
    assert target.class_resources['bardic_inspiration']['uses_remaining'] == int(case not in {'use', 'both', 'counter'})


@pytest.mark.parametrize('mode', ['confirmed', 'direct', 'legacy_pending'])
async def test_player_laughter_defender_chooses_after_payment(client, db_session, two_observers,
        combat_server_dice, monkeypatch, mode):
    session, caster, target, host, owner = two_observers
    combat, _ = await cast_scene(client, db_session, two_observers, 'indomitable')
    caster.known_spells = caster.prepared_spells = [SPELL]
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    target.char_class, target.level = 'Fighter', 9
    target.known_spells = target.prepared_spells = []
    target.spell_slots = {}
    target.derived = {**target.derived, 'saving_throws': {'wis': 0}}
    target.class_resources = {'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1,
        'source_character_id': caster.id}, 'indomitable_remaining': 1}
    index, _ = next((i, row) for i, row in enumerate(combat.turn_order) if row['character_id'] == caster.id)
    combat.current_turn_index = index
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 2, 'y': 5},
        target.id: {'x': 6, 'y': 5}}
    await db_session.commit()

    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[3, 20], damage=[4])
    dice = dice_spy(monkeypatch)
    intent = {**turn(combat), 'request_id': str(uuid4()), 'caster_id': caster.id,
        'target_ids': [target.id], 'spell_name': SPELL, 'spell_level': 1}
    endpoint, command = 'spell', intent
    if mode != 'direct':
        roll = await post(client, session, host, 'spell-roll', intent)
        endpoint, command = 'spell-confirm', {'pending_spell_id': roll['pending_spell_id']}
        assert not dice.call_count
        await post(client, session, host, endpoint, {**command, 'use_bardic_inspiration': True,
            'bardic_target_id': target.id}, status=403)
        assert not dice.call_count

    if mode == 'legacy_pending':
        # Generate the already-saved pre-roll window with the previous routing.
        with monkeypatch.context() as legacy:
            legacy.setattr('services.combat_control_rules_service.uses_initial_bardic_choice', lambda _spell: False)
            waiting = await post(client, session, host, endpoint, command)
        assert waiting['action'] == 'reaction_prompt' and not dice.call_count
        reaction = {'pending_spell_id': command['pending_spell_id'], 'character_id': target.id,
            'reaction_type': 'decline', 'target_id': target.id}
        settled = await post(client, session, owner, 'reaction', reaction)
        assert settled['action'] == 'reaction_prompt'
        assert settled['reaction_prompt']['trigger'] == 'failed_saving_throw'
        assert [call.args for call in dice.call_args_list] == [(1, 20)]
        await db_session.refresh(target)
        await db_session.refresh(combat)
        assert KEY not in get_turn_state(combat, target.id)
        assert target.class_resources['bardic_inspiration']['uses_remaining'] == 1
        return

    waiting = await post(client, session, host, endpoint, command)
    assert waiting['pending_save'] and waiting.get('reaction_prompt') is None
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
    assert await post(client, session, host, endpoint, command) == waiting
    answer = await private_choice(client, session, combat, target, host, owner, 3)
    await post(client, session, host, 'reaction', answer, status=403)
    if mode == 'confirmed':
        commit = AsyncSession.commit

        async def lose_response(db):
            await commit(db)
            raise RuntimeError('initial Bardic response lost after commit')

        with monkeypatch.context() as failure:
            failure.setattr(AsyncSession, 'commit', lose_response)
            with pytest.raises(RuntimeError, match='initial Bardic response lost'):
                await post(client, session, owner, 'reaction', answer)
    first = await post(client, session, owner, 'reaction', answer)
    assert first['reaction_effect']['bardic_inspiration']['roll'] == 4
    pending = first['reaction_prompt']
    reroll = {**answer, 'pending_reaction_id': pending['pending_reaction_id'], 'reaction_type': 'indomitable'}
    last = await post(client, session, owner, 'reaction', reroll)
    assert last['reaction_effect']['save']['success']
    assert await post(client, session, owner, 'reaction', reroll) == last
    replay = await post(client, session, owner, 'reaction', answer)
    assert not replay['pending_save'] and replay['reaction_effect']['bardic_inspiration']['roll'] == 4
    completed = await post(client, session, host, endpoint, command)
    assert not completed.get('pending_save')
    assert await post(client, session, host, endpoint, command) == completed
    for row in (caster, target, combat):
        await db_session.refresh(row)
    assert [call.args for call in dice.call_args_list] == [(1, 20), (1, 6), (1, 20)]
    assert target.conditions == ['poisoned'] and not caster.concentration
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['action_used']
    assert target.class_resources['indomitable_remaining'] == target.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert not get_turn_state(combat, target.id).get('reaction_used')
