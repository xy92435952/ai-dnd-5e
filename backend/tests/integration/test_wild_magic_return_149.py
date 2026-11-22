"""Native ordinary spell -> Wild Fireball -> Banishment arrival parent audit.

The only geometry substitution is an explicit pending policy selector. The
existing Banishment is a trusted saved fixture, not a claim about its casting UI.
"""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_banishment_service import begin_banishment
from tests.integration.test_wild_magic_continuation_149 import (
    explicit_wild_battle, burning_battle, spell_battle, shield_battle,  # noqa: F401
)
from tests.integration.test_burning_hands_147_acceptance import dice_spy, refresh
from tests.integration.test_fireball_149_acceptance import assert_public, dictionaries

pytestmark = pytest.mark.integration
PRIVATE_RETURN = {'wild_magic_parent', 'wild_magic_cast_state',
    '_banishment_return_command', 'area_pending', 'area_origin',
    'return_event_id', 'pending_movement_continuation'}


def public(value):
    assert_public(value)
    for row in dictionaries(value):
        assert not PRIVATE_RETURN.intersection(row), PRIVATE_RETURN.intersection(row)


async def test_finished_mother_and_child_resume_after_real_banishment_arrival_choice(
        client, db_session, explicit_wild_battle, combat_attack_intent, monkeypatch):
    from services import dnd_dice, dnd_wild_magic

    session, caster, combat, headers, ward = explicit_wild_battle
    passenger = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        name='C149 Wild return passenger', race='Human', char_class='Fighter', level=13,
        is_player=False, hp_current=60,
        ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10),
        derived={'hp_max': 60, 'ac': 10}, proficient_saves=['int', 'wis'],
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, passenger.id]}
    set_character_control(session, passenger, user_id=caster.user_id)
    combat.turn_order = [*combat.turn_order,
        {'character_id': passenger.id, 'is_enemy': False, 'initiative': 1}]
    combat.entity_positions = {**combat.entity_positions, passenger.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '11_8': {
        'type': 'hazard', 'label': 'C149 return fire jet', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 15, 'save_ability': 'dex', 'half_on_save': True}}
    ward.class_resources = {'indomitable_remaining': 0}
    ward.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=ward.id,
        target_ids=[passenger.id], spell_level=4, cast_id='c149-existing-banishment')
    await db_session.commit()

    # One parent shared d4, one surge-table roll, three child DEX saves,
    # the Banishment caster's CON, then the arrival's DEX. No spell engine mocked.
    monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high:
        {4: 2, 6: 3, 20: 1, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1: 3}[high])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    body = await combat_attack_intent(session.id, {'caster_id': caster.id,
        'spell_name': '魔法飞弹', 'spell_level': 1, 'target_ids': ['target'] * 3})
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    public(prepared.json())
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('return_spell'), waiting.text
    public(waiting.json())
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == passenger.id
    await refresh(db_session, session, caster, ward, passenger, combat)
    assert (caster.hp_current, ward.hp_current, passenger.hp_current) == (76, 76, 60)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 67, 'outside': 100}
    assert ward.concentration is None
    assert combat.entity_positions[passenger.id] == {'x': 11, 'y': 8}
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert not caster.class_resources['tides_of_chaos_used']
    held = combat.turn_states[caster.id]['pending_spell']
    assert held['wild_magic_parent']['pending']['spell_name'] == '魔法飞弹'
    assert held['wild_magic_parent']['application']['result_damage'] == 9
    assert held['area_sequence']['phase'] == 'aftermath'
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 4)) == 1
    assert calls.count((0, len(dnd_wild_magic.WILD_MAGIC_TABLE) - 1)) == 1
    # Arrival damage is already rolled alongside its saved DEX, before choice.
    assert calls.count((1, 20)) == 5 and calls.count((1, 6)) == 9
    count = rolls.call_count
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, ward.hp_current, passenger.hp_current))
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == waiting.json(), replay.text
    public(replay.json())
    for path in (url, f'/game/sessions/{session.id}'):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        public(response.json())
    await refresh(db_session, session, caster, ward, passenger, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, ward.hp_current, passenger.hp_current)
    assert rolls.call_count == count

    answer = {'character_id': passenger.id, 'combat_id': combat.id,
        'reaction_type': 'indomitable', 'pending_reaction_id': prompt['pending_reaction_id']}
    monkeypatch.setattr(dnd_dice.random, 'randint', lambda low, high: {20: 20, 6: 3}[high])
    resumed_rolls = dice_spy(monkeypatch)
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200, final.text
    public(final.json())
    assert not final.json().get('pending_save') and not final.json().get('reaction_prompt')
    original = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert original.status_code == 200, original.text
    public(original.json())
    result = original.json()
    # The confirmation envelope names its spell in narration, not a top-level
    # spell_name field; the original private mother identity was checked above.
    assert result['damage'] == 9 and '魔法飞弹' in result['narration']
    assert result['target_new_hp'] == 67 and result['target_state']['new_hp'] == 67
    child = result['dice_detail']['wild_magic_fireball']
    assert child['spell_name'] == '火球术' and child['spell_level'] == 3 and child['damage'] == 72
    assert {row['target_id']: row['damage'] for row in child['target_results']} == {
        caster.id: 24, ward.id: 24, 'target': 24}
    assert child['dice']['area_center'] == {'x': 4, 'y': 5}
    await refresh(db_session, session, caster, ward, passenger, combat)
    assert (caster.hp_current, ward.hp_current, passenger.hp_current) == (76, 76, 59)
    assert passenger.class_resources['indomitable_remaining'] == 1
    assert caster.spell_slots == {'1st': 2, '3rd': 1}
    assert not caster.class_resources['tides_of_chaos_used']
    assert all(not state.get(key) for state in combat.turn_states.values()
        for key in ('pending_spell', 'pending_spell_hit', 'pending_indomitable',
            'pending_movement_continuation'))
    assert not combat.grid_data.get('_banishment_return_command')
    assert [call.args for call in resumed_rolls.call_args_list] == [(1, 20)]
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, ward.hp_current,
        passenger.hp_current, passenger.class_resources))
    count = resumed_rolls.call_count
    for route, payload, expected in (('/spell-confirm', command, result),
            ('/reaction', answer, final.json())):
        response = await client.post(url+route, headers=headers, json=payload)
        assert response.status_code == 200 and response.json() == expected, response.text
        public(response.json())
    for path in (url, f'/game/sessions/{session.id}'):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        public(response.json())
    await refresh(db_session, session, caster, ward, passenger, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, ward.hp_current,
        passenger.hp_current, passenger.class_resources)
    assert resumed_rolls.call_count == count
