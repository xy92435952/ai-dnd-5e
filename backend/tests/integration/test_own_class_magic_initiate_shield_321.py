"""The 2014 Shield learned from the character's own Sorcerer class."""
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from services.dnd_rules import calc_derived
from services.langgraph_client import langgraph_client
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY as USES
from tests.integration.test_active_hit_confirmation import attack, hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, choice, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_exploration_trap_shield_timing_292 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


def configure_initiate(ward, source, uses):
    ward.char_class, ward.subclass, ward.level = 'Sorcerer', 'Draconic Bloodline', 8
    ward.derived = {**calc_derived('Sorcerer', 8, ward.ability_scores, ward.subclass),
        'ac': 15, 'calculated_ac': 15, 'hp_max': 30}
    # The spell is learned through the feat alone, outside class level-up choices.
    ward.known_spells, ward.prepared_spells = ['Mage Armor'], []
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.feats = [{'name': 'Magic Initiate', 'spellcasting_class': source,
        'cantrips': ['Fire Bolt', 'Prestidigitation'], 'spell': 'Shield'}]
    ward.class_resources = {USES: uses}


@pytest.mark.parametrize(('feat_class', 'uses'), [('Sorcerer', 1), ('Sorcerer', 0), ('Wizard', 1)])
async def test_feat_shield_offers_slots_only_for_its_actual_sorcerer_class(
        client, db_session, hit_battle, combat_server_dice, feat_class, uses):
    session, _, combat, headers, ward, _, body = hit_battle
    configure_initiate(ward, feat_class, uses)
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[])
    pending = await attack(client, hit_battle)
    options = pending['reaction_prompt']['options'] if pending['reaction_prompt'] else []
    tiers = sorted(row['spell_slot_level'] for row in options if row['type'] == 'shield'
        and not row.get('shield_source'))
    feat_choices = [row for row in options if row.get('shield_source') == 'magic_initiate']
    assert tiers == ([1, 4] if feat_class == 'Sorcerer' else [])
    assert len(feat_choices) == int(uses > 0)
    prompt = pending['reaction_prompt']
    url = f'/game/combat/{session.id}'
    payload = choice(ward, combat, prompt, 'shield')
    if feat_class == 'Wizard':
        forged = await client.post(url+'/reaction', headers=headers, json={**payload, 'spell_slot_level': 4})
        assert forged.status_code == 409, forged.text
        payload['shield_source'] = 'magic_initiate'
    else:
        payload['spell_slot_level'] = 4
    response = await client.post(url+'/reaction', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    effect = response.json()['reaction_effect']
    assert effect['slot_level'] == (4 if feat_class == 'Sorcerer' else 1)
    assert effect['hit_blocked']
    assert (await client.post(url+'/reaction', headers=headers, json=payload)).json() == response.json()
    resumed = (await client.post(url+'/attack-roll', headers=headers, json=body)).json()
    assert not resumed['pending_defense'] and not resumed['hit']
    await db_session.refresh(ward)
    assert ward.spell_slots == {'1st': 2, '4th': int(feat_class == 'Wizard')}
    assert ward.class_resources[USES] == (uses if feat_class == 'Sorcerer' else 0)
    assert ward.hp_current == 30


async def test_feat_shield_reopens_same_fourth_slot_after_an_exploration_read(
        client, db_session, sample_session, sample_character, sample_user, monkeypatch, recorded_dice):
    session, actor = sample_session, sample_character
    configure_initiate(actor, 'Sorcerer', 0)
    original_hp = actor.hp_current
    session.combat_active = False
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    trap = {'id': 'same-class-feat-shield-test', 'name': 'Hidden dart', 'attack_bonus': 8,
        'damage_dice': '1d6', 'damage_type': 'piercing'}
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={'success': True,
        'result': json.dumps({'action_type': 'exploration', 'narrative': 'Hidden dart',
            'needs_check': {'required': False},
            'state_delta': {'trap_attacks': [{'target_id': actor.id, 'trap': trap}]}})}))
    roll, rolled = recorded_dice
    roll(d20=[9], damage=[6])
    original = {'session_id': session.id, 'character_id': actor.id,
        'action_text': 'Check the corridor', 'idempotency_key': str(uuid4())}
    event = await client.post('/game/action', json=original, headers=headers)
    assert event.status_code == 200, event.text
    prompt = event.json()['exploration_reaction_prompt']
    assert prompt and [row['spell_slot_level'] for row in prompt['options']] == [1, 4]
    world = f'/game/sessions/{session.id}'
    refreshed = (await client.get(world, headers=headers)).json()['game_state']['pending_exploration_reaction']
    assert refreshed['id'] == prompt['id']
    assert [row['spell_slot_level'] for row in refreshed['options']] == [1, 4]
    choice_body = {'character_id': actor.id, 'prompt_id': prompt['id'], 'reaction_type': 'shield',
        'spell_slot_level': 4}
    result = await client.post(world+'/exploration-reaction', json=choice_body, headers=headers)
    assert result.status_code == 200, result.text
    assert result.json()['reaction_effect']['blocked_attack']
    assert (await client.post(world+'/exploration-reaction', json=choice_body, headers=headers)).json() == result.json()
    await db_session.refresh(actor)
    assert actor.spell_slots == {'1st': 2, '4th': 0}
    assert actor.class_resources[USES] == 0 and actor.hp_current == original_hp
    assert rolled == [(20, 9), (6, 6)]
