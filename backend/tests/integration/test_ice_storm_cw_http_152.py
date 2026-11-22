"""Native saved-policy CW recovery and approved-default cross-type overflow."""
from copy import deepcopy
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, GameLog
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, assert_public  # noqa: F401

pytestmark = pytest.mark.integration


def capture(order, name, value):
    folder = os.environ.get('A152_CW_HTTP_ARTIFACT_DIR')
    if folder:
        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        with (path / f'a-{order}-{name}.json').open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')


async def state(db, session, combat, actors):
    await refresh(db, session, combat, *actors)
    logs = list((await db.execute(select(GameLog).where(GameLog.session_id == session.id)
        .order_by(GameLog.id))).scalars())
    return deepcopy({'game_state': session.game_state, 'combat_revision': session.combat_revision,
        'session_revision': session.session_revision, 'turn_states': combat.turn_states,
        'actors': {actor.id: {'hp': actor.hp_current, 'slots': actor.spell_slots,
            'resources': actor.class_resources, 'concentration': actor.concentration} for actor in actors},
        'logs': [{'id': log.id, 'content': log.content, 'dice_result': log.dice_result} for log in logs]})


@pytest.fixture
async def two_bards(db_session, ice_battle):
    session, caster, combat, headers, body, ward = ice_battle
    ward.derived = {**ward.derived, 'resistances': ['cold']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['cold']
    session.game_state = {**session.game_state, 'enemies': enemies}
    bards = []
    for index in range(2):
        bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
            is_player=True, name=f'Outside CW bard {index}', char_class='Bard', subclass='Lore',
            level=5, race='Human', hp_current=40, ability_scores=deepcopy(caster.ability_scores),
            derived={**calc_derived('Bard', 5, caster.ability_scores), 'hp_max': 40},
            equipment={}, class_resources={'bardic_inspiration_remaining': 2},
            conditions=[], condition_durations={})
        db_session.add(bard)
        bards.append(bard)
        set_character_control(session, bard, user_id=caster.user_id)
    session.game_state = {**session.game_state,
        'companion_ids': [ward.id, *[bard.id for bard in bards]]}
    combat.entity_positions = {**combat.entity_positions,
        bards[0].id: {'x': 5, 'y': 4}, bards[1].id: {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order, *[{'character_id': bard.id,
        'initiative': 5-index, 'is_enemy': False} for index, bard in enumerate(bards)]]
    await db_session.commit()
    return session, caster, combat, headers, body, ward, bards


@pytest.mark.parametrize('order,ward_damage,enemy_damage,bludgeoning_die', [
    pytest.param('bludgeoning', 5, 10, 4, id='bludgeoning-5-10'),
    pytest.param('cold', 6, 12, 4, id='cold-6-12'),
    pytest.param(None, 2, 5, 1, id='production-default-overflow'),
])
async def test_two_bards_original_shared_types_and_all_receipts_survive_cw_pause(
        client, db_session, two_bards, combat_server_dice, monkeypatch,
        order, ward_damage, enemy_damage, bludgeoning_die):
    from services import combat_ice_storm_rules
    session, caster, combat, headers, body, ward, bards = two_bards
    if order is None:
        assert combat_ice_storm_rules.ICE_STORM_CUTTING_WORDS_ORDER == 'bludgeoning'
        order = combat_ice_storm_rules.ICE_STORM_CUTTING_WORDS_ORDER
    else:
        monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER', order)
    raw_bludgeoning = 2 * bludgeoning_die
    raw_damage = raw_bludgeoning + 12
    actors = [caster, ward, *bards]
    combat_server_dice(d20=[20, 1], damage=[bludgeoning_die, bludgeoning_die, 3, 3, 3, 3, 4, 2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    capture(order, 'prepare', {'request': body, 'status': prepared.status_code, 'response': prepared.json()})
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    capture(order, 'waiting', {'request': command, 'status': waiting.status_code, 'response': waiting.json()})
    assert waiting.status_code == 200 and waiting.json()['pending_defense'], waiting.text
    assert waiting.json()['damage'] == 0 and not waiting.json()['pending_concentration']
    assert_public(waiting.json())
    before = await state(db_session, session, combat, actors)
    original = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    sequence = original['area_sequence']
    assert sequence['phase'] == 'defenses' and sequence['cutting_words_damage_order'] == order
    assert sequence['shared_damage']['raw'] == raw_damage
    original_dice = deepcopy(sequence['shared_damage']['dice'])
    assert [(part['damage_type'], part['damage']) for part in original_dice['damage_components']] == [
        ('bludgeoning', raw_bludgeoning), ('cold', 12)]
    capture(order, 'saved-private-before-cw', original)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    assert rolls.call_count == 8
    pending_replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert pending_replay.status_code == 200 and pending_replay.json() == waiting.json(), pending_replay.text
    assert await state(db_session, session, combat, actors) == before and rolls.call_count == 8
    responses, requests = [], []
    for index, bard in enumerate(bards):
        public = await client.get(url, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
        prompt = public.json()['turn_states'][bard.id]['pending_attack_reaction']
        capture(order, f'cw-{index}-snapshot', public.json())
        assert prompt['trigger'] == 'area_shared_damage' and prompt['attacker_id'] == caster.id
        assert [item['type'] for item in prompt['options']] == ['cutting_words_damage']
        request = {'character_id': bard.id, 'combat_id': combat.id, 'target_id': caster.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'cutting_words_damage'}
        answer = await client.post(url+'/reaction', headers=headers, json=request)
        capture(order, f'cw-{index}-answer', {'request': request, 'status': answer.status_code, 'response': answer.json()})
        assert answer.status_code == 200, answer.text
        assert_public(answer.json())
        effect = answer.json()['reaction_effect']
        assert effect['cutting_words']['roll'] == [4, 2][index]
        assert effect['damage_roll_after'] == raw_damage-4 and effect['damage_prevented'] == [4, 0][index]
        requests.append(request)
        responses.append(answer.json())
        await refresh(db_session, session, combat, *actors)
        assert bard.class_resources['bardic_inspiration_remaining'] == 1
        assert combat.turn_states[bard.id]['reaction_used']
        if index == 0:
            assert answer.json()['pending_defense']
            assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 100
            private = combat.turn_states[caster.id]['pending_spell']
            assert private['area_sequence']['shared_damage']['dice'] == original_dice
            assert private['area_sequence']['shared_damage']['reduction'] == 4
            capture(order, 'saved-private-between-bards', private)
            # Resume uses the original per-cast candidate, not a later process selection.
            monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER',
                'cold' if order == 'bludgeoning' else 'bludgeoning')
    final = responses[-1]
    assert not final['pending_defense'] and not final['pending_save']
    rows = {row['target_id']: row for row in final['target_results']}
    assert {identity: row['damage'] for identity, row in rows.items()} == {
        ward.id: ward_damage, 'target': enemy_damage}
    assert rows[ward.id]['save']['d20'] == 20 and rows['target']['save']['d20'] == 1
    assert all(row['save']['dc'] == 16 for row in rows.values())
    if bludgeoning_die == 1:
        # The saved four-point reduction consumes both bludgeoning points,
        # then two cold points. Save and resistance are applied afterwards.
        # The existing public typed-damage projection omits zero components;
        # original bludgeoning dice remain in the saved shared roll below.
        assert [(part['damage_type'], part['damage']) for part in rows['target']['damage_components']] == [('cold', 5)]
        assert [(part['damage_type'], part['damage']) for part in rows[ward.id]['damage_components']] == [('cold', 2)]
    assert ward.hp_current == 100-ward_damage and session.game_state['enemies'][0]['hp_current'] == 100-enemy_damage
    assert caster.spell_slots == {'4th': 1, '5th': 1} and caster.equipment == {'gear': ['Dust', 'Water']}
    assert all(bard.hp_current == 40 and bard.class_resources['bardic_inspiration_remaining'] == 1 for bard in bards)
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 2 and calls.count((1, 8)) == 4 and calls.count((1, 6)) == 4 and len(calls) == 10
    logs = list((await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars())
    completed = [log for log in logs if (log.dice_result or {}).get('dice', {}).get('cutting_words_choices')]
    assert len(completed) == 1
    stored = completed[0].dice_result['dice']
    assert stored['base_roll'] == original_dice['base_roll']
    assert stored['damage_components'] == original_dice['damage_components']
    assert stored['shared_damage_reduction'] == 4 and stored['cutting_words_aggregation'] == 'max'
    choices = stored['cutting_words_choices']
    assert [(row['reactor_id'], row['roll'], row['uses_remaining'], row['reaction_spent']) for row in choices] == [
        (bards[0].id, 4, 1, True), (bards[1].id, 2, 1, True)]
    public_session = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public_session.status_code == 200, public_session.text
    assert_public(public_session.json())
    public_log = next(log for log in public_session.json()['logs'] if log['id'] == completed[0].id)
    assert public_log['dice_result']['dice'] == stored
    capture(order, 'completed-public-log', public_log)
    frozen = await state(db_session, session, combat, actors)
    completed_receipts = []
    for request in requests:
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_defense'] and not replay.json()['pending_save'], replay.text
        assert_public(replay.json())
        assert {row['target_id']: row['damage'] for row in replay.json()['target_results']} == {
            ward.id: ward_damage, 'target': enemy_damage}
        repeat = await client.post(url+'/reaction', headers=headers, json=request)
        assert repeat.status_code == 200 and repeat.json() == replay.json(), repeat.text
        completed_receipts.append({'request': request, 'response': replay.json()})
    parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert parent.status_code == 200 and not parent.json()['pending_defense'], parent.text
    repeated_parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert repeated_parent.status_code == 200 and repeated_parent.json() == parent.json(), repeated_parent.text
    completed_receipts.append({'request': command, 'response': parent.json()})
    capture(order, 'completed-receipts', completed_receipts)
    current = await client.get(url, headers=headers)
    assert current.status_code == 200 and not current.json()['reaction_pending'], current.text
    assert_public(current.json())
    capture(order, 'final-combat', current.json())
    assert await state(db_session, session, combat, actors) == frozen
    assert calls == [call.args for call in rolls.call_args_list]
