"""Public completed receipts used to clear the browser's saved spell command."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.integration.test_p3_chromatic_orb import orb_battle  # noqa: F401
from tests.integration.test_p3_ray_sickness import human_save_battle, cast

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('route', ['sickness_decline', 'orb_absorb'])
async def test_completed_single_receipt_and_get_allow_end_turn_without_recasting(
        client, db_session, orb_battle, combat_server_dice, combat_turn_intent, monkeypatch, route):
    session, caster, combat, headers, body, ward = orb_battle
    if route == 'sickness_decline':
        await human_save_battle(db_session, orb_battle)
    else:
        ward.known_spells = ['Shield', 'Absorb Elements']
        body.update(target_ids=[ward.id], spell_damage_type='cold')
        await db_session.commit()
    combat_server_dice(d20=[12, 1], damage=[3])
    from services import dnd_dice
    dice = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', dice)
    if route == 'sickness_decline':
        url, endpoint, original, waiting = await cast(client, orb_battle, target_id=ward.id)
        assert waiting.json()['pending_save']
        public = (await client.get(url, headers=headers)).json()
        pending = public['turn_states'][ward.id]['pending_indomitable']
        answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'pending_reaction_id': pending['pending_reaction_id']}
    else:
        url, original, waiting = await start(client, orb_battle)
        endpoint = url + '/spell-confirm'
        assert waiting['pending_defense']
        public = (await client.get(url, headers=headers)).json()
        first = choice(ward, combat, public['turn_states'][ward.id]['pending_attack_reaction'], 'decline')
        intermediate = await client.post(url+'/reaction', headers=headers, json=first)
        assert intermediate.status_code == 200 and intermediate.json()['pending_defense'], intermediate.text
        public = (await client.get(url, headers=headers)).json()
        answer = choice(ward, combat, public['turn_states'][ward.id]['pending_attack_reaction'], 'absorb_elements')
    completed = await client.post(url+'/reaction', headers=headers, json=answer)
    assert completed.status_code == 200, completed.text
    final = completed.json()
    expected_damage = 6 if route == 'sickness_decline' else 4
    assert final['damage'] == expected_damage and final['log_id']
    assert final['pending_spell_id'] == original['pending_spell_id']
    assert final['caster_state']['entity_id'] == caster.id and final['combat_id'] == combat.id
    assert not any(value for name, value in final.items() if name.startswith('pending_') and not name.endswith('_id'))
    assert not final.get('reaction_prompt')
    public = (await client.get(url, headers=headers)).json()
    assert public['reaction_pending'] is False
    assert not any(value for state in public['turn_states'].values() for name, value in state.items()
        if name.startswith('pending_'))
    for row in (session, caster, ward, combat):
        await db_session.refresh(row)
    before = deepcopy((session.combat_revision, caster.spell_slots, ward.spell_slots,
        caster.hp_current, ward.hp_current, combat.turn_states))
    rolled = dice.call_count
    assert ward.hp_current == 100 - expected_damage
    recovered = await client.post(endpoint, headers=headers, json=original)
    assert recovered.status_code == 200 and recovered.json()['log_id'] == final['log_id'], recovered.text
    assert recovered.json()['damage'] == expected_damage
    for row in (session, caster, ward, combat):
        await db_session.refresh(row)
    assert before == (session.combat_revision, caster.spell_slots, ward.spell_slots,
        caster.hp_current, ward.hp_current, combat.turn_states)
    assert dice.call_count == rolled
    advanced = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
