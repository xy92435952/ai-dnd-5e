"""C2-08 explicit Acid Splash targets through authoritative HTTP commands."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, SessionMember, User
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def acid_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.cantrips = ['Acid Splash']
    caster.level = 5
    enemies = deepcopy(session.game_state['enemies'])
    enemies.extend([
        {'id': 'second', 'name': 'Second', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}},
        {'id': 'unselected', 'name': 'Unselected', 'hp_current': 100, 'derived': {'hp_max': 100, 'ac': 10}},
    ])
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 7, 'y': 5},
        'unselected': {'x': 7, 'y': 6}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'second', 'is_enemy': True}, {'character_id': 'unselected', 'is_enemy': True}]
    body.update(spell_name='酸液飞溅', spell_level=0, target_ids=['target', 'second'])
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body


@pytest.mark.parametrize('entry', ['spell', 'spell-roll'])
async def test_two_adjacent_targets_keep_independent_dex_saves_and_exact_replay(
        client, db_session, acid_battle, combat_server_dice, entry):
    session, caster, _, headers, body = acid_battle
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[1, 20], damage=[3])
    response = await client.post(url + '/' + entry, headers=headers, json=body)
    assert response.status_code == 200, response.text
    if entry == 'spell-roll':
        assert response.json()['is_aoe'] is False
        assert [row['id'] for row in response.json()['targets']] == ['target', 'second']
        route, request = '/spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
        response = await client.post(url + route, headers=headers, json=request)
    else:
        route, request = '/spell', body
    assert response.status_code == 200, response.text
    result = response.json()
    rows = result['target_results']
    assert [row['target_id'] for row in rows] == ['target', 'second']
    assert [row['save']['d20'] for row in rows] == [1, 20]
    assert [row['damage'] for row in rows] == [6, 0]
    assert (await client.post(url + route, headers=headers, json=request)).json() == result
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert [row['hp_current'] for row in session.game_state['enemies']] == [94, 100, 100]
    assert caster.spell_slots == {'1st': 3}


async def test_two_failed_saves_share_one_damage_roll_with_separate_resistance(
        client, db_session, acid_battle, combat_server_dice):
    session, _, _, headers, body = acid_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1]['resistances'] = ['acid']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    # A wrongly independent second 2d6 roll would produce 11 instead of 5.
    combat_server_dice(d20=[1, 1], damage=[2, 3, 5, 6])
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert [row['damage'] for row in response.json()['target_results']] == [5, 2]
    await db_session.refresh(session)
    assert [e['hp_current'] for e in session.game_state['enemies']] == [95, 98, 100]


@pytest.mark.parametrize('source_kind', ['character', 'enemy'])
@pytest.mark.parametrize('source_hp', [50, 3])
async def test_both_injuries_precede_concentration_loss_and_linked_resistance_removal(
        client, db_session, acid_battle, combat_server_dice, source_kind, source_hp):
    from services.combat_concentration_effect_service import track_concentration_condition
    session, caster, combat, headers, body = acid_battle
    enemies = deepcopy(session.game_state['enemies'])
    if source_kind == 'character':
        source = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
            name='Saved resistance source', char_class='Wizard', race='Human', level=5,
            hp_current=source_hp, ability_scores=deepcopy(caster.ability_scores),
            derived={**caster.derived, 'hp_max': 50}, concentration='Protection from Energy',
            proficient_saves=[], class_resources={}, equipment={}, conditions=[], condition_durations={})
        db_session.add(source)
        source_id = source.id
        session.game_state = {**session.game_state, 'companion_ids': [source_id]}
        combat.entity_positions = {**combat.entity_positions, source_id: {'x': 6, 'y': 5}}
        combat.turn_order = [*combat.turn_order, {'character_id': source_id, 'is_player': True}]
    else:
        source = enemies[0]
        source.update(hp_current=source_hp, concentration='Protection from Energy')
        source_id = source['id']
    # Explicit saved-condition fixture; this does not claim a new executor for
    # Protection from Energy. The actual command under test is Acid Splash.
    target = enemies[1]
    target.update(conditions=['acid_resistance'], condition_durations={'acid_resistance': -1})
    track_concentration_condition(target, 'acid_resistance', caster_id=source_id,
        spell_name='Protection from Energy', condition_preexisting=False, duration_value=-1)
    session.game_state = {**session.game_state, 'enemies': enemies}
    body['target_ids'] = [source_id, 'second']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}/spell'
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert [row['damage'] for row in result.json()['target_results']] == [6, 3]
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(session)
    saved_target = next(row for row in session.game_state['enemies'] if row['id'] == 'second')
    assert saved_target['hp_current'] == 97 and 'acid_resistance' not in saved_target['conditions']
    if source_kind == 'character':
        await db_session.refresh(source)
        assert source.concentration is None and source.hp_current == max(0, source_hp - 6)
    else:
        saved_source = session.game_state['enemies'][0]
        assert saved_source['concentration'] is None and saved_source['hp_current'] == max(0, source_hp - 6)


@pytest.mark.parametrize('entry', ['spell', 'spell-roll'])
@pytest.mark.parametrize('case', ['empty', 'duplicate', 'three', 'nonadjacent', 'second_out_of_range', 'unknown'])
async def test_invalid_selection_has_no_cost_damage_or_pending(
        client, db_session, acid_battle, entry, case):
    session, caster, combat, headers, body = acid_battle
    if case == 'empty':
        body['target_ids'] = []
    elif case == 'duplicate':
        body['target_ids'] = ['target', 'target']
    elif case == 'three':
        body['target_ids'].append('unselected')
    elif case == 'nonadjacent':
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 9, 'y': 5}}
    elif case == 'second_out_of_range':
        combat.entity_positions = {**combat.entity_positions,
            'target': {'x': 17, 'y': 5}, 'second': {'x': 18, 'y': 5}}
    else:
        body['target_ids'] = ['target', 'not-a-creature']
    await db_session.commit()
    original = deepcopy(session.game_state)
    response = await client.post(f'/game/combat/{session.id}/{entry}', headers=headers, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert session.game_state == original
    assert caster.spell_slots == {'1st': 3}
    assert not (combat.turn_states.get(caster.id) or {}).get('action_used')
    assert not (combat.turn_states.get(caster.id) or {}).get('pending_spell')


@pytest.mark.parametrize('case', ['unseen', 'dead', 'blocked', 'missing_position'])
async def test_one_target_must_be_a_visible_present_creature(
        client, db_session, acid_battle, case):
    session, _, combat, headers, body = acid_battle
    body['target_ids'] = ['target']
    enemies = deepcopy(session.game_state['enemies'])
    if case == 'unseen':
        enemies[0]['conditions'] = ['invisible']
    elif case == 'dead':
        enemies[0].update(hp_current=0, conditions=['dead'])
    elif case == 'blocked':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 8, 'y': 5}}
        combat.grid_data = {'6_5': {'type': 'wall'}}
    else:
        combat.entity_positions = {k: v for k, v in combat.entity_positions.items() if k != 'target'}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert response.status_code == 400, response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'] == enemies


async def test_unpaid_confirmation_revalidates_adjacency_and_replays_cancellation(
        client, db_session, acid_battle):
    session, caster, combat, headers, body = acid_battle
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 10, 'y': 5}}
    await db_session.commit()
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    final = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert final.status_code == 200 and final.json().get('cancelled'), final.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == final.json()
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert not combat.turn_states[caster.id].get('action_used')
    assert caster.spell_slots == {'1st': 3}
    assert [e['hp_current'] for e in session.game_state['enemies']] == [100, 100, 100]


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_two_saved_human_saves_survive_failure_and_replay_without_new_rolls(
        client, db_session, acid_battle, sample_user, combat_server_dice, monkeypatch, fault_stage):
    from services import combat_spell_save_decision_service as decisions
    session, caster, combat, headers, body = acid_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=caster.id, role='host'))
    defenders, owners = [], []
    for index in range(2):
        guest = User(id=str(uuid4()), username=f'acid-guest-{index}', password_hash='unused')
        target = Character(id=str(uuid4()), session_id=session.id, user_id=guest.id, is_player=True,
            name=f'Acid defender {index}', char_class='Fighter', race='Human', level=9,
            hp_current=50, ability_scores=deepcopy(caster.ability_scores),
            derived={**caster.derived, 'hp_max': 50}, proficient_saves=['str', 'con'],
            class_resources={'indomitable_remaining': 1}, conditions=[], condition_durations={})
        db_session.add_all([guest, target, SessionMember(session_id=session.id,
            user_id=guest.id, character_id=target.id, role='player')])
        defenders.append(target)
        owners.append({'Authorization': f'Bearer {create_token(guest.id, guest.username)}'})
    combat.entity_positions = {**combat.entity_positions,
        defenders[0].id: {'x': 6, 'y': 6}, defenders[1].id: {'x': 7, 'y': 6}}
    body['target_ids'] = [d.id for d in defenders]
    await db_session.commit()
    combat_server_dice(d20=[1, 1, 20], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    snapshot = (await client.get(url, headers=owners[0])).json()
    prompt = snapshot['turn_states'][defenders[0].id]['pending_indomitable']
    first_request = {'character_id': defenders[0].id, 'combat_id': combat.id,
        'reaction_type': 'decline', 'pending_reaction_id': prompt['pending_reaction_id']}
    first = await client.post(url + '/reaction', headers=owners[0], json=first_request)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    for defender in defenders:
        await db_session.refresh(defender)
        assert defender.hp_current == 50
    snapshot = (await client.get(url, headers=owners[1])).json()
    prompt = snapshot['turn_states'][defenders[1].id]['pending_indomitable']
    answer = {'character_id': defenders[1].id, 'combat_id': combat.id,
        'reaction_type': 'indomitable', 'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url + '/reaction', headers=owners[0], json=answer)).status_code == 403
    delegated = await client.post(f'/game/sessions/{session.id}/characters/{defenders[1].id}/controller',
        headers=owners[1], json={'kind': 'ai'})
    assert delegated.status_code == 200, delegated.text
    assert (await client.post(url + '/reaction', headers=owners[1], json=answer)).status_code == 403
    current = (await client.get(url, headers=headers)).json()
    assert current['turn_states'][defenders[1].id]['pending_indomitable']['pending_reaction_id'] == answer['pending_reaction_id']
    real_commit = decisions.commit_revisioned

    async def fail_commit(db, current, **kwargs):
        if fault_stage == 'after_commit':
            await real_commit(db, current, **kwargs)
        raise RuntimeError('injected C208 acid commit failure')

    monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
    with pytest.raises(RuntimeError, match='injected C208 acid commit failure'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
    await db_session.refresh(combat)
    if fault_stage == 'before_commit':
        for defender in defenders:
            await db_session.refresh(defender)
            assert defender.hp_current == 50
        assert combat.turn_states[defenders[1].id]['pending_indomitable']['pending_reaction_id'] == answer['pending_reaction_id']
    combat_server_dice(d20=[20], damage=[3])
    final = await client.post(url + '/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == final.json()
    assert (await client.post(url + '/reaction', headers=owners[1], json=answer)).status_code == 403
    original = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert original.status_code == 200 and not original.json()['pending_save'], original.text
    for defender in defenders:
        await db_session.refresh(defender)
    assert [d.hp_current for d in defenders] == [44, 50]
    assert [d.class_resources['indomitable_remaining'] for d in defenders] == [1, 0]
    assert [r['save']['d20'] for r in original.json()['target_results']] == [1, 20]


@pytest.mark.parametrize('later_absence', [None, 'caster', 'second_target'])
async def test_first_target_absorb_elements_preserves_both_saves_shared_roll_and_parent_receipt(
        client, db_session, acid_battle, combat_server_dice, later_absence):
    session, caster, combat, headers, body = acid_battle
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Acid defense', char_class='Wizard', race='Human', level=5, hp_current=50,
        ability_scores=deepcopy(caster.ability_scores), derived={**caster.derived, 'hp_max': 50},
        known_spells=['Absorb Elements'], spell_slots={'1st': 2}, equipment={},
        class_resources={}, conditions=[], condition_durations={})
    db_session.add(defender)
    session.game_state = {**session.game_state, 'companion_ids': [defender.id]}
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 6, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': defender.id, 'is_player': True}]
    body['target_ids'] = [defender.id, 'target']
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[2, 3, 5, 6])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    await db_session.refresh(defender)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert defender.hp_current == 50 and session.game_state['enemies'][0]['hp_current'] == 100
    raw = combat.turn_states[caster.id]['pending_spell']
    assert raw['acid_sequence']['shared_damage']['raw'] == 5
    assert [row['d20'] for row in raw['save_resolution']['phase']['results'].values()] == [1, 1]
    public = (await client.get(url, headers=headers)).json()
    assert not {'acid_sequence', 'acid_damage', 'acid_cast_state'} & set(public['turn_states'][caster.id]['pending_spell'])
    prompt = public['turn_states'][defender.id]['pending_attack_reaction']
    request = {'character_id': defender.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    if later_absence:
        # Explicit saved Banishment fixture changes presence while this spell's
        # complete target/save/raw facts are already committed; no new cast is claimed.
        from services.combat_banishment_service import begin_banishment
        enemies = deepcopy(session.game_state['enemies'])
        next(e for e in enemies if e['id'] == 'unselected')['concentration'] = 'Banishment'
        session.game_state = {**session.game_state, 'enemies': enemies}
        await begin_banishment(db_session, session=session, combat=combat, caster_id='unselected',
            target_ids=[caster.id if later_absence == 'caster' else 'target'],
            spell_level=4, cast_id=str(uuid4()))
        await db_session.commit()
    combat_server_dice(d20=[20], damage=[6])
    final = await client.post(url + '/reaction', headers=headers, json=request)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == final.json()
    parent = await client.post(url + '/spell', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    assert [row['damage'] for row in parent.json()['target_results']] == [2, 5]
    assert [row['save']['d20'] for row in parent.json()['target_results']] == [1, 1]
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 48 and defender.spell_slots == {'1st': 1}
    assert session.game_state['enemies'][0]['hp_current'] == 95


@pytest.mark.parametrize('reaction', ['concentration', 'hellish_rebuke'])
async def test_first_injury_aftermath_resumes_second_target_without_reapplying_first(
        client, db_session, acid_battle, combat_server_dice, reaction):
    session, caster, combat, headers, body = acid_battle
    if reaction == 'hellish_rebuke':
        caster.hp_current = 1
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Acid aftermath', char_class='Fighter' if reaction == 'concentration' else 'Wizard',
        race='Human', level=9, hp_current=50, ability_scores=deepcopy(caster.ability_scores),
        derived={**caster.derived, 'hp_max': 50}, proficient_saves=[],
        known_spells=['Hellish Rebuke'] if reaction == 'hellish_rebuke' else [],
        spell_slots={'1st': 2}, equipment={}, conditions=[], condition_durations={},
        concentration='Bless' if reaction == 'concentration' else None,
        class_resources={'indomitable_remaining': 1} if reaction == 'concentration' else {})
    db_session.add(defender)
    session.game_state = {**session.game_state, 'companion_ids': [defender.id]}
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 6, 'y': 6}}
    combat.turn_order = [*combat.turn_order, {'character_id': defender.id, 'is_player': True}]
    body['target_ids'] = [defender.id, 'target']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    if reaction == 'concentration':
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][defender.id]['pending_indomitable']
        assert prompt['save_result']['ability'] == 'dex'
        first = await client.post(url + '/reaction', headers=headers, json={
            'character_id': defender.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'})
        assert first.status_code == 200 and first.json()['pending_concentration'], first.text
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 44
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert [row['damage'] for row in first.json()['target_results']] == [6, 6]
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][defender.id][
        'pending_indomitable' if reaction == 'concentration' else 'pending_attack_reaction']
    request = {'character_id': defender.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'indomitable' if reaction == 'concentration' else 'hellish_rebuke'}
    combat_server_dice(d20=[20], damage=[6])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    parent = await client.post(url + '/spell', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    assert [row['damage'] for row in parent.json()['target_results']] == [6, 6]
    assert [row['save']['d20'] for row in parent.json()['target_results']] == [1, 1]
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 44 and session.game_state['enemies'][0]['hp_current'] == 94
    if reaction == 'hellish_rebuke':
        await db_session.refresh(caster)
        assert caster.hp_current == 0  # The original simultaneous spell still hits its second target.


async def test_first_injury_banishment_arrival_keeps_saved_second_save_and_shared_damage(
        client, db_session, shield_battle, combat_server_dice):
    from tests.integration.test_banishment_return_spells import setup
    from tests.integration.test_indomitable_hazards import choice
    session, caster, combat, headers, body, ward = shield_battle
    passenger, url = await setup(db_session, shield_battle)
    caster.cantrips = ['Acid Splash']
    body.update(spell_name='酸液飞溅', spell_level=0, target_ids=[ward.id, 'target'])
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 6, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json().get('return_spell'), first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == passenger.id
    await db_session.refresh(ward)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == 94 and session.game_state['enemies'][0]['hp_current'] == 94
    assert [row['damage'] for row in first.json()['target_results']] == [6, 6]
    assert combat.turn_states[caster.id]['pending_spell']['acid_sequence']['index'] == 0
    snapshot = await client.get(url, headers=headers)
    assert all(key not in snapshot.text for key in ('acid_damage', 'acid_cast_state', 'acid_sequence', 'acid_pending'))
    request = choice(passenger, combat, prompt, 'decline')
    combat_server_dice(d20=[20], damage=[6])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    parent = await client.post(url + '/spell', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    assert [row['damage'] for row in parent.json()['target_results']] == [6, 6]
    assert [row['save']['d20'] for row in parent.json()['target_results']] == [1, 1]
    await db_session.refresh(ward)
    await db_session.refresh(passenger)
    await db_session.refresh(session)
    assert ward.hp_current == 94 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['hp_current'] == 94


@pytest.mark.parametrize('case', ['both_fail', 'bard_saves', 'absorb_then_words', 'before_commit', 'after_commit'])
async def test_cutting_words_reduces_one_shared_roll_before_either_target_hp(
        client, db_session, acid_battle, combat_server_dice, monkeypatch, case):
    session, caster, combat, headers, body = acid_battle
    defenders = []
    for index in range(2):
        target = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
            name=f'Acid shared roll {index}', char_class='Bard' if index else 'Wizard',
            subclass='Lore' if index else None, race='Human', level=5, hp_current=50,
            ability_scores=deepcopy(caster.ability_scores), derived={**caster.derived, 'hp_max': 50},
            class_resources={'bardic_inspiration_remaining': 2} if index else {},
            known_spells=['Absorb Elements'] if not index and case == 'absorb_then_words' else [],
            spell_slots={'1st': 2}, equipment={}, conditions=[], condition_durations={})
        db_session.add(target)
        defenders.append(target)
    session.game_state = {**session.game_state, 'companion_ids': [d.id for d in defenders]}
    combat.entity_positions = {**combat.entity_positions,
        defenders[0].id: {'x': 6, 'y': 6}, defenders[1].id: {'x': 7, 'y': 6}}
    combat.turn_order = [*combat.turn_order, *[{'character_id': d.id, 'is_player': True} for d in defenders]]
    body['target_ids'] = [d.id for d in defenders]
    await db_session.commit()
    combat_server_dice(d20=[1, 20 if case == 'bard_saves' else 1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    if case == 'absorb_then_words':
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][defenders[0].id]['pending_attack_reaction']
        answered = await client.post(url + '/reaction', headers=headers, json={
            'character_id': defenders[0].id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'})
        assert answered.status_code == 200 and answered.json()['pending_defense'], answered.text
    for target in defenders:
        await db_session.refresh(target)
        assert target.hp_current == 50
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][defenders[1].id]['pending_attack_reaction']
    assert any(option['type'] == 'cutting_words_damage' for option in prompt['options'])
    request = {'character_id': defenders[1].id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
    combat_server_dice(d20=[20], damage=[2])
    if case in {'before_commit', 'after_commit'}:
        from services import state_revision_service as revisions
        real_commit = revisions.commit_revisioned

        async def fail_commit(db, current, **kwargs):
            if case == 'after_commit':
                await real_commit(db, current, **kwargs)
            raise RuntimeError('injected shared acid injury commit failure')

        monkeypatch.setattr(revisions, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='injected shared acid injury commit failure'):
            await client.post(url + '/reaction', headers=headers, json=request)
        monkeypatch.setattr(revisions, 'commit_revisioned', real_commit)
        if case == 'before_commit':
            for target in defenders:
                await db_session.refresh(target)
                assert target.hp_current == 50
            await db_session.refresh(combat)
            assert defenders[1].class_resources['bardic_inspiration_remaining'] == 2
            assert not combat.turn_states[defenders[1].id].get('reaction_used')
            saved = combat.turn_states[caster.id]['pending_spell']
            assert saved['acid_sequence']['shared_damage']['raw'] == 6
            assert saved['acid_sequence']['phase'] == 'defenses'
        combat_server_dice(d20=[20], damage=[2 if case == 'before_commit' else 6])
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    parent = await client.post(url + '/spell', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    expected = [2 if case == 'absorb_then_words' else 4, 0 if case == 'bard_saves' else 4]
    assert [row['damage'] for row in parent.json()['target_results']] == expected
    assert parent.json()['dice_detail']['base_roll']['rolls'] == [3, 3]
    assert parent.json()['dice_detail']['shared_damage_reduction'] == 2
    for target in defenders:
        await db_session.refresh(target)
    assert [d.hp_current for d in defenders] == [50 - n for n in expected]
    assert defenders[1].class_resources['bardic_inspiration_remaining'] == 1
    assert defenders[0].spell_slots['1st'] == (1 if case == 'absorb_then_words' else 2)
