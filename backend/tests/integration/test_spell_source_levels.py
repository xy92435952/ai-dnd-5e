"""Cast levels survive real confirmation, Ready release, reload and retries."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('ready', [False, True])
@pytest.mark.parametrize('spell_name,condition,concentration', [
    ('祝福', 'blessed', True), ('失明/耳聋', 'blinded', False)])
async def test_paid_condition_level_is_durable(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, ready, spell_name, condition, concentration):
    session, caster, combat, headers, body, ward = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Cleric', None, 9
    caster.derived = calc_derived('Cleric', 9, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = [spell_name]
    caster.spell_slots = {'4th': 2}
    ward.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[1])
    url = f'/game/combat/{session.id}'
    if ready:
        declared = await client.post(url + '/ready-action', headers=headers, json={
            'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
            'trigger': 'target_moves', 'spell_name': spell_name, 'spell_level': 4,
            'expected_turn_token': f'1:0:{caster.id}'})
        assert declared.status_code == 200, declared.text
        ended = await client.post(url + '/end-turn', headers=headers, json=await combat_turn_intent(session.id))
        assert ended.status_code == 200, ended.text
        request = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
            'expected_turn_token': f'1:1:{ward.id}', 'request_id': str(uuid4())}
        first = await post_with_ready_release(client, url, '/move', headers=headers, json=request)
        endpoint = '/move'
    else:
        body.update(spell_name=spell_name, spell_level=4, target_ids=[ward.id])
        proposal = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert proposal.status_code == 200, proposal.text
        request = {'pending_spell_id': proposal.json()['pending_spell_id']}
        endpoint = '/spell-confirm'
        first = await client.post(url + endpoint, headers=headers, json=request)
    assert first.status_code == 200, first.text
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    metadata = deepcopy(ward.condition_durations[condition])
    assert metadata['spell_level'] == 4 and metadata['source_id'] == caster.id
    assert caster.spell_slots == {'4th': 1}
    if concentration:
        assert ward.class_resources['condition_sources'][condition][0]['spell_level'] == 4
    again = await client.post(url + endpoint, headers=headers, json=request)
    assert again.status_code == 200, again.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entities'][ward.id]['condition_durations'][condition] == metadata
    await db_session.refresh(caster)
    assert caster.spell_slots == {'4th': 1}
