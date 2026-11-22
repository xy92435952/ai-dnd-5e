"""Native ordinary Fireball: saved shared fire and durable defense consequences."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock, Mock

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('rule', ['radius_only', 'route_limit'])
async def test_fireball_saved_words_absorb_evasion_all_hp_before_concentration_and_replay(
        client, db_session, spell_battle, combat_server_dice, monkeypatch, rule):
    from services import combat_fireball_target_service, dnd_dice
    from services.spell_service import SPELL_REGISTRY
    monkeypatch.setattr(combat_fireball_target_service, 'FIREBALL_SPREAD_RULE', rule)
    session, caster, combat, headers, body = spell_battle
    caster.level = 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18, 'dex': 10}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['火球术']
    caster.spell_slots = {'3rd': 3}
    caster.equipment = {'gear': ['Component Pouch']}
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=True, name='Fireball Ward', race='Human', char_class='Fighter',
        subclass='Eldritch Knight', level=9, hp_current=100,
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}, proficient_saves=[],
        class_resources={'indomitable_remaining': 1}, equipment={},
        known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st': 2}, concentration='Bless', conditions=[], condition_durations={})
    bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=True, name='Outside Fireball Bard', race='Human', char_class='Bard', subclass='Lore',
        level=5, hp_current=100, ability_scores=deepcopy(caster.ability_scores),
        derived=calc_derived('Bard', 5, caster.ability_scores), equipment={},
        class_resources={'bardic_inspiration_remaining': 2}, conditions=[], condition_durations={})
    db_session.add_all([ward, bard])
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, bard.id],
        'enemies': [{'id': 'target', 'name': 'Fire Resistant Rogue', 'hp_current': 100,
            'char_class': 'Rogue', 'level': 7, 'resistances': ['fire'],
            'ability_scores': {'dex': 10}, 'derived': {'hp_max': 100, 'ac': 10}}]}
    combat.entity_positions = {caster.id: {'x': 2, 'y': 5}, ward.id: {'x': 10, 'y': 5},
        'target': {'x': 12, 'y': 5}, bard.id: {'x': 1, 'y': 5}}
    combat.turn_order = [combat.turn_order[0], {'character_id': ward.id, 'is_player': True},
        combat.turn_order[1], {'character_id': bard.id, 'is_player': True}]
    body.update(spell_name='火球术', spell_level=3, target_ids=['target'], aoe_center='10_5')
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 1], damage=[3] * 8 + [5])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_defense'], first.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][bard.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'area_shared_damage'
    words = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
        'pending_reaction_id': prompt['pending_reaction_id']}

    # Paid defense resumes must retain the original snapshot, not these new live facts.
    await db_session.refresh(caster)
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.ability_scores = {**caster.ability_scores, 'int': 30}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, '火球术', {**SPELL_REGISTRY['火球术'],
        'damage_dice': '99d20', 'damage_type': 'cold'})
    reduced = await client.post(url+'/reaction', headers=headers, json=words)
    assert reduced.status_code == 200 and reduced.json()['pending_defense'], reduced.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert [row['type'] for row in prompt['options']] == ['absorb_elements']
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == session.game_state['enemies'][0]['hp_current'] == 100
    absorb = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'absorb_elements',
        'pending_reaction_id': prompt['pending_reaction_id']}
    injury = await client.post(url+'/reaction', headers=headers, json=absorb)
    assert injury.status_code == 200 and injury.json()['pending_concentration'], injury.text
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert ward.hp_current == session.game_state['enemies'][0]['hp_current'] == 96
    assert [row['damage'] for row in injury.json()['target_results']] == [4, 4]
    assert [row['save']['success'] for row in injury.json()['target_results']] == [True, False]
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    finish = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=finish)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    parent = await client.post(url+'/spell', headers=headers, json=body)
    assert parent.status_code == 200, parent.text
    dice = parent.json()['dice_result']['dice']
    assert dice['damage_components'] == [{'damage': 24, 'damage_type': 'fire', 'magical': True}]
    assert dice['cutting_words_choices'][0]['roll'] == 5 and dice['shared_damage_reduction'] == 5
    counts = [call.args for call in rolls.call_args_list]
    assert counts.count((1, 6)) == 8 and counts.count((1, 8)) == 1 and counts.count((1, 20)) == 3
    await db_session.refresh(session)
    await db_session.refresh(combat)
    frozen = deepcopy((session.game_state, combat.turn_states, session.combat_revision, counts))
    for request in (words, absorb, finish):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
        assert 'area_cast_snapshot' not in str(replay.json()) and 'save_cover' not in str(replay.json())
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert frozen == (session.game_state, combat.turn_states, session.combat_revision,
        [call.args for call in rolls.call_args_list])
    for actor in (caster, ward, bard):
        await db_session.refresh(actor)
    assert caster.spell_slots['3rd'] == 2 and ward.spell_slots['1st'] == 1
    assert bard.class_resources['bardic_inspiration_remaining'] == 1 and ward.concentration is None
    assert not (await client.get(url, headers=headers)).json()['reaction_pending']
