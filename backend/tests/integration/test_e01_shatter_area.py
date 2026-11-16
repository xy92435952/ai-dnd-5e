"""Native Shatter HTTP parents under the 2026-11-16 grid-centre ruling.

Historical test names retain their axial layouts and stable identities. The
earlier component reports used an axis oracle; current tests use production
sphere membership, including the separate diagonal/boundary/wall case below.
"""
from copy import deepcopy
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def assert_persisted_shared_words(client, db, session, headers, bards, rolls, raw, evidence_name):
    """The final log survives refresh and later actor/resource changes."""
    from sqlalchemy import select
    from models import GameLog
    logs = list((await db.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars())
    completed = [log for log in logs if (log.dice_result or {}).get('dice', {}).get('object_results')]
    assert len(completed) == 1
    log = completed[0]
    expected, previous = [], raw
    for index, (bard, roll) in enumerate(zip(bards, rolls)):
        after = max(0, raw - max(rolls[:index + 1]))
        expected.append({'reactor_id': str(bard.id), 'reactor_name': bard.name,
            'reaction_type': 'cutting_words_damage' if roll else 'decline', 'roll': roll,
            'spent': bool(roll), 'reaction_spent': bool(roll),
            **({'die': 'd8', 'uses_remaining': 1} if roll else {}),
            'damage_roll_before': previous, 'damage_roll_after': after,
            'damage_prevented': previous - after})
        previous = after
    dice = log.dice_result['dice']
    assert dice.get('cutting_words_choices') == expected, dice
    assert dice['cutting_words_aggregation'] == 'max'
    assert dice['shared_damage_reduction'] == min(raw, max(rolls))
    original = deepcopy(log.dice_result)
    for bard in bards:
        bard.name = 'Changed after the original choice'
        bard.level = 1
        bard.class_resources = {'bardic_inspiration_remaining': 99}
    await db.commit()
    before = deepcopy((session.game_state, session.combat_revision))
    for _ in range(2):
        response = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert response.status_code == 200, response.text
        public = next(row for row in response.json()['logs'] if row['id'] == log.id)
        assert public['dice_result']['dice']['cutting_words_choices'] == expected
        assert public['dice_result']['dice']['cutting_words_aggregation'] == 'max'
    await db.refresh(log)
    await db.refresh(session)
    assert log.dice_result == original
    assert before == (session.game_state, session.combat_revision)
    import json, os
    from pathlib import Path
    if os.environ.get('AREA_CW_LOG_EVIDENCE_DIR'):
        path = Path(os.environ['AREA_CW_LOG_EVIDENCE_DIR']) / f'{evidence_name}.json'
        assert not path.exists()
        path.write_bytes(json.dumps(public, ensure_ascii=False, indent=2).encode('utf-8'))


@pytest.fixture
async def shatter_axis(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.level = 5
    caster.known_spells = caster.prepared_spells = ['Shatter']
    caster.spell_slots = {'2nd': 3, '3rd': 1}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({'id': 'second', 'name': 'Second', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 10}, 'resistances': ['thunder']})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, 'target': {'x': 6, 'y': 5}, 'second': {'x': 8, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'is_enemy': True}]
    body.update(spell_name='碎裂术', spell_level=2, target_ids=['target'], aoe_center='7_5')
    import api.combat.spell_rolls as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body


async def test_native_sphere_diagonals_inclusive_boundary_and_wall_membership(
        client, db_session, shatter_axis, combat_server_dice, monkeypatch):
    from services import dnd_dice
    session, caster, combat, headers, body = shatter_axis
    enemies = deepcopy(session.game_state['enemies'])
    extra_ids = ('far_diagonal', 'boundary', 'behind_wall', 'half_covered', 'sight_obscured')
    for identity in extra_ids:
        enemies.append({'id': identity, 'name': identity, 'hp_current': 100,
            'ability_scores': {'con': 10}, 'derived': {'hp_max': 100, 'ac': 10}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, *[
        {'character_id': identity, 'is_enemy': True}
        for identity in extra_ids]]
    combat.entity_positions = {caster.id: {'x': 7, 'y': 1},
        'target': {'x': 8, 'y': 6},       # (+1,+1): inside the 10-ft sphere.
        'second': {'x': 9, 'y': 6},       # (+2,+1): outside.
        'far_diagonal': {'x': 9, 'y': 7}, # (+2,+2): outside.
        'boundary': {'x': 9, 'y': 5},     # (+2,0): included boundary.
        'behind_wall': {'x': 5, 'y': 5},  # Distance qualifies; straight path blocked.
        'half_covered': {'x': 7, 'y': 7},
        'sight_obscured': {'x': 7, 'y': 3}}
    combat.grid_data = {'6_5': 'wall', '7_6': 'half_cover',
        '7_4': {'terrain': 'floor', 'blocks_sight': True}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    result = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert {row['target_id']: row['damage'] for row in result.json()['target_results']} == {
        'target': 9, 'boundary': 9, 'half_covered': 9, 'sight_obscured': 9}
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 4
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 3
    await db_session.refresh(session)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 91, 'second': 100, 'far_diagonal': 100, 'boundary': 91, 'behind_wall': 100,
        'half_covered': 91, 'sight_obscured': 91}


@pytest.mark.parametrize('entry', ['spell', 'spell-roll'])
async def test_axis_all_targets_share_roll_and_con_half_then_resistance(client,
        db_session, shatter_axis, combat_server_dice, entry):
    session, caster, combat, headers, body = shatter_axis
    combat_server_dice(d20=[1, 20], damage=[3, 3, 3, 7, 7, 7])
    url = f'/game/combat/{session.id}'
    result = await client.post(url + '/' + entry, headers=headers, json=body)
    assert result.status_code == 200, result.text
    if entry == 'spell-roll':
        assert {r['id'] for r in result.json()['targets']} == {'target', 'second'}
        route = '/spell-confirm'
        request = {'pending_spell_id': result.json()['pending_spell_id']}
        result = await client.post(url + route, headers=headers, json=request)
    else:
        route, request = '/spell', body
    assert result.status_code == 200, result.text
    rows = result.json()['target_results']
    assert [r['target_id'] for r in rows] == ['target', 'second']
    assert [r['save']['ability'] for r in rows] == ['con', 'con']
    assert [r['save']['d20'] for r in rows] == [1, 20]
    assert [r['damage'] for r in rows] == [9, 2]
    assert (await client.post(url + route, headers=headers, json=request)).json() == result.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots == {'2nd': 2, '3rd': 1}
    assert [r['hp_current'] for r in session.game_state['enemies']] == [91, 98]


async def test_axis_upcast_uses_one_extra_die_in_same_shared_roll(client, db_session,
        shatter_axis, combat_server_dice):
    session, caster, _, headers, body = shatter_axis
    body['spell_level'] = 3
    combat_server_dice(d20=[1], damage=[2, 3, 4, 5, 8])
    result = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert [r['damage'] for r in result.json()['target_results']] == [14, 7]
    await db_session.refresh(caster)
    assert caster.spell_slots == {'2nd': 3, '3rd': 0}


@pytest.mark.parametrize('reaction', ['concentration', 'hellish_rebuke'])
async def test_axis_all_injuries_precede_con_or_retaliation_and_replay_once(
        client, db_session, shatter_axis, combat_server_dice, reaction):
    session, caster, combat, headers, body = shatter_axis
    if reaction == 'hellish_rebuke':
        caster.hp_current = 1
    defender = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
        name='Area aftermath', char_class='Fighter' if reaction == 'concentration' else 'Wizard',
        race='Human', level=9, hp_current=50, ability_scores=deepcopy(caster.ability_scores),
        derived={**caster.derived, 'hp_max': 50}, proficient_saves=[],
        known_spells=['Hellish Rebuke'] if reaction == 'hellish_rebuke' else [],
        spell_slots={'1st': 2}, equipment={}, conditions=[], condition_durations={},
        concentration='Bless' if reaction == 'concentration' else None,
        class_resources={'indomitable_remaining': 1} if reaction == 'concentration' else {})
    db_session.add(defender)
    session.game_state = {**session.game_state, 'companion_ids': [defender.id]}
    combat.entity_positions = {**combat.entity_positions, defender.id: {'x': 6, 'y': 5}, 'second': {'x': 14, 'y': 5}}
    combat.turn_order = [combat.turn_order[0], {'character_id': defender.id, 'is_player': True}, *combat.turn_order[1:]]
    body['target_ids'] = [defender.id, 'target']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    if reaction == 'concentration':
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][defender.id]['pending_indomitable']
        assert prompt['save_result']['ability'] == 'con'
        first = await client.post(url + '/reaction', headers=headers, json={
            'character_id': defender.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'})
        assert first.status_code == 200 and first.json()['pending_concentration'], first.text
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 41
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert [row['damage'] for row in first.json()['target_results']] == [9, 9]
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
    assert [row['damage'] for row in parent.json()['target_results']] == [9, 9]
    assert [row['save']['d20'] for row in parent.json()['target_results']] == [1, 1]
    await db_session.refresh(defender)
    await db_session.refresh(session)
    assert defender.hp_current == 41 and session.game_state['enemies'][0]['hp_current'] == 91
    if reaction == 'hellish_rebuke':
        await db_session.refresh(caster)
        assert caster.hp_current == 0  # The original simultaneous spell still hits its second target.


@pytest.fixture
async def object_bards(db_session, shatter_axis):
    from tests.unit.test_firebolt_object import content
    from services.world_state_service import initialize_module_world
    from services.combat_object_service import bind_authored_combat_objects
    session, caster, combat, headers, body = shatter_axis
    raw = content()
    raw['scenes'][0]['combat_start']['objects']['crate'] = {'x': 7, 'y': 5}
    raw['gameplay_world']['entities']['crate']['object_combat'].update(magical=False, thunder_response='normal')
    raw['gameplay_world']['entities']['crate']['visibility'] = {'scope': 'party'}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'room'}}
    initialize_module_world(session, raw, authored_physical=True)
    bind_authored_combat_objects(session, combat, SimpleNamespace(file_type='json', parsed_content={**raw,
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}), authored_positions=True)
    bards = []
    for index in range(2):
        bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id, is_player=True,
            name=f'Outside Bard {index}', char_class='Bard', subclass='Lore', level=5, race='Human',
            hp_current=40, ability_scores=deepcopy(caster.ability_scores),
            derived=calc_derived('Bard', 5, caster.ability_scores), equipment={},
            class_resources={'bardic_inspiration_remaining': 2}, conditions=[], condition_durations={})
        db_session.add(bard)
        bards.append(bard)
    session.game_state = {**session.game_state, 'companion_ids': [bard.id for bard in bards]}
    combat.entity_positions = {caster.id: {'x': 1, 'y': 5}, 'target': {'x': 12, 'y': 5},
        'second': {'x': 14, 'y': 5}, bards[0].id: {'x': 3, 'y': 5}, bards[1].id: {'x': 4, 'y': 5}}
    combat.turn_order = [*combat.turn_order, *[{'character_id': bard.id, 'is_player': True} for bard in bards]]
    body['target_ids'] = []
    await db_session.commit()
    return session, caster, combat, headers, body, bards


@pytest.mark.parametrize('rolls,base_die', [((5, 2), 3), ((2, 5), 3), ((4, 4), 3), ((5, 2), 1)])
async def test_axis_object_only_shared_words_use_each_bard_once_and_max(client, db_session,
        object_bards, combat_server_dice, rolls, base_die):
    from services.gameplay_domain import read_gameplay_state
    session, caster, combat, headers, body, bards = object_bards
    raw = base_die * 3
    combat_server_dice(d20=[1], damage=[base_die])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    assert not first.json()['pending_concentration'] and first.json()['damage'] == 0
    answers = []
    for index, bard in enumerate(bards):
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][bard.id]['pending_attack_reaction']
        assert prompt['trigger'] == 'area_shared_damage' and prompt['attacker_id'] == caster.id
        assert 'events' not in prompt and 'incoming_damage' not in prompt and 'area_shared_origin' not in prompt
        assert [option['type'] for option in prompt['options']] == ['cutting_words_damage']
        if index == 0:
            import json, os
            from pathlib import Path
            if os.environ.get('AREA_PROMPT_EVIDENCE'):
                Path(os.environ['AREA_PROMPT_EVIDENCE']).write_bytes(json.dumps(prompt, ensure_ascii=False, indent=2).encode('utf-8'))
        await db_session.refresh(session)
        assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 18
        combat_server_dice(d20=[20], damage=[rolls[index]])
        request = {'character_id': bard.id, 'combat_id': combat.id, 'target_id': caster.id,
            'reaction_type': 'cutting_words_damage', 'pending_reaction_id': prompt['pending_reaction_id']}
        answer = await client.post(url + '/reaction', headers=headers, json=request)
        assert answer.status_code == 200, answer.text
        effect = answer.json()['reaction_effect']
        assert effect['cutting_words']['roll'] == rolls[index]
        assert effect['damage_roll_after'] == max(0, raw - max(rolls[:index+1]))
        answers.append((request, answer.json()))
    done = answers[-1][1]
    assert not done['pending_save'] and done['target_results'] == []
    assert done['object_results'][0]['damage'] == max(0, raw - max(rolls))
    assert done['object_results'][0]['hp_current'] == 18 - max(0, raw - max(rolls))
    for request, _ in answers:
        replay = await client.post(url + '/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    parent = await client.post(url + '/spell', headers=headers, json=body)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    await db_session.refresh(session)
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 18 - max(0, raw - max(rolls)) and len(profile.applications) == 1
    await db_session.refresh(caster)
    assert caster.spell_slots == {'2nd': 2, '3rd': 1}
    for bard in bards:
        await db_session.refresh(bard)
        assert bard.hp_current == 40 and bard.class_resources['bardic_inspiration_remaining'] == 1
    await assert_persisted_shared_words(client, db_session, session, headers, bards, rolls, raw,
        f'a-cw-log-ordinary-{rolls[0]}-{rolls[1]}-{base_die}')


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_axis_shared_words_failure_preserves_original_cost_and_world_transaction(
        client, db_session, object_bards, combat_server_dice, monkeypatch, fault_stage):
    from services import combat_area_cutting_words_service as words
    from services.gameplay_domain import read_gameplay_state
    session, caster, combat, headers, body, bards = object_bards
    bards[1].class_resources = {}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bards[0].id]['pending_attack_reaction']
    request = {'character_id': bards[0].id, 'combat_id': combat.id,
        'reaction_type': 'cutting_words_damage', 'pending_reaction_id': prompt['pending_reaction_id']}
    # The child shares the existing command transaction. Fail its final flush,
    # after all HP/world/receipt changes have been prepared.
    from services import state_revision_service as revisions
    real_commit = revisions.commit_revisioned
    async def fail_commit(db, session, **kwargs):
        if fault_stage == 'after_commit':
            await real_commit(db, session, **kwargs)
        raise RuntimeError('area shared final commit fault')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail_commit)
    combat_server_dice(d20=[20], damage=[5])
    with pytest.raises(RuntimeError, match='area shared final commit fault'):
        await client.post(url+'/reaction', headers=headers, json=request)
    monkeypatch.setattr(revisions, 'commit_revisioned', real_commit)
    await db_session.refresh(caster)
    await db_session.refresh(bards[0])
    await db_session.refresh(session)
    assert caster.spell_slots['2nd'] == 2
    if fault_stage == 'before_commit':
        assert bards[0].class_resources['bardic_inspiration_remaining'] == 2
        assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 18
    result = await client.post(url+'/reaction', headers=headers, json=request)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(bards[0])
    await db_session.refresh(session)
    assert bards[0].class_resources['bardic_inspiration_remaining'] == 1
    profile = read_gameplay_state(session).world.entities['crate'].object_combat
    assert profile.hp_current == 14 and len(profile.applications) == 1
    await assert_persisted_shared_words(client, db_session, session, headers, bards[:1], [5], 9,
        f'a-cw-log-transaction-{fault_stage}')


async def test_axis_ai_shared_words_finishes_original_ai_parent_and_receipts(
        client, db_session, object_bards, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    from services.gameplay_domain import read_gameplay_state
    from services.combat_death_save_service import turn_token
    session, caster, combat, headers, _, bards = object_bards
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=['碎裂术'], spell_slots={'2nd': 2}, equipment={'gear': ['Component Pouch']},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 1, 'y': 5}, caster.id: {'x': 12, 'y': 5}}
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0], *combat.turn_order[2:]]
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '碎裂术', 'spell_level': 2,
        'target_id': caster.id, 'aoe_center': '7_5', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    first = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json().get('pending_defense'), first.text
    requests = []
    for bard in bards:
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
        request = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
            'pending_reaction_id': prompt['pending_reaction_id']}
        response = await client.post(url+'/reaction', headers=headers, json=request)
        assert response.status_code == 200, response.text
        requests.append(request)
    assert not response.json()['pending_save']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and session.game_state['enemies'][0]['spell_slots']['2nd'] == 1
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 12
    frozen = deepcopy((session.game_state, combat.turn_states, session.combat_revision))
    for route, request in [('/ai-turn', command), *[('/reaction', r) for r in requests]]:
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert frozen == (session.game_state, combat.turn_states, session.combat_revision)
    assert decision.await_count == 1
    await assert_persisted_shared_words(client, db_session, session, headers, bards, [3, 3], 9,
        'a-cw-log-ai')


async def test_axis_ready_shared_words_keeps_original_move_and_no_false_bard_injury(
        client, db_session, object_bards, combat_server_dice, combat_turn_intent):
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.gameplay_domain import read_gameplay_state
    session, caster, combat, headers, _, bards = object_bards
    bard, mover = bards
    mover.class_resources = {}
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 12, 'y': 5},
        'target': {'x': 15, 'y': 5}, 'second': {'x': 17, 'y': 5}}
    combat.turn_order = [combat.turn_order[0], {'character_id': mover.id, 'is_player': True},
        *[r for r in combat.turn_order[1:] if r['character_id'] != mover.id]]
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '碎裂术', 'spell_level': 2, 'aoe_center': '7_5',
        'expected_turn_token': f'1:0:{caster.id}', 'request_id': str(uuid4())}
    prepared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert prepared.status_code == 200, prepared.text
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    combat_server_dice(d20=[20], damage=[3])
    movement = {'entity_id': mover.id, 'to_x': 11, 'to_y': 5, **await combat_turn_intent(session.id)}
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'area_shared_damage'
    answer = {'character_id': bard.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_movement'), final.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome = parent.json()['ready_action_results'][0]
    assert outcome['target_results'] == [] and outcome['target_state'] is None
    assert outcome['dice_detail']['object_results'][0]['damage'] == 6
    await db_session.refresh(caster)
    await db_session.refresh(bard)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert caster.spell_slots['2nd'] == 2 and bard.class_resources['bardic_inspiration_remaining'] == 1
    assert bard.hp_current == 40 and read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 12
    assert combat.entity_positions[mover.id] == {'x': 11, 'y': 5}
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    assert not (await client.get(url, headers=headers)).json()['reaction_pending']
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    await assert_persisted_shared_words(client, db_session, session, headers, [bard], [3], 9,
        'a-cw-log-ready')


async def test_axis_declined_shared_words_cannot_reappear_at_absorb_and_current_control_still_applies(
        client, db_session, object_bards, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.gameplay_domain import read_gameplay_state
    session, caster, combat, headers, body, bards = object_bards
    bard, outside = bards
    bard.known_spells = ['Absorb Elements']
    bard.spell_slots = {'1st': 2}
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 6, 'y': 5}}
    guest = User(id=str(uuid4()), username='area-guest-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    from services.character_control_service import set_character_control
    for actor in bards:
        actor.is_player = False
        set_character_control(session, actor, user_id=caster.user_id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    await db_session.commit()
    from services.room_group_service import ensure_multiplayer_state
    await ensure_multiplayer_state(db_session, session.id)
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
    declined = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.get(url, headers=guest_headers)).status_code == 200
    assert (await client.post(url+'/reaction', headers=guest_headers, json=declined)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers, json=declined)).status_code == 200
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][outside.id]['pending_attack_reaction']
    combat_server_dice(d20=[20], damage=[5])
    outside_request = {'character_id': outside.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
        'pending_reaction_id': prompt['pending_reaction_id']}
    reduced = await client.post(url+'/reaction', headers=headers, json=outside_request)
    assert reduced.status_code == 200 and reduced.json()['pending_defense'], reduced.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][bard.id]['pending_attack_reaction']
    assert 'area_shared_cutting_words_complete' not in str(snapshot)
    assert prompt['trigger'] == 'incoming_attack' and prompt['resolution_stage'] == 'before_damage'
    assert [o['type'] for o in prompt['options']] == ['absorb_elements']
    await db_session.refresh(bard)
    await db_session.refresh(session)
    assert bard.hp_current == 40 and read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 18
    request = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=request)).status_code == 409
    request['reaction_type'] = 'absorb_elements'
    finished = await client.post(url+'/reaction', headers=headers, json=request)
    assert finished.status_code == 200 and not finished.json()['pending_save'], finished.text
    assert [r['damage'] for r in finished.json()['target_results']] == [2]
    await db_session.refresh(bard)
    await db_session.refresh(session)
    assert bard.hp_current == 38 and bard.class_resources['bardic_inspiration_remaining'] == 2
    assert bard.spell_slots['1st'] == 1
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 14
    assert (await client.post(url+'/reaction', headers=guest_headers, json=declined)).status_code == 403
    assert not (await client.post(url+'/reaction', headers=headers, json=declined)).json()['pending_save']
    await assert_persisted_shared_words(client, db_session, session, headers, [bard, outside], [0, 5], 9,
        'a-cw-log-decline')


async def test_axis_enemy_ready_shared_words_resumes_original_mover_not_bard(
        client, db_session, object_bards, combat_server_dice):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.combat_death_save_service import turn_token
    from services.gameplay_domain import read_gameplay_state
    from services.spell_service import spell_service
    session, caster, combat, headers, _, bards = object_bards
    bard, mover = bards
    mover.class_resources = {}
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['碎裂术'], 'spell_slots': {'2nd': 1},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15},
        'concentration': build_ready_spell_concentration_name('碎裂术')}
    ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'],
        target_id=mover.id, target_name=mover.name, spell_name='碎裂术', spell_level=2,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='2nd', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_center='7_5',
        area_cast_snapshot=capture_area_cast(enemy, spell_service.get('碎裂术'), 2, enemy['derived']))
    session.game_state = {**session.game_state, 'enemies': [enemy, session.game_state['enemies'][1]]}
    combat.turn_order = [{'character_id': 'target', 'is_enemy': True},
        {'character_id': mover.id, 'is_player': True}, {'character_id': caster.id, 'is_player': True},
        {'character_id': bard.id, 'is_player': True}, {'character_id': 'second', 'is_enemy': True}]
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {'target': {'x': 1, 'y': 5}, caster.id: {'x': 14, 'y': 5},
        bard.id: {'x': 3, 'y': 5}, mover.id: {'x': 12, 'y': 5}, 'second': {'x': 17, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[3])
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'combat_id': combat.id, 'to_x': 11, 'to_y': 5,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    first = await client.post(url+'/move', headers=headers, json=movement)
    assert first.status_code == 200 and first.json().get('pending_movement'), first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
    assert prompt['movement_owner_id'] == mover.id and prompt['attacker_id'] == 'target'
    answer = {'character_id': bard.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome = parent.json()['ready_action_results'][0]
    assert outcome['target_results'] == [] and outcome['target_state'] is None
    assert outcome['target_id'] is None and outcome['target_name'] is None
    assert outcome['dice_detail']['object_results'][0]['damage'] == 6
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert read_gameplay_state(session).world.entities['crate'].object_combat.hp_current == 12
    assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 1}
    assert combat.entity_positions[mover.id] == {'x': 11, 'y': 5}
    assert not combat.turn_states['target'].get('pending_ready_spell_hit')
    assert not (await client.get(url, headers=headers)).json()['reaction_pending']
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    await assert_persisted_shared_words(client, db_session, session, headers, [bard], [3], 9,
        'a-cw-log-enemy-ready')

