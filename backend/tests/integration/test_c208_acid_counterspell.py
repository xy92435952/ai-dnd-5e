"""An initial Counterspell pause paid costs but has not formed Acid's effect."""
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest

from models import Character
from services.combat_death_save_service import turn_token
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_acid_splash import acid_battle  # noqa: F401
from tests.integration.test_c208_ai_acid_splash import arrange

pytestmark = pytest.mark.integration


def dice_spy(monkeypatch, combat_server_dice):
    from services import dnd_dice
    combat_server_dice(d20=[1], damage=[3])
    spy = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', spy)
    return spy


@pytest.mark.parametrize('direct', [False, True])
@pytest.mark.parametrize('absent_second', [False, True])
async def test_ordinary_initial_counter_keeps_pair_or_cancels_absent_second_before_rolls(
        client, db_session, acid_battle, combat_server_dice, monkeypatch, direct, absent_second):
    session, caster, combat, headers, body = acid_battle
    reactor = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Counter window observer', race='Human', char_class='Wizard', level=5, hp_current=50,
        ability_scores=deepcopy(caster.ability_scores), derived=deepcopy(caster.derived),
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 2},
        equipment={}, class_resources={}, conditions=[], condition_durations={})
    db_session.add(reactor)
    from services.character_control_service import set_character_control
    set_character_control(session, reactor, user_id=caster.user_id)
    session.game_state = {**session.game_state, 'companion_ids': [reactor.id]}
    combat.entity_positions = {**combat.entity_positions, reactor.id: {'x': 6, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': reactor.id, 'is_player': True}]
    await db_session.commit()
    rolls = dice_spy(monkeypatch, combat_server_dice)
    url = f'/game/combat/{session.id}'
    route, command = '/spell', body
    if not direct:
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        route, command = '/spell-confirm', {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url + route, headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert rolls.call_count == 0
    await db_session.refresh(combat)
    await db_session.refresh(session)
    saved = combat.turn_states[caster.id]['pending_spell']
    assert saved['target_ids'] == ['target', 'second'] and saved['cast_costs_paid']
    assert not saved.get('acid_sequence') and not saved.get('save_resolution')
    assert combat.turn_states[caster.id]['action_used']
    if absent_second:
        enemies = deepcopy(session.game_state['enemies'])
        # Explicit durable-presence fixture, matching the existing initial-AI
        # Counterspell absence contract; this is not a new Banishment cast.
        enemies[1]['class_resources'] = {'world_presence': {'status': 'departed', 'reason': 'banishment'}}
        session.game_state = {**session.game_state, 'enemies': enemies}
        await db_session.commit()
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][reactor.id]['pending_spell_reaction']
    answer = {'character_id': reactor.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    if absent_second:
        assert rolls.call_count == 0, 'An absent original target must cancel before any new save or damage roll'
        assert result.json()['damage'] == 0 and result.json()['dice_detail']['cancelled']
    else:
        assert [row['target_id'] for row in result.json()['target_results']] == ['target', 'second']
        assert [row['damage'] for row in result.json()['target_results']] == [6, 6]
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
    parent = await client.post(url + route, headers=headers, json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == result.json()['damage']
    for row in (session, caster, reactor, combat):
        await db_session.refresh(row)
    assert [row['hp_current'] for row in session.game_state['enemies']] == ([100, 100, 100] if absent_second else [94, 94, 100])
    assert caster.spell_slots == {'1st': 3} and reactor.spell_slots == {'3rd': 2}
    assert combat.turn_states[caster.id]['action_used'] and not combat.turn_states[reactor.id].get('reaction_used')
    assert not read_gameplay_state(session).adjudication.instant_counter_windows


@pytest.mark.parametrize('case', ['pair', 'absent_second', 'legacy_single'])
async def test_ai_initial_counter_preserves_original_pair_presence_and_legacy_single(
        client, db_session, acid_battle, combat_server_dice, monkeypatch, case):
    session, hero, second, combat, headers, caster_id, targets, decision = await arrange(
        db_session, acid_battle, monkeypatch, caster_kind='enemy')
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 2}
    await db_session.commit()
    rolls = dice_spy(monkeypatch, combat_server_dice)
    url = f'/game/combat/{session.id}'
    command = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    assert rolls.call_count == 0
    await db_session.refresh(combat)
    await db_session.refresh(session)
    saved = combat.turn_states[caster_id]['ai_spell_continuation']
    assert saved['counter_resolution']['target_ids'] == targets
    assert not saved['counter_resolution'].get('resolved_saves')
    if case == 'absent_second':
        second.class_resources = {'world_presence': {'status': 'departed', 'reason': 'banishment'}}
        await db_session.commit()
    elif case == 'legacy_single':
        # Baseline 138 retained only spell_target for this non-core cantrip;
        # target_ids existed as an empty core-target list, not a new selection.
        state = read_gameplay_state(session)
        for window in state.adjudication.instant_counter_windows.values():
            window.cast_state['context']['target_ids'] = []
            window.pending_snapshot['counter_resolution']['target_ids'] = []
        write_gameplay_state(session, state)
        turn_states = deepcopy(combat.turn_states)
        turn_states[caster_id]['ai_spell_continuation']['counter_resolution']['target_ids'] = []
        combat.turn_states = turn_states
        await db_session.commit()
    prompt = waiting.json()['reaction_prompt']
    answer = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    if case == 'absent_second':
        assert rolls.call_count == 0, 'The second saved target must receive the same pre-effect presence guard as the first'
        assert result.json()['damage'] == 0 and result.json()['dice_result']['dice']['cancelled']
    else:
        expected_ids = targets[:1] if case == 'legacy_single' else targets
        assert [row['target_id'] for row in result.json()['target_results']] == expected_ids
        assert [row['damage'] for row in result.json()['target_results']] == [6] * len(expected_ids)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
    parent = await client.post(url + '/ai-turn', headers=headers, json=command)
    assert parent.status_code == 200 and parent.json()['damage'] == result.json()['damage'], parent.text
    for row in (session, hero, second, combat):
        await db_session.refresh(row)
    assert [hero.hp_current, second.hp_current] == ([100, 100] if case == 'absent_second' else [94, 100] if case == 'legacy_single' else [94, 94])
    assert hero.spell_slots == {'3rd': 2} and session.game_state['enemies'][0]['spell_slots'] == {}
    assert combat.current_turn_index == 1 and decision.await_count == 1
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
