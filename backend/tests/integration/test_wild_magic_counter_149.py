"""Mother and Wild Fireball have independent Counterspell windows and one parent command."""
from copy import deepcopy

import pytest

from tests.integration.test_wild_magic_continuation_149 import (
    explicit_wild_battle, burning_battle, spell_battle, shield_battle,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, refresh

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('save_child', [False, True])
async def test_countering_only_wild_child_preserves_parent_and_all_counter_receipts(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch, save_child):
    from services.dnd_rules import calc_derived
    from services.gameplay_domain import read_gameplay_state
    session, caster, combat, headers, ward = explicit_wild_battle
    ward.char_class, ward.level = 'Wizard', 7
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.derived = {**calc_derived('Wizard', 7, ward.ability_scores), 'hp_max': 100}
    ward.spell_slots = {'3rd': 2}
    if save_child:
        caster.known_spells = ['魔法飞弹', 'Counterspell']
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    first = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text

    async def current(actor):
        return (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_spell_reaction']

    parent_prompt = await current(ward)
    assert parent_prompt['spell_name'] == '魔法飞弹'
    decline = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': parent_prompt['pending_reaction_id']}
    second = await client.post(url+'/reaction', headers=headers, json=decline)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    child_prompt = await current(ward)
    assert child_prompt['spell_name'] == '火球术' and child_prompt['spell_level'] == 3
    assert child_prompt['pending_reaction_id'] != parent_prompt['pending_reaction_id']
    await refresh(db_session, session, caster, ward, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 91
    assert caster.hp_current == ward.hp_current == 100
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 0
    counter = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'counterspell',
        'spell_slot_level': 3, 'pending_reaction_id': child_prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=counter)
    assert result.status_code == 200, result.text
    requests = [decline, counter]
    if save_child:
        assert result.json()['pending_save']
        nested = await current(caster)
        assert nested['spell_name'] == '反制法术'
        restore = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'counterspell',
            'spell_slot_level': 3, 'pending_reaction_id': nested['pending_reaction_id']}
        result = await client.post(url+'/reaction', headers=headers, json=restore)
        assert result.status_code == 200, result.text
        requests.append(restore)
    assert not result.json()['pending_save'], result.text
    await refresh(db_session, session, caster, ward, combat)
    assert caster.spell_slots == {'1st': 2, '3rd': 0 if save_child else 1}
    assert ward.spell_slots == {'3rd': 1}
    assert caster.hp_current == ward.hp_current == (76 if save_child else 100)
    assert session.game_state['enemies'][0]['hp_current'] == (67 if save_child else 91)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    final_parent = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final_parent.status_code == 200 and final_parent.json()['damage'] == 9, final_parent.text
    child = final_parent.json()['wild_magic_surge']['fireball_result']
    assert child['damage'] == (72 if save_child else 0)
    if not save_child:
        assert child['status'] == 'countered'
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 4)) == 1 and calls.count((1, 6)) == (8 if save_child else 0)
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, ward.spell_slots, calls))
    for request in requests:
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert replay.json()['damage'] == 9
        assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == replay.json()
    assert (await client.post(url+'/spell-confirm', headers=headers, json=command)).json() == final_parent.json()
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, ward.spell_slots, [call.args for call in rolls.call_args_list])
