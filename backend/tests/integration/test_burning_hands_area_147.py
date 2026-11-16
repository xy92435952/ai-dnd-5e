"""Native ordinary Burning Hands saved-area and typed reaction boundaries."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def burning_battle(db_session, spell_battle, monkeypatch):
    session, caster, combat, headers, body = spell_battle
    caster.level = 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18, 'dex': 10}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['灼热之手']
    caster.equipment = {}  # Both hands available; no unresolved equipment ruling.
    caster.spell_slots = {'1st': 3}
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=True, name='Burning Ward', race='Human', char_class='Fighter',
        subclass='Eldritch Knight', level=9, hp_current=100,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}, proficient_saves=[],
        class_resources={'indomitable_remaining': 1}, equipment={},
        known_spells=[], prepared_spells=[], spell_slots={'1st': 2},
        conditions=[], condition_durations={})
    db_session.add(ward)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id],
        'enemies': [{'id': 'target', 'name': 'Target', 'hp_current': 100,
            'ability_scores': {'dex': 10}, 'derived': {'hp_max': 100, 'ac': 10}}]}
    combat.turn_order = [combat.turn_order[0], {'character_id': ward.id, 'is_player': True}, combat.turn_order[1]]
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, ward.id: {'x': 3, 'y': 5},
        'target': {'x': 5, 'y': 5}}
    body.update(spell_name='灼热之手', spell_level=1, target_ids=['target'],
        aoe_center='5_5', area_include_origin=False)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def test_burning_words_absorb_and_evasion_finish_all_fire_injuries_before_concentration(
        client, db_session, burning_battle, combat_server_dice, monkeypatch):
    from services import dnd_dice
    session, caster, combat, headers, body, ward = burning_battle
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.concentration = 'Bless'
    bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=True, name='Outside Words', race='Human', char_class='Bard', subclass='Lore',
        level=5, hp_current=100, ability_scores=deepcopy(caster.ability_scores),
        derived=calc_derived('Bard', 5, caster.ability_scores), equipment={},
        class_resources={'bardic_inspiration_remaining': 2}, conditions=[], condition_durations={})
    db_session.add(bard)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Rogue', level=7, resistances=['fire'])
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [ward.id, bard.id]}
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 1, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': bard.id, 'is_player': True}]
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 1], damage=[5, 5, 5, 4])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'area_shared_damage'
    words = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
        'pending_reaction_id': prompt['pending_reaction_id']}
    reduced = await client.post(url+'/reaction', headers=headers, json=words)
    assert reduced.status_code == 200 and reduced.json()['pending_defense'], reduced.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert [row['type'] for row in prompt['options']] == ['absorb_elements']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['hp_current'] == 100
    absorb = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'absorb_elements',
        'pending_reaction_id': prompt['pending_reaction_id']}
    injury = await client.post(url+'/reaction', headers=headers, json=absorb)
    assert injury.status_code == 200 and injury.json()['pending_concentration'], injury.text
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == 98 and session.game_state['enemies'][0]['hp_current'] == 98
    assert [row['damage'] for row in injury.json()['target_results']] == [2, 2]
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    finish = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=finish)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    parent = await client.post(url+'/spell', headers=headers, json=body)
    assert parent.status_code == 200, parent.text
    dice = parent.json()['dice_result']['dice']
    assert dice['damage_components'] == [{'damage': 15, 'damage_type': 'fire', 'magical': True}]
    assert dice['cutting_words_choices'][0]['roll'] == 4 and dice['shared_damage_reduction'] == 4
    counts = [call.args for call in rolls.call_args_list]
    assert counts.count((1, 6)) == 3 and counts.count((1, 8)) == 1 and counts.count((1, 20)) == 3
    await db_session.refresh(session)
    await db_session.refresh(combat)
    frozen = deepcopy((session.game_state, combat.turn_states, session.combat_revision, counts))
    for request in (words, absorb, finish):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert frozen == (session.game_state, combat.turn_states, session.combat_revision,
        [call.args for call in rolls.call_args_list])
    for actor in (caster, ward, bard):
        await db_session.refresh(actor)
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == 1
    assert bard.class_resources['bardic_inspiration_remaining'] == 1
    assert ward.concentration is None
    assert not (await client.get(url, headers=headers)).json()['reaction_pending']


async def test_burning_paid_save_phase_keeps_original_cover_damage_dc_and_targets(
        client, db_session, burning_battle, combat_server_dice, monkeypatch):
    from services.spell_service import SPELL_REGISTRY
    from services import dnd_dice
    session, caster, combat, headers, body, ward = burning_battle
    combat.grid_data = {'4_5': 'half_cover'}
    await db_session.commit()
    combat_server_dice(d20=[1, 13], damage=[4])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    prepare = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepare.status_code == 200, prepare.text
    confirm = {'pending_spell_id': prepare.json()['pending_spell_id']}
    first = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.ability_scores = {**caster.ability_scores, 'int': 30}
    combat.grid_data = {'4_5': 'wall'}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 1}, 'target': {'x': 15, 'y': 5}}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, '灼热之手', {**SPELL_REGISTRY['灼热之手'],
        'damage_dice': '99d6', 'damage_type': 'cold'})
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    rows = done.json()['target_results']
    assert [row['target_id'] for row in rows] == [ward.id, 'target']
    assert [row['damage'] for row in rows] == [12, 6]
    assert rows[1]['save']['cover_bonus'] == 2 and rows[1]['save']['total'] == 15
    assert rows[1]['save']['success'] is True
    final = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    assert final.json()['dice_result']['dice']['damage_components'] == [{'damage': 12, 'damage_type': 'fire', 'magical': True}]
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 3
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    assert 'area_cast_snapshot' not in str(final.json()) and 'save_cover' not in str(final.json())
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert caster.spell_slots['1st'] == 2 and ward.hp_current == 88
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
