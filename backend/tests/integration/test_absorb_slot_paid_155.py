"""Explicit Absorb Elements slots survive modern payment and saved parents."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.combat_incoming_attack_service import capture_incoming_hit
from services.combat_spell_damage_choice_service import choose_spell_damage_reaction
from services.gameplay_domain import read_gameplay_state
from tests.absorb_elements_helpers import prime_absorb_rider
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn  # noqa: F401
from tests.integration.test_defense_counterspell import defense_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt
from tests.integration.test_protection_style import protection_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('selected,available,expected', [(3, 1, 3), (3, 0, None), (None, 1, 1)])
def test_direct_spell_damage_choice_binds_explicit_slot_before_mutating(selected, available, expected):
    actor = SimpleNamespace(id='ward', name='Ward', char_class='Sorcerer', level=5,
        known_spells=['Absorb Elements'], prepared_spells=[], spell_slots={'1st': 3, '3rd': available},
        hp_current=50, conditions=[], condition_durations={}, class_resources={}, equipment={},
        derived={'hp_max': 50, 'ac': 14})
    combat = SimpleNamespace(id='battle', round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'attacker'}, {'character_id': actor.id}], turn_states={})
    incoming = capture_incoming_hit(actor, attacker_id='attacker', attacker_name='Attacker',
        attack_roll={'hit': True, 'attack_total': 18, 'target_ac': 14}, damage=12,
        damage_type='fire', is_ranged=True)
    state = {'pending_attack_reaction': deepcopy(incoming)}
    checkpoint = {'sentinel': 'original hit'}
    req = SimpleNamespace(reaction_type='absorb_elements', spell_slot_level=selected)
    before = deepcopy((actor.__dict__, state, checkpoint))
    if expected is None:
        with pytest.raises(HTTPException) as error:
            choose_spell_damage_reaction(character=actor, combat=combat, state=state,
                incoming=incoming, req=req, checkpoint=checkpoint)
        assert error.value.status_code == 409
        assert (actor.__dict__, state, checkpoint) == before
        return
    effect = choose_spell_damage_reaction(character=actor, combat=combat, state=state,
        incoming=incoming, req=req, checkpoint=checkpoint)
    assert effect['slot_level'] == expected and effect['damage_dice'] == f'{expected}d6'
    assert actor.spell_slots == ({'1st': 3, '3rd': 0} if expected == 3 else {'1st': 2, '3rd': 1})
    assert actor.hp_current == 50 and state['reaction_used']
    assert checkpoint['reaction_effect'] == effect


async def begin_weapon_absorption(client, db, battle, *, available=1):
    session, ward, combat, headers, decision, _ = battle
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 3, '3rd': available}
    await db.commit()
    first = await ai_turn(client, (session, ward, combat, headers, decision))
    assert first['reaction_prompt'], first
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'absorb_elements',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'target_id': 'enemy', 'spell_slot_level': 3}
    return f'/game/combat/{session.id}', answer


@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_weapon_absorb_paid_third_level_survives_counter_stack_and_replay(client, db_session,
        defense_battle, reply):
    session, ward, combat, headers, _, peer = defense_battle
    url, answer = await begin_weapon_absorption(client, db_session, defense_battle)
    waiting = await client.post(url + '/reaction', headers=headers, json=answer)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    for entity in (session, ward, combat):
        await db_session.refresh(entity)
    window = next(iter(read_gameplay_state(session).adjudication.instant_counter_windows.values()))
    assert window.cast_state['payment']['slot_level'] == 3
    assert window.cast_state['payment']['slot_used'] == '3rd'
    raw = window.pending_snapshot['events'][0]['damage']
    assert ward.spell_slots == {'1st': 3, '3rd': 0} and ward.hp_current == 30
    assert 'absorb_elements' not in ward.class_resources
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == waiting.json()
    # The defensive spell already paid. Later qualification cannot change its slot or charge again.
    ward.known_spells = ward.prepared_spells = []
    ward.conditions = ['silenced']
    await db_session.commit()
    saved = await prompt(client, session, peer, headers)
    counter = choice(peer, combat, saved, reply, spell_slot_level=4 if reply == 'counterspell' else None)
    result = await client.post(url + '/reaction', headers=headers, json=counter)
    assert result.status_code == 200, result.text
    done = result.json()
    assert not done['pending_counterspell']
    expected = raw // 2 if reply == 'counterspell' else raw
    assert done['reaction_effect']['incoming_attack']['damage'] == expected
    assert done['reaction_effect']['slot_level'] == 3
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3, '3rd': 0} and ward.hp_current == 30 - expected
    if reply == 'counterspell':
        assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    else:
        assert 'absorb_elements' not in ward.class_resources
    replay = await client.post(url + '/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and replay.json()['reaction_effect'] == done['reaction_effect']


async def test_weapon_absorb_unavailable_explicit_slot_preserves_waiting(client, db_session, defense_battle):
    session, ward, combat, headers, _, _ = defense_battle
    url, answer = await begin_weapon_absorption(client, db_session, defense_battle)
    await db_session.refresh(combat)
    before = deepcopy(combat.turn_states)
    ward.spell_slots = {'1st': 3, '3rd': 0}
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    for entity in (session, ward, combat):
        await db_session.refresh(entity)
    assert combat.turn_states == before
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 3, '3rd': 0}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert 'absorb_elements' not in ward.class_resources


async def test_cancelled_paid_weapon_absorb_keeps_selected_cost_without_effect(client, db_session, defense_battle):
    from services.long_casting_clock_service import leave_combat_clock
    session, ward, combat, headers, _, _ = defense_battle
    url, answer = await begin_weapon_absorption(client, db_session, defense_battle)
    waiting = await client.post(url + '/reaction', headers=headers, json=answer)
    assert waiting.status_code == 200 and waiting.json()['pending_counterspell'], waiting.text
    for entity in (session, ward, combat):
        await db_session.refresh(entity)
    await leave_combat_clock(db_session, session, combat)
    session.combat_active = False
    await db_session.commit()
    cancelled = await client.post(url + '/reaction', headers=headers, json=answer)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['reaction_effect']['cancelled'] and cancelled.json()['combat_over']
    await db_session.refresh(ward)
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 3, '3rd': 0}
    assert 'absorb_elements' not in ward.class_resources


@pytest.mark.parametrize('slot_available', [True, False])
async def test_active_weapon_damage_absorb_uses_selected_slot_or_retains_saved_hit(client, db_session,
        damage_battle, combat_server_dice, slot_available):
    session, _, combat, headers, ward, actor, _ = damage_battle
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 3, '3rd': 1}
    ward.class_resources = {}
    ward.derived = {**ward.derived, 'resistances': []}
    prime_absorb_rider(actor, combat)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[5])
    waiting, root_request = await roll_damage(client, damage_battle)
    saved = waiting['reaction_prompt']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'absorb_elements',
        'pending_reaction_id': saved['pending_reaction_id'], 'target_id': saved['attacker_id'], 'spell_slot_level': 3}
    await db_session.refresh(combat)
    before = deepcopy(combat.turn_states)
    hp = ward.hp_current
    if not slot_available:
        ward.spell_slots = {'1st': 3, '3rd': 0}
        await db_session.commit()
    url = f'/game/combat/{session.id}'
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    if not slot_available:
        assert result.status_code == 409, result.text
        await db_session.refresh(combat)
        await db_session.refresh(ward)
        assert combat.turn_states == before and ward.hp_current == hp
        assert ward.spell_slots == {'1st': 3, '3rd': 0} and 'absorb_elements' not in ward.class_resources
        return
    assert result.status_code == 200, result.text
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 3, '3rd': 0}
    assert ward.class_resources['absorb_elements']['damage_dice'] == '3d6'
    root = await client.post(url + '/damage-roll', headers=headers, json=root_request)
    assert root.status_code == 200, root.text
    parts = root.json()['damage_resolution_components']
    assert next(p for p in parts if p['damage_type'] == 'fire')['damage_after_resistance'] == 2
    physical = next(p for p in parts if p['damage_type'] == 'slashing')
    assert physical['damage_after_resistance'] == physical['damage_before_resistance']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
