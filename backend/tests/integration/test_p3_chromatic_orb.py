"""Formal Orb choices, reusable diamond and saved paid parent boundaries."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration
PRIVATE_KEYS = ('chromatic_orb_plan', 'single_spell_policy', 'single_cast_snapshot', 'single_attack', 'single_damage', 'single_cast_state')


def assert_public(payload):
    import json
    text = json.dumps(payload)
    assert not [key for key in PRIVATE_KEYS if f'"{key}"' in text]


@pytest.fixture
async def orb_battle(db_session, shield_battle):
    session, caster, combat, headers, body, ward = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['繁彩球']
    caster.spell_slots = {'1st': 3, '2nd': 2}
    caster.equipment = {'gear': [{'name': 'Identified diamond', 'material_kind': 'diamond',
        'material_value_cp': 5000, 'quantity': 1}], 'gold': 777}
    ward.known_spells = []
    set_character_control(session, ward, user_id=caster.user_id)
    body.update(spell_name='繁彩球', spell_level=1, spell_damage_type='poison', target_ids=['target'])
    await db_session.commit()
    return session, caster, combat, headers, body, ward


def spy_rolls(monkeypatch):
    from services import dnd_rules
    original = dnd_rules.roll_dice
    calls = []
    def roll(notation):
        calls.append(notation)
        return original(notation)
    monkeypatch.setattr(dnd_rules, 'roll_dice', roll)
    return calls


async def refresh(db, *objects):
    for obj in objects:
        await db.refresh(obj)


async def test_typed_poison_resistance_reusable_diamond_and_exact_replay(
        client, db_session, orb_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, _ = orb_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['resistances'] = ['poison']
    session.game_state = {**session.game_state, 'enemies': enemies}
    original_equipment = deepcopy(caster.equipment)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url, request, result = await start(client, orb_battle)
    assert result['damage'] == 4 and not result.get('pending_save'), result
    assert result['dice_detail']['base_roll']['notation'] == '3d8'
    assert {x['damage_type'] for x in result['dice_detail']['damage_components']} == {'poison'}
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 96
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and caster.equipment == original_equipment
    assert combat.turn_states[caster.id]['action_used']
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result
    assert rolls == ['3d8']


@pytest.mark.parametrize('route', ['rebuke', 'return'])
async def test_single_paid_aftermath_preserves_damage_receipts_and_return_parent(
        client, db_session, orb_battle, combat_server_dice, monkeypatch, route):
    session, caster, combat, headers, body, ward = orb_battle
    passenger = None
    if route == 'return':
        from tests.integration.test_banishment_return_spells import setup
        passenger, _ = await setup(db_session, orb_battle)
        caster.known_spells = caster.prepared_spells = ['繁彩球']
    else:
        ward.known_spells = ['Hellish Rebuke']
    body.update(spell_name='繁彩球', spell_level=1, spell_damage_type='poison', target_ids=[ward.id])
    original_hp = caster.hp_current
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1] if passenger else [15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url, request, waiting = await start(client, orb_battle)
    assert waiting.get('pending_save'), waiting
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    saved = combat.turn_states[caster.id]['pending_spell']
    assert saved['single_damage']['application']['target_state']['damage'] == 9
    assert saved['single_attack']['hit_id']
    assert 'ray_sequence' not in saved
    if passenger:
        assert waiting['return_spell'] and passenger.hp_current == 60
        prompt = waiting['reaction_prompt']
        answer = {'character_id': passenger.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    else:
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert prompt['resolution_stage'] == 'after_damage' and 'ray_progress' not in prompt
        answer = choice(ward, combat, prompt, 'hellish_rebuke')
    assert_public(waiting)
    combat_server_dice(d20=[15], damage=[3])
    finished = await client.post(url+'/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json().get('pending_save'), finished.text
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and parent.json()['damage'] == 9, parent.text
    assert not parent.json().get('pending_save')
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    assert not combat.turn_states[caster.id].get('pending_spell_hit')
    assert not combat.turn_states[caster.id].get('pending_spell')
    if passenger:
        await db_session.refresh(passenger)
        assert passenger.hp_current == 57 and '_banishment_return_command' not in combat.grid_data
    else:
        assert caster.hp_current < original_hp and ward.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == finished.json()
    assert rolls.count('3d8') == 1
    public = await client.get(url, headers=headers)
    assert 'chromatic_orb_plan' not in public.text and 'single_attack' not in public.text


async def test_unpaid_missing_diamond_cancels_without_new_cost(client, db_session, orb_battle):
    session, caster, combat, headers, body, _ = orb_battle
    url = f'/game/combat/{session.id}'
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    caster.equipment = {'gear': [], 'gold': 777}
    await db_session.commit()
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    cancelled = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert cancelled.status_code == 200 and cancelled.json()['cancelled'], cancelled.text
    await refresh(db_session, caster, combat, session)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert not combat.turn_states[caster.id].get('action_used')
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == cancelled.json()


async def test_already_applied_orb_survives_source_absence_at_aftermath(
        client, db_session, orb_battle, combat_server_dice, monkeypatch):
    from services.combat_banishment_service import begin_banishment, is_banished
    session, caster, combat, headers, body, ward = orb_battle
    ward.known_spells = ['Hellish Rebuke']
    body['target_ids'] = [ward.id]
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url, request, waiting = await start(client, orb_battle)
    assert waiting.get('pending_after_damage'), waiting
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['concentration'] = 'Banishment'
    session.game_state = {**session.game_state, 'enemies': enemies}
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[caster.id], spell_level=4, cast_id='orb-source-absence')
    await db_session.commit()
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'decline')
    completed = await client.post(url+'/reaction', headers=headers, json=answer)
    assert completed.status_code == 200 and not completed.json().get('pending_after_damage'), completed.text
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and parent.json()['damage'] == 9, parent.text
    assert not parent.json().get('cancelled')
    await refresh(db_session, caster, ward, combat)
    assert is_banished(caster) and ward.hp_current == 91
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['1st'] == 3
    assert not combat.turn_states[ward.id].get('reaction_used')
    assert rolls.count('3d8') == 1
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == completed.json()


@pytest.mark.parametrize('route', ['rebuke', 'return'])
async def test_ready_single_aftermath_closes_original_movement_once(
        client, db_session, orb_battle, combat_turn_intent, combat_server_dice, monkeypatch, route):
    session, caster, combat, headers, _, ward = orb_battle
    passenger = None
    if route == 'return':
        from tests.integration.test_banishment_return_spells import setup
        passenger, _ = await setup(db_session, orb_battle)
        caster.known_spells = caster.prepared_spells = ['繁彩球']
    else:
        ward.known_spells = ['Hellish Rebuke']
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '繁彩球',
        'spell_level': 1, 'spell_damage_type': 'cold', 'expected_turn_token': f'1:0:{caster.id}',
        'request_id': str(uuid4())})
    assert declared.status_code == 200, declared.text
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    combat_server_dice(d20=[15, 1, 1] if passenger else [15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    movement = {'entity_id': ward.id, 'to_x': 9, 'to_y': 5, **await combat_turn_intent(session.id)}
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    frame = combat.turn_states[caster.id]['pending_ready_spell_hit']
    saved = frame['context'].get('pending') or frame['context']
    assert saved['single_attack']['hit_id'] and saved['single_damage']['application']['target_state']['damage'] == 9
    if passenger:
        prompt = waiting.json()['reaction_prompt']
        assert prompt['reactor_character_id'] == passenger.id
        answer = {'character_id': passenger.id, 'combat_id': combat.id,
            'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    else:
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert 'ray_progress' not in prompt
        answer = choice(ward, combat, prompt, 'hellish_rebuke')
    assert_public(waiting.json())
    combat_server_dice(d20=[15], damage=[3])
    finished = await client.post(url+'/reaction', headers=headers, json=answer)
    assert finished.status_code == 200 and not finished.json().get('pending_movement'), finished.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    assert parent.json()['ready_action_results'], {'parent': parent.json(), 'reaction': finished.json()}
    outcome = parent.json()['ready_action_results'][0]
    assert outcome['damage'] == 9 and outcome['dice_detail']['damage_type'] == 'cold'
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    assert combat.turn_states[caster.id]['reaction_used']
    assert combat.entity_positions[ward.id] == {'x': 9, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 1
    if passenger:
        await db_session.refresh(passenger)
        assert passenger.hp_current == 57
    else:
        assert ward.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == finished.json()
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == parent.json()
    assert rolls.count('3d8') == 1


@pytest.mark.parametrize('block', [True, False])
async def test_shield_then_selected_lightning_absorb_uses_original_paid_plan(
        client, db_session, orb_battle, combat_server_dice, monkeypatch, block):
    session, caster, combat, headers, body, ward = orb_battle
    ward.known_spells = ['Shield', 'Absorb Elements']
    body.update(target_ids=[ward.id], spell_damage_type='lightning')
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url, request, waiting = await start(client, orb_battle)
    assert waiting['pending_defense'] and rolls == []
    assert_public(waiting)
    await refresh(db_session, caster, combat)
    assert caster.spell_slots['1st'] == 2
    assert combat.turn_states[caster.id]['pending_spell']['chromatic_orb_plan']['damage_type'] == 'lightning'
    caster.equipment = {'gear': [], 'gold': 777}
    await db_session.commit()
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'shield' if block else 'decline')
    first = await client.post(url+'/reaction', headers=headers, json=answer)
    assert first.status_code == 200, first.text
    if not block:
        assert first.json()['pending_defense'] and rolls == ['3d8'], first.text
        snapshot = (await client.get(url, headers=headers)).json()
        prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
        assert 'absorb_elements' in [o['type'] for o in prompt['options']]
        second = choice(ward, combat, prompt, 'absorb_elements')
        final = await client.post(url+'/reaction', headers=headers, json=second)
        assert final.status_code == 200 and not final.json().get('pending_save'), final.text
        assert (await client.post(url+'/reaction', headers=headers, json=second)).json() == final.json()
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and not parent.json().get('pending_defense'), parent.text
    assert parent.json()['damage'] == (0 if block else 4)
    assert parent.json()['dice_result']['attack']['d20'] == 12
    replay = await client.post(url+'/reaction', headers=headers, json=answer)
    assert replay.status_code == 200 and not replay.json().get('pending_defense')
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == (100 if block else 96) and ward.spell_slots['1st'] == 2
    assert caster.spell_slots['1st'] == 2 and caster.equipment == {'gear': [], 'gold': 777}
    assert combat.turn_states[ward.id]['reaction_used']
    assert rolls == ([] if block else ['3d8'])


async def test_initial_counterspell_keeps_element_and_paid_material_snapshot(
        client, db_session, orb_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = orb_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 2}
    body['spell_damage_type'] = 'cold'
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url, request, waiting = await start(client, orb_battle)
    assert waiting['pending_save'] and rolls == []
    await refresh(db_session, caster, combat)
    assert caster.spell_slots['1st'] == 2
    assert combat.turn_states[caster.id]['pending_spell']['chromatic_orb_plan']['damage_type'] == 'cold'
    caster.equipment = {'gear': [], 'gold': 777}
    await db_session.commit()
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_spell_reaction']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert final.json()['damage'] == 9
    assert {x['damage_type'] for x in final.json()['dice_detail']['damage_components']} == {'cold'}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    parent = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert parent.status_code == 200 and parent.json()['damage'] == 9
    await refresh(db_session, caster, ward, session)
    assert caster.spell_slots['1st'] == 2 and ward.spell_slots['3rd'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 91 and rolls == ['3d8']


async def test_ready_declaration_preserves_element_after_diamond_removed(
        client, db_session, orb_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, ward = orb_battle
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared_body = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': ward.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '繁彩球', 'spell_level': 1, 'spell_damage_type': 'thunder',
        'expected_turn_token': f'1:0:{caster.id}', 'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declared_body)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    assert_public((await client.get(url, headers=headers)).json())
    await refresh(db_session, caster, combat)
    saved = combat.turn_states[caster.id]['ready_action']
    assert saved['chromatic_orb_plan']['damage_type'] == 'thunder' and saved['single_spell_policy'] == 1
    assert caster.spell_slots['1st'] == 2
    caster.equipment = {'gear': [], 'gold': 777}
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    movement = {'entity_id': ward.id, 'to_x': 9, 'to_y': 5, **await combat_turn_intent(session.id)}
    moved = await post_with_ready_release(client, url, '/move', headers=headers, json=movement)
    assert moved.status_code == 200 and not moved.json().get('pending_movement'), moved.text
    await refresh(db_session, caster, ward, combat)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2 and rolls == ['3d8']
    assert caster.equipment == {'gear': [], 'gold': 777}
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == moved.json()
    assert (await client.post(url+'/ready-action', headers=headers, json=declared_body)).status_code == 200
    assert rolls == ['3d8']


async def test_ready_paid_snapshot_keeps_original_attack_dc_and_spell_after_live_changes(
        client, db_session, orb_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.spell_service import SPELL_REGISTRY
    session, caster, combat, headers, _, ward = orb_battle
    ward.known_spells = ['Shield']
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'trigger_match': 'any_movement', 'spell_name': '繁彩球',
        'spell_level': 1, 'spell_damage_type': 'cold', 'expected_turn_token': f'1:0:{caster.id}',
        'request_id': str(uuid4())})
    assert declared.status_code == 200, declared.text
    await refresh(db_session, caster, combat)
    original_bonus, original_dc = caster.derived['spell_attack_bonus'], caster.derived['spell_save_dc']
    caster.ability_scores = {**caster.ability_scores, 'int': 30}
    caster.derived = {**caster.derived, 'spell_attack_bonus': 99, 'spell_save_dc': 99}
    caster.equipment = {'gear': [], 'gold': 777}
    monkeypatch.setitem(SPELL_REGISTRY, '繁彩球', {**SPELL_REGISTRY['繁彩球'],
        'damage_type': 'fire', 'damage_dice': '99d8', 'upcast_dice': '99d8'})
    await db_session.commit()
    assert (await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))).status_code == 200
    combat_server_dice(d20=[12], damage=[3])
    rolls = spy_rolls(monkeypatch)
    movement = {'entity_id': ward.id, 'to_x': 9, 'to_y': 5, **await combat_turn_intent(session.id)}
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    await db_session.refresh(combat)
    saved = combat.turn_states[caster.id]['pending_ready_spell_hit']['context']['pending']
    assert saved['attack_roll']['attack_bonus'] == original_bonus
    snapshot = saved['single_cast_snapshot']
    assert snapshot['derived']['spell_attack_bonus'] == original_bonus
    assert snapshot['spell_context']['spell_save_dc'] == original_dc
    assert snapshot['spell']['damage_dice'] == '3d8' and snapshot['spell']['damage_type'] == 'cold'
    assert_public(waiting.json())
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'decline')
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200, final.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    result = parent.json()['ready_action_results'][0]
    assert result['damage'] == 9 and result['dice_detail']['damage_type'] == 'cold'
    assert rolls == ['3d8']
    await refresh(db_session, caster, ward)
    assert ward.hp_current == 91 and caster.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
