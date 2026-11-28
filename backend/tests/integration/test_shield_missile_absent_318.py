"""A paid split Magic Missile keeps other targets when the Shield target leaves."""
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_magic_missile_shield import missile_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import choice, shield_battle, start  # noqa: F401


@pytest.mark.integration
async def test_absent_shield_target_does_not_cancel_other_darts(client, db_session, missile_battle,
        combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = missile_battle
    allocation = [ward.id, 'target', ward.id]
    body['target_ids'] = allocation
    combat_server_dice(damage=[3])
    from services import dnd_rules
    dice = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)

    url, confirm, opening = await start(client, missile_battle)
    assert opening['pending_defense'] and not dice.called
    board = (await client.get(url, headers=headers)).json()
    prompt = board['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'magic_missile'
    for who in (session, caster, combat, ward):
        await db_session.refresh(who)
    assert get_turn_state(combat, caster.id)['pending_spell']['missile_sequence']['darts'] == allocation
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == 3

    # Restore a separately paid absence while the current shield decision waits.
    caster.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
        target_ids=[ward.id], spell_level=4, cast_id='saved-absent-shield-target')
    await db_session.commit()
    assert is_banished(ward)
    closed = (await client.get(url, headers=headers)).json()
    restored = closed['turn_states'][ward.id]['pending_attack_reaction']
    assert restored['pending_reaction_id'] == prompt['pending_reaction_id']
    assert not restored['options'] and restored['cancellation_reason'] == 'participant_absent'
    answer = choice(ward, combat, restored, 'decline')
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == 4, result
    assert [(row['target_id'], row['damage'], row.get('cancelled', False))
            for row in result['dice_detail']['missiles']] == [
                (ward.id, 0, True), ('target', 4, False), (ward.id, 0, True)]
    for who in (session, caster, combat, ward):
        await db_session.refresh(who)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 96
    assert ward.spell_slots['1st'] == 3 and caster.spell_slots['1st'] == 2
    assert not get_turn_state(combat, ward.id).get('reaction_used')
    assert not get_turn_state(combat, ward.id).get('pending_attack_reaction')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == result
    replay = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert replay.status_code == 200 and replay.json()['damage'] == 4
    dice.assert_called_once_with('1d4+1')


@pytest.mark.integration
@pytest.mark.parametrize('pact', [False, True], ids=['paid-absent', 'restored-pact-shield'])
async def test_paid_player_shield_preserves_split_missiles_and_actual_cost(client, db_session, missile_battle,
        combat_server_dice, monkeypatch, pact):
    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived
    from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
    from tests.integration.test_long_casting_counterspell import choice as counter_choice

    session, caster, combat, headers, body, ward = missile_battle
    observer, guest = await add_counter_guest(db_session, session, combat, caster, position=8)
    observer.known_spells = observer.prepared_spells = []
    set_character_control(session, ward, user_id=caster.user_id)
    initial_slots = {'4th': 2} if pact else {'1st': 3}
    paid_slots = {'4th': 1} if pact else {'1st': 2}
    slot_level = 4 if pact else 1
    if pact:
        # A saved, already-known Hexblade spell exercises the Pact pool. This
        # test deliberately leaves the subclass's public learning list alone.
        ward.char_class, ward.subclass, ward.level = 'Warlock', 'Hexblade', 7
        ward.derived = calc_derived('Warlock', ward.level, ward.ability_scores, ward.subclass)
        assert ward.derived['spell_slots_max'] == initial_slots
        ward.known_spells, ward.prepared_spells = ['Shield'], []
        ward.spell_slots = initial_slots
    allocation = [ward.id, 'target', ward.id]
    body['target_ids'] = allocation
    await db_session.commit()

    combat_server_dice(damage=[3])
    from services import dnd_rules
    dice = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)
    url, confirm, opening = await start(client, missile_battle)
    assert opening['pending_defense'] and not dice.called
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert [option['spell_slot_level'] for option in prompt['options']] == [slot_level]
    await db_session.refresh(observer)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    await db_session.commit()
    answer = {**choice(ward, combat, prompt), 'spell_slot_level': slot_level}
    if pact:
        refused = await client.post(url+'/reaction', headers=headers, json={**answer, 'spell_slot_level': 1})
        assert refused.status_code == 409, refused.text
        await db_session.refresh(ward)
        assert ward.spell_slots == initial_slots
    paid = await client.post(url+'/reaction', headers=headers, json=answer)
    assert paid.status_code == 200 and paid.json()['pending_counterspell'] and not dice.called, paid.text
    assert paid.json().get('reaction_prompt') is None
    board = (await client.get(url, headers=guest)).json()
    own = board['turn_states'][observer.id]['pending_spell_reaction']
    assert own['caster_id'] == ward.id and own['spell_level'] == slot_level
    assert own['pending_reaction_id'] not in str((await client.get(url, headers=headers)).json())
    for who in (session, caster, combat, ward):
        await db_session.refresh(who)
    assert ward.spell_slots == paid_slots and caster.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert 'shield_spell' not in ward.conditions and get_turn_state(combat, ward.id)['reaction_used']
    if not pact:
        caster.concentration = 'Banishment'
        await begin_banishment(db_session, session=session, combat=combat, caster_id=caster.id,
            target_ids=[ward.id], spell_level=4, cast_id='saved-paid-shield-target-away')
        await db_session.commit()
        assert is_banished(ward)
        restored = (await client.get(url, headers=guest)).json()['turn_states'][observer.id]['pending_spell_reaction']
        assert restored['pending_reaction_id'] == own['pending_reaction_id'] and not restored['options']
    decline = counter_choice(observer, combat, own, 'decline')
    forbidden = await client.post(url+'/reaction', headers=headers, json=decline)
    assert forbidden.status_code == 403, forbidden.text
    result = await client.post(url+'/reaction', headers=guest, json=decline)
    assert result.status_code == 200 and result.json()['damage'] == 4, result.text
    data = result.json()
    darts = data['dice_detail']['missiles']
    assert [row['target_id'] for row in darts] == allocation
    assert [row['damage'] for row in darts] == [0, 4, 0]
    flag = 'spell_blocked' if pact else 'cancelled'
    assert [row.get(flag, False) for row in darts] == [True, False, True]
    for who in (session, combat, ward, observer):
        await db_session.refresh(who)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 96
    assert ward.spell_slots == paid_slots and observer.spell_slots == {'3rd': 1}
    assert ('shield_spell' in ward.conditions) is pact
    assert (await client.post(url+'/reaction', headers=guest, json=decline)).json() == data
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and root.json()['damage'] == 4, root.text
    child = await client.post(url+'/reaction', headers=headers, json=answer)
    assert child.status_code == 200 and child.json()['damage'] == 4, child.text
    dice.assert_called_once_with('1d4+1')
    if pact:
        end = await client.post(url+'/end', headers=headers, json={'combat_id': combat.id, 'request_id': str(uuid4())})
        assert end.status_code == 200, end.text
        rest_url = f'/game/sessions/{session.id}/rest'
        params = {'rest_type': 'short'}
        proposal = await client.post(rest_url, params=params, headers=headers, json={'request_id': str(uuid4())})
        assert proposal.status_code == 200 and proposal.json()['status'] == 'awaiting_consent', proposal.text
        rest = await client.post(rest_url, params=params, headers=guest, json={
            'request_id': str(uuid4()), 'proposal_id': proposal.json()['rest_id']})
        assert rest.status_code == 200 and rest.json()['status'] == 'completed', rest.text
        await db_session.refresh(ward)
        assert ward.spell_slots == initial_slots


@pytest.mark.integration
async def test_enemy_magic_missile_resumes_around_absent_player_shield(client, db_session, missile_battle,
        combat_server_dice, monkeypatch):
    from services import ai_combat_agent, dnd_rules
    from services.character_control_service import set_character_control
    from services.combat_death_save_service import turn_token

    session, hero, combat, headers, _, ward = missile_battle
    hero.hp_current, hero.known_spells = 100, []
    hero.derived = {**hero.derived, 'hp_max': 100}
    set_character_control(session, ward, user_id=hero.user_id)
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['Magic Missile'], 'spell_slots': {'1st': 2}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], *combat.turn_order[:-1]]
    await db_session.commit()

    allocation = [ward.id, hero.id, ward.id]
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '魔法飞弹',
        'target_id': ward.id, '_missile_targets': allocation, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(damage=[3])
    dice = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)
    url, request = f'/game/combat/{session.id}', {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_defense'] and not dice.called, waiting.text
    for who in (session, combat, hero, ward):
        await db_session.refresh(who)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=[ward.id], spell_level=4, cast_id='saved-enemy-missile-target-away')
    await db_session.commit()

    board = (await client.get(url, headers=headers)).json()
    prompt = board['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'magic_missile' and not prompt['options']
    answer = choice(ward, combat, prompt, 'decline')
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and response.json()['damage'] == 4, response.text
    assert [(row['target_id'], row['damage'], row.get('cancelled', False))
            for row in response.json()['target_results']] == [(ward.id, 0, True), (hero.id, 4, False)]
    for who in (session, combat, hero, ward):
        await db_session.refresh(who)
    assert ward.hp_current == 100 and hero.hp_current == 96
    assert ward.spell_slots == {'1st': 3} and session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert combat.current_turn_index == 1
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == response.json()
    replay = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json()['damage'] == 4, replay.text
    assert decision.await_count == 1
    dice.assert_called_once_with('1d4+1')


@pytest.mark.integration
async def test_readied_magic_missile_resumes_around_absent_mover_shield(client, db_session, missile_battle,
        combat_server_dice, combat_turn_intent, monkeypatch):
    from services import dnd_rules
    from services.character_control_service import set_character_control

    session, caster, combat, headers, _, ward = missile_battle
    set_character_control(session, ward, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ready = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '魔法飞弹', 'spell_level': 1,
        'expected_turn_token': f'1:0:{caster.id}'})
    assert ready.status_code == 200, ready.text
    advance = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert advance.status_code == 200, advance.text
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
    moved = await client.post(url+'/move', headers=headers, json=move)
    assert moved.status_code == 200 and moved.json().get('pending_movement'), moved.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]['pending_ready_trigger']
    release = {'character_id': caster.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': ward.id,
        'reaction_type': 'ready_spell', 'ready_spell_target_ids': [ward.id, 'target', ward.id]}
    combat_server_dice(d20=[20], damage=[3])
    dice = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'] and not dice.called, waiting.text
    assert waiting.json()['movement_result']['ready_action_results'][0]['pending_defense']
    for who in (session, combat, caster, ward):
        await db_session.refresh(who)
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots == {'1st': 3}
    # A separate completed Banishment on the mover removes its position before
    # the child defense answer. It must not put an absent mover back on the map.
    enemy = {**session.game_state['enemies'][0], 'concentration': 'Banishment'}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[ward.id], spell_level=4, cast_id='saved-ready-missile-mover-away')
    await db_session.commit()

    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert not prompt['options']
    answer = choice(ward, combat, prompt, 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    proof = replay.json()['ready_action_results'][0]
    assert [(row['target_id'], row['damage'], row.get('cancelled', False))
            for row in proof['target_results']] == [(ward.id, 0, True), ('target', 4, False)]
    for who in (session, combat, ward):
        await db_session.refresh(who)
    assert is_banished(ward) and ward.id not in combat.entity_positions
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 96
    assert ward.spell_slots == {'1st': 3} and caster.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == replay.json()
    dice.assert_called_once_with('1d4+1')


@pytest.mark.integration
async def test_absent_missile_caster_keeps_original_whole_cast_cancellation(client, db_session, missile_battle,
        monkeypatch):
    from services import dnd_rules

    session, caster, combat, headers, body, ward = missile_battle
    body['target_ids'] = [ward.id, 'target', ward.id]
    dice = Mock(wraps=dnd_rules.roll_dice)
    monkeypatch.setattr(dnd_rules, 'roll_dice', dice)
    url, confirm, opening = await start(client, missile_battle)
    assert opening['pending_defense'] and not dice.called
    for who in (session, combat, caster, ward):
        await db_session.refresh(who)
    enemy = {**session.game_state['enemies'][0], 'concentration': 'Banishment'}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[caster.id], spell_level=4, cast_id='saved-missile-caster-away')
    await db_session.commit()

    board = (await client.get(url, headers=headers)).json()
    prompt = board['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['cancellation_reason'] == 'participant_absent' and not prompt['options']
    answer = choice(ward, combat, prompt, 'decline')
    response = await client.post(url+'/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    cancelled = response.json()
    assert cancelled['damage'] == 0 and cancelled['dice_detail']['cancelled']
    assert 'missiles' not in cancelled['dice_detail']
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == cancelled
    replay = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert replay.status_code == 200 and replay.json()['dice_detail'] == cancelled['dice_detail'], replay.text
    for who in (session, caster, ward):
        await db_session.refresh(who)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == 3
    dice.assert_not_called()
