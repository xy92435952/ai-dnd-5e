"""Capture native ordinary Wild results for end-to-end frontend consumption."""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from tests.integration.test_wild_magic_continuation_149 import (
    explicit_wild_battle, burning_battle, spell_battle, shield_battle,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, refresh

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('outcome', ['completed', 'countered', 'not_cast', 'solo'])
async def test_native_ordinary_wild_parent_and_extra_target_public_envelopes(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch, outcome):
    session, caster, combat, headers, ward = explicit_wild_battle
    if outcome == 'countered':
        ward.known_spells = ward.prepared_spells = ['Counterspell']
        ward.spell_slots = {'3rd': 2}
    elif outcome == 'not_cast':
        caster.equipment = {}
    elif outcome == 'solo':
        combat.entity_positions = {caster.id: {'x': 4, 'y': 5}, ward.id: {'x': 4, 'y': 10},
            'target': {'x': 13, 'y': 5}, 'outside': {'x': 16, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    before = await client.get(url, headers=headers)
    assert before.status_code == 200, before.text
    rolls = dice_spy(monkeypatch)
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target', 'outside', 'outside']})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200, result.text
    if outcome == 'countered':
        assert result.json()['pending_save'], result.text
        current = (await client.get(url, headers=headers)).json()
        prompt = current['turn_states'][ward.id]['pending_spell_reaction']
        assert prompt['spell_name'] == '魔法飞弹'
        decline = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': prompt['pending_reaction_id']}
        result = await client.post(url+'/reaction', headers=headers, json=decline)
        assert result.status_code == 200 and result.json()['pending_save'], result.text
        current = (await client.get(url, headers=headers)).json()
        prompt = current['turn_states'][ward.id]['pending_spell_reaction']
        assert prompt['spell_name'] == '火球术'
        result = await client.post(url+'/reaction', headers=headers, json={
            'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'counterspell',
            'spell_slot_level': 3, 'pending_reaction_id': prompt['pending_reaction_id']})
        assert result.status_code == 200 and not result.json()['pending_save'], result.text
    final = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final.status_code == 200 and final.json()['damage'] == 9, final.text
    child = final.json()['wild_magic_surge']['fireball_result']
    assert final.json()['dice_detail']['wild_magic_fireball'] == child
    if outcome == 'completed':
        assert child['damage'] == 72
        assert {r['target_id'] for r in child['target_results']} == {caster.id, ward.id, 'target'}
    elif outcome == 'solo':
        assert child['damage'] == 24 and [r['target_id'] for r in child['target_results']] == [caster.id]
    else:
        assert child['status'] == outcome and child['damage'] == 0 and child['target_results'] == []
    await refresh(db_session, session, caster, ward, combat)
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert (caster.hp_current, ward.hp_current) == (
        (76, 76) if outcome == 'completed' else (76, 100) if outcome == 'solo' else (100, 100))
    assert {r['id']: r['hp_current'] for r in session.game_state['enemies']} == {
        'target': 73 if outcome == 'completed' else 97, 'outside': 94}
    assert [call.args for call in rolls.call_args_list].count((1, 4)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == (8 if outcome in {'completed', 'solo'} else 0)
    frozen = deepcopy((session.game_state, combat.turn_states, caster.hp_current, ward.hp_current, rolls.call_count))
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == final.json()
    after = await client.get(url, headers=headers)
    history = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert after.status_code == history.status_code == 200
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, combat.turn_states, caster.hp_current, ward.hp_current, rolls.call_count)
    capture = os.environ.get('B_WILD_CAPTURE_DIR')
    if capture:
        directory = Path(capture)/outcome
        directory.mkdir(parents=True, exist_ok=False)
        responses = {'before': before, 'prepared': prepared, 'resolution': result,
            'parent': final, 'after': after, 'session': history}
        files = {}
        for name, response in responses.items():
            path = directory/f'{name}.json'
            path.write_bytes(response.content)
            files[path.name] = sha256(response.content).hexdigest()
        (directory/'capture.json').write_text(json.dumps({'candidate_rule': 'radius_only',
            'caster_id': caster.id, 'ward_id': ward.id, 'command': body,
            'confirmation': command, 'dice_calls': [list(call.args) for call in rolls.call_args_list],
            'files_sha256': files}, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
