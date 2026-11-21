"""Native Lightning Bolt reactions; no geometry replacement or live DB."""
from copy import deepcopy
from uuid import uuid4
from unittest.mock import Mock

import pytest
from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_burning_hands_area_147 import burning_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def lightning_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = ['闪电箭']
    caster.equipment = {'gear': ['Component Pouch']}
    caster.spell_slots = {'3rd': 3}
    body.update(spell_name='闪电箭', spell_level=3)
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def test_lightning_words_absorb_evasion_and_concentration_keep_original_roll_and_receipts(
        client, db_session, lightning_battle, combat_server_dice, monkeypatch):
    from services import dnd_dice
    session, caster, combat, headers, body, ward = lightning_battle
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.concentration = 'Bless'
    bard = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=True, name='Outside Words', race='Human', char_class='Bard', subclass='Lore',
        level=5, hp_current=100, ability_scores=deepcopy(caster.ability_scores),
        derived=calc_derived('Bard', 5, caster.ability_scores), equipment={},
        class_resources={'bardic_inspiration_remaining': 2}, conditions=[], condition_durations={})
    db_session.add(bard)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(char_class='Rogue', level=7, resistances=['lightning'])
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [ward.id, bard.id]}
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 1, 'y': 5}}
    combat.turn_order = [*combat.turn_order, {'character_id': bard.id, 'is_player': True}]
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 1], damage=[3, 3, 3, 3, 3, 3, 3, 3, 4])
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
    assert ward.hp_current == 95 and session.game_state['enemies'][0]['hp_current'] == 95
    assert [row['damage'] for row in injury.json()['target_results']] == [5, 5]
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    finish = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=finish)
    assert final.status_code == 200 and not final.json()['pending_save'], final.text
    parent = await client.post(url+'/spell', headers=headers, json=body)
    assert parent.status_code == 200, parent.text
    dice = parent.json()['dice_result']['dice']
    assert dice['damage_components'] == [{'damage': 24, 'damage_type': 'lightning', 'magical': True}]
    assert dice['cutting_words_choices'][0]['roll'] == 4 and dice['shared_damage_reduction'] == 4
    counts = [call.args for call in rolls.call_args_list]
    assert counts.count((1, 6)) == 8 and counts.count((1, 8)) == 1 and counts.count((1, 20)) == 3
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
    assert caster.spell_slots['3rd'] == 2 and ward.spell_slots['1st'] == 1
    assert bard.class_resources['bardic_inspiration_remaining'] == 1
    assert ward.concentration is None
    assert not (await client.get(url, headers=headers)).json()['reaction_pending']

    assert dice['area_origin'] == {'x': 2, 'y': 5}
    assert dice['area_direction'] == {'x': 1, 'y': 0}
    assert 'area_plan' not in str(parent.json()) and 'save_cover' not in str(parent.json())
    import os, json
    from pathlib import Path
    capture = os.environ.get('A_LIGHTNING_CAPTURE_DIR')
    if capture:
        folder = Path(capture)
        session_result = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert session_result.status_code == 200, session_result.text
        for name, data in [('a-lightning-final-response.json', parent.json()),
                ('a-lightning-final-session.json', session_result.json())]:
            with (folder/name).open('x', encoding='utf-8') as output:
                json.dump(data, output, ensure_ascii=False, indent=2)
