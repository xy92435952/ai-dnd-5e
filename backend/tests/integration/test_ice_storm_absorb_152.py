"""Conditional native mixed-damage protection; no mixed-CW policy is selected."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import select

from models import GameLog
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, assert_public  # noqa: F401
from tests.integration.test_ice_storm_cw_http_152 import state

pytestmark = pytest.mark.integration


def capture(name, value):
    directory = os.environ.get('A152_ABSORB_ARTIFACT_DIR')
    if directory:
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        with (path / (name + '.json')).open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')


async def post(client, url, headers, body, label):
    response = await client.post(url, headers=headers, json=body)
    capture(label, {'path': url, 'request': body, 'status': response.status_code,
                    'response': response.json()})
    assert response.status_code == 200, response.text
    assert_public(response.json())
    return response.json()


async def test_absorb_only_cold_then_paid_reaction_survives_concentration_and_exact_replay(
        client, db_session, ice_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = ice_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Eldritch Knight', 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores, 'Eldritch Knight'),
                    'hp_max': 100, 'speed': 30}
    ward.proficient_saves = ['str', 'con']
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 2}
    ward.concentration = 'Bless'
    ward.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 1, 20], damage=[4, 4, 3, 3, 3, 3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await post(client, url+'/spell-roll', headers, body, 'a-prepare')
    command = {'pending_spell_id': prepared['pending_spell_id']}
    waiting = await post(client, url+'/spell-confirm', headers, command, 'a-absorb-waiting')
    assert waiting['pending_defense'] and waiting['damage'] == 0
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    capture('a-absorb-snapshot', public.json())
    prompt = public.json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert [option['type'] for option in prompt['options']] == ['absorb_elements']
    await refresh(db_session, session, combat, caster, ward)
    original = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    raw = original['area_sequence']['shared_damage']
    assert raw['raw'] == 20
    assert [(part['damage_type'], part['damage']) for part in raw['dice']['damage_components']] == [
        ('bludgeoning', 8), ('cold', 12)]
    assert ward.hp_current == session.game_state['enemies'][0]['hp_current'] == 100
    assert caster.spell_slots == {'4th': 1, '5th': 1} and ward.spell_slots == {'1st': 2}
    capture('a-private-before-absorb', original)
    before = await state(db_session, session, combat, [caster, ward])
    assert await post(client, url+'/spell-confirm', headers, command, 'a-unpaid-choice-root-replay') == waiting
    assert await state(db_session, session, combat, [caster, ward]) == before
    assert rolls.call_count == 8

    absorb = {'character_id': ward.id, 'combat_id': combat.id, 'target_id': caster.id,
              'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'absorb_elements'}
    paid = await post(client, url+'/reaction', headers, absorb, 'a-paid-absorb-con-waiting')
    assert paid['pending_concentration'], paid
    assert paid['reaction_effect']['damage_type'] == 'cold'
    assert paid['reaction_effect']['damage_prevented'] == 3
    await refresh(db_session, session, combat, caster, ward)
    assert ward.hp_current == 93 and session.game_state['enemies'][0]['hp_current'] == 80
    assert ward.spell_slots == {'1st': 1} and combat.turn_states[ward.id]['reaction_used']
    assert ward.class_resources['absorb_elements']['damage_type'] == 'cold'
    saved = deepcopy(combat.turn_states[caster.id]['pending_spell'])
    assert saved['area_sequence']['phase'] == 'aftermath'
    assert saved['area_sequence']['shared_damage']['dice'] == raw['dice']
    capture('a-private-paid-con-waiting', saved)
    rows = {row['target_id']: row for row in paid['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {ward.id: 7, 'target': 20}
    parts = {part['damage_type']: part for part in rows[ward.id]['damage_components']}
    assert parts['bludgeoning']['damage'] == 4
    assert parts['cold']['damage_before_resistance'] == 6 and parts['cold']['damage'] == 3
    assert not parts['bludgeoning']['resistance_applied'] and parts['cold']['resistance_applied']
    assert rows[ward.id]['save']['d20'] == 20 and rows['target']['save']['d20'] == 1
    assert all(row['save']['dc'] == 16 for row in rows.values())
    frozen_paid = await state(db_session, session, combat, [caster, ward])
    assert await post(client, url+'/reaction', headers, absorb, 'a-paid-absorb-replay') == paid
    assert await state(db_session, session, combat, [caster, ward]) == frozen_paid
    assert rolls.call_count == 9

    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    capture('a-con-snapshot', public.json())
    con = public.json()['turn_states'][ward.id]['pending_indomitable']
    assert con['save_result']['ability'] == 'con' and con['save_result']['d20'] == 1
    reroll = {'character_id': ward.id, 'combat_id': combat.id,
              'pending_reaction_id': con['pending_reaction_id'], 'reaction_type': 'indomitable'}
    final = await post(client, url+'/reaction', headers, reroll, 'a-con-final')
    assert not final['pending_save'] and not final['pending_defense'] and not final['pending_concentration']
    await refresh(db_session, session, combat, caster, ward)
    assert ward.hp_current == 93 and session.game_state['enemies'][0]['hp_current'] == 80
    assert ward.concentration == 'Bless' and ward.class_resources['indomitable_remaining'] == 0
    assert caster.spell_slots == {'4th': 1, '5th': 1} and ward.spell_slots == {'1st': 1}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 4 and calls.count((1, 8)) == 2 and calls.count((1, 6)) == 4
    assert len(calls) == 10
    frozen = await state(db_session, session, combat, [caster, ward])
    for label, route, request in [('absorb', '/reaction', absorb), ('con', '/reaction', reroll),
                                  ('root', '/spell-confirm', command)]:
        receipt = await post(client, url+route, headers, request, 'a-final-'+label+'-receipt')
        assert not receipt['pending_save'] and not receipt['pending_defense']
        assert {row['target_id']: row['damage'] for row in receipt['target_results']} == {ward.id: 7, 'target': 20}
        assert await post(client, url+route, headers, request, 'a-final-'+label+'-repeat') == receipt
    logs = list((await db_session.execute(select(GameLog).where(GameLog.session_id == session.id))).scalars())
    completed = [log for log in logs if (log.dice_result or {}).get('dice', {}).get('base_roll') == raw['dice']['base_roll']]
    assert len(completed) == 1
    stored = completed[0].dice_result['dice']
    assert stored['damage_components'] == raw['dice']['damage_components']
    session_get = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert session_get.status_code == 200, session_get.text
    assert_public(session_get.json())
    log = next(row for row in session_get.json()['logs'] if row['id'] == completed[0].id)
    capture('a-persistent-public-log', log)
    assert log['dice_result']['dice'] == stored
    public = await client.get(url, headers=headers)
    assert public.status_code == 200 and not public.json()['reaction_pending'], public.text
    assert_public(public.json())
    capture('a-final-combat', public.json())
    assert await state(db_session, session, combat, [caster, ward]) == frozen
    assert [call.args for call in rolls.call_args_list] == calls
