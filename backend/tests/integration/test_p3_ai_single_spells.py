"""AI choices and paid single-hit parents through real HTTP entry points."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_p3_chromatic_orb import orb_battle, refresh, assert_public, spy_rolls  # noqa: F401

pytestmark = pytest.mark.integration


async def enemy_setup(db, battle, monkeypatch, *, target=None, element='lightning'):
    from services import ai_combat_agent
    session, caster, combat, _, _, ward = battle
    caster.known_spells = caster.prepared_spells = []
    caster.hp_current = 100
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(known_spells=['繁彩球'], spell_slots={'1st': 2}, level=5,
        equipment=deepcopy(caster.equipment),
        derived={'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15})
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = sorted(combat.turn_order, key=lambda row: row['character_id'] != 'target')
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 1, 'y': 1}}
    await db.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '繁彩球',
        'target_id': target or caster.id, 'spell_level': 1, 'spell_damage_type': element, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    return decision


@pytest.mark.parametrize('kind', ['enemy', 'companion'])
async def test_ai_uses_server_chosen_element_and_one_paid_attack(client, db_session,
        orb_battle, monkeypatch, combat_server_dice, kind):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = orb_battle
    if kind == 'enemy':
        decision = await enemy_setup(db_session, orb_battle, monkeypatch, element='poison')
    else:
        set_character_control(session, caster, user_id=None)
        await db_session.commit()
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '繁彩球',
            'target_id': 'target', 'spell_level': 1, 'spell_damage_type': 'poison', '_planned': True})
        monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
        monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
        monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url = f'/game/combat/{session.id}'
    request = {'expected_turn_token': turn_token(combat)}
    result = await client.post(url+'/ai-turn', headers=headers, json=request)
    assert result.status_code == 200, result.text
    payload = result.json()
    assert payload['dice_result']['type'] == 'ai_spell', payload
    assert payload['dice_result']['dice']['base_roll']['notation'] == '3d8'
    assert {r['damage_type'] for r in payload['dice_result']['dice']['damage_components']} == {'poison'}
    await refresh(db_session, session, caster, ward)
    assert (caster.hp_current if kind == 'enemy' else session.game_state['enemies'][0]['hp_current']) == 91
    assert (session.game_state['enemies'][0]['spell_slots']['1st'] if kind == 'enemy' else caster.spell_slots['1st']) == (1 if kind == 'enemy' else 2)
    assert rolls.count('3d8') == 1 and decision.await_count == 1
    assert_public(payload)
    assert (await client.post(url+'/ai-turn', headers=headers, json=request)).status_code == 409


async def test_ai_shield_decline_absorb_preserves_original_element_roll_and_receipts(
        client, db_session, orb_battle, monkeypatch, combat_server_dice):
    session, caster, combat, headers, _, ward = orb_battle
    ward.known_spells = ['Shield', 'Absorb Elements']
    await enemy_setup(db_session, orb_battle, monkeypatch, target=ward.id)
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, combat, session, ward)
    assert ward.hp_current == 100 and session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    saved = combat.turn_states['target']['ai_spell_continuation']['hit_resolution']
    assert saved['single_attack']['hit_id'] and saved['chromatic_orb_plan']['damage_type'] == 'lightning'
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, 'decline')
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['equipment'] = {}
    enemy['derived']['spell_save_dc'] = 99
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    # Paid recovery must not ask the live catalog to form its first damage dice.
    from services.spell_service import spell_service
    monkeypatch.setattr(spell_service, 'resolve_damage', lambda *_a, **_k: pytest.fail('live damage lookup'))
    resumed = await client.post(url+'/reaction', headers=headers, json=answer)
    assert resumed.status_code == 200 and resumed.json().get('pending_save'), resumed.text
    await refresh(db_session, combat, ward)
    assert ward.hp_current == 100 and rolls.count('3d8') == 1
    saved = combat.turn_states['target']['ai_spell_continuation']['hit_resolution']
    assert saved['spell_save_dc'] == 15
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    absorb = choice(ward, combat, prompt, 'absorb_elements')
    final = await client.post(url+'/reaction', headers=headers, json=absorb)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    await refresh(db_session, ward, session, combat)
    assert ward.hp_current == 96 and ward.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    assert rolls.count('3d8') == 1
    for request in (answer, absorb):
        replay = await client.post(url+'/reaction', headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
        assert_public(replay.json())
    root = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert root.status_code == 200 and not root.json().get('pending_save'), root.text


async def test_ai_initial_counter_pause_saves_element_before_first_attack(client, db_session,
        orb_battle, monkeypatch, combat_server_dice):
    session, caster, combat, headers, _, ward = orb_battle
    ward.known_spells = ward.prepared_spells = ['Counterspell']
    ward.spell_slots = {'3rd': 2}
    await enemy_setup(db_session, orb_battle, monkeypatch, element='cold')
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert rolls.count('3d8') == 0
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][ward.id]['pending_spell_reaction']
    answer = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    from services.spell_service import spell_service
    monkeypatch.setattr(spell_service, 'resolve_damage', lambda *_a, **_k: pytest.fail('live damage lookup'))
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    await refresh(db_session, session, caster, ward)
    assert caster.hp_current == 91 and ward.spell_slots == {'3rd': 2}
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert final.json()['dice_result']['dice']['damage_components'][0]['damage_type'] == 'cold'
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()
    assert rolls.count('3d8') == 1
    assert_public(final.json())


async def test_enemy_ready_single_hit_keeps_original_plan_and_movement_parent(
        client, db_session, orb_battle, monkeypatch, combat_server_dice):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan, bind_chromatic_orb_plan
    from services.combat_spell_resolution_service import build_spell_resolution_context
    from services.spell_service import spell_service
    session, caster, combat, headers, _, mover = orb_battle
    mover.known_spells = ['Absorb Elements']
    # Trusted already-paid enemy Ready fixture; enemies have no public declaration route.
    ready = build_ready_spell_payload(actor_id='target', actor_name='Orb mage',
        target_id=mover.id, target_name=mover.name, spell_name='繁彩球', spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='1st', slots_remaining=1)
    ready.update(single_spell_policy=1, character_level=5,
        chromatic_orb_plan=prepare_chromatic_orb_plan(spell_service.get('繁彩球'), 1, 'fire'))
    derived = {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}
    ready['single_cast_snapshot'] = {'spell': bind_chromatic_orb_plan(spell_service.get('繁彩球'), ready['chromatic_orb_plan']),
        'derived': deepcopy(derived), 'spell_context': build_spell_resolution_context(derived)}
    enemy = {'id': 'target', 'name': 'Orb mage', 'hp_current': 100, 'level': 5,
        'known_spells': ['繁彩球'], 'spell_slots': {'1st': 1},
        'derived': {**derived, 'spell_attack_bonus': -99, 'spell_save_dc': 99},
        'conditions': [], 'concentration': build_ready_spell_concentration_name('繁彩球')}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.current_turn_index = 1
    combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 8, 'y': 5}, 'target': {'x': 4, 'y': 6}}
    await db_session.commit()
    original_get = spell_service.get
    monkeypatch.setattr(spell_service, 'get', lambda name: {**original_get(name), 'damage_dice': '99d8'}
        if name == '繁彩球' else original_get(name))
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_rolls(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/move', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][mover.id]['pending_attack_reaction']
    answer = choice(mover, combat, prompt, 'absorb_elements')
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    root = await client.post(url+'/move', headers=headers, json=command)
    assert root.status_code == 200 and not root.json().get('pending_movement'), root.text
    outcome = root.json()['ready_action_results'][0]
    assert outcome['damage'] == 4 and outcome['dice_detail']['damage_components'][0]['damage_type'] == 'fire'
    await refresh(db_session, session, mover, combat)
    assert mover.hp_current == 96 and mover.spell_slots['1st'] == 2
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert combat.turn_states['target']['reaction_used']
    assert combat.entity_positions[mover.id] == {'x': 7, 'y': 5}
    assert rolls.count('3d8') == 1
    assert_public(root.json())
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == final.json()


def test_server_orb_candidates_keep_six_explicit_types():
    from services.combat_ai_options import build_decision_options, select_decision
    actor = {'id': 'mage', 'hp_current': 50, 'level': 5, 'speed': 30,
        'known_spells': ['繁彩球'], 'spell_slots': {'1st': 2}, 'conditions': [],
        'equipment': {'gear': [{'name': 'Diamond', 'material_kind': 'diamond', 'material_value_cp': 5000, 'quantity': 1}]}}
    target = {'id': 'hero', 'hp_current': 100, 'conditions': []}
    options = build_decision_options(actor=actor, actor_is_enemy=True, all_characters=[target],
        all_enemies=[actor], positions={'mage': {'x': 1, 'y': 1}, 'hero': {'x': 5, 'y': 1}})
    orbs = [o for o in options if o.get('action_name') == '繁彩球']
    assert {o['spell_damage_type'] for o in orbs} == {'acid', 'cold', 'fire', 'lightning', 'poison', 'thunder'}
    selected = select_decision(options, {'option_id': orbs[0]['option_id'], 'spell_damage_type': 'force'})
    assert selected['spell_damage_type'] == orbs[0]['spell_damage_type']


async def test_ai_sickness_rider_then_concentration_resume_never_repeats_hp_or_original_save(
        client, db_session, orb_battle, monkeypatch, combat_server_dice):
    from services.combat_ray_sickness_service import sources
    from tests.integration.test_p3_ray_sickness import human_save_battle, spell_name
    session, caster, combat, headers, _, ward = orb_battle
    await human_save_battle(db_session, orb_battle)
    ward.level = 13
    ward.class_resources = {'indomitable_remaining': 2}
    ward.concentration = 'Bless'
    decision = await enemy_setup(db_session, orb_battle, monkeypatch, target=ward.id)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['known_spells'] = [spell_name()]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    decision.return_value.update(action_name=spell_name())
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 20, 1, 20], damage=[3])
    from services import dnd_dice
    random_calls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', random_calls)
    rolls = spy_rolls(monkeypatch)
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert waiting.json()['damage'] == 6 and waiting.json()['target_state']['new_hp'] == 94, waiting.text
    assert not waiting.json().get('pending_concentration'), waiting.text
    assert not waiting.json().get('pending_defense') and '命中附效豁免' in waiting.json()['narration']
    await refresh(db_session, ward, combat, session)
    assert ward.hp_current == 94 and not sources(ward)
    assert ward.class_resources['indomitable_remaining'] == 2
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    rider = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    next_step = await client.post(url+'/reaction', headers=headers, json=rider)
    assert next_step.status_code == 200 and next_step.json().get('pending_concentration'), next_step.text
    await refresh(db_session, ward, combat)
    assert ward.hp_current == 94 and ward.class_resources['indomitable_remaining'] == 1
    assert not sources(ward) and ward.concentration == 'Bless'
    public = (await client.get(url, headers=headers)).json()
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    assert prompt['pending_reaction_id'] != rider['pending_reaction_id']
    concentration = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    done = await client.post(url+'/reaction', headers=headers, json=concentration)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, session, combat)
    assert ward.hp_current == 94 and ward.concentration == 'Bless' and not sources(ward)
    assert ward.class_resources['indomitable_remaining'] == 0
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert rolls.count('2d8') == 1
    assert [call.args for call in random_calls.call_args_list].count((1, 20)) == 5
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    for answer in (rider, concentration):
        replay = await client.post(url+'/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
        assert_public(replay.json())


async def test_ai_single_original_injury_survives_banishment_arrival_parent(
        client, db_session, orb_battle, monkeypatch, combat_server_dice):
    from tests.integration.test_banishment_return_spells import setup
    session, caster, combat, headers, _, ward = orb_battle
    passenger, url = await setup(db_session, orb_battle)
    decision = await enemy_setup(db_session, orb_battle, monkeypatch, target=ward.id, element='thunder')
    combat_server_dice(d20=[15, 1, 1], damage=[3])
    rolls = spy_rolls(monkeypatch)
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('ai_return'), waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == passenger.id
    await refresh(db_session, ward, passenger, session, combat)
    assert ward.hp_current == 91 and passenger.hp_current == 60
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert turn_token(combat) == command['expected_turn_token']
    answer = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'decline'}
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, passenger, session, combat)
    assert ward.hp_current == 91 and passenger.hp_current == 57
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    assert rolls.count('3d8') == 1 and decision.await_count == 1
    root = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert root.status_code == 200 and not root.json().get('pending_save'), root.text
    assert root.json()['damage'] == 9
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    assert_public(root.json())


async def test_ai_rider_bardic_uses_original_save_before_separate_injury_concentration(
        client, db_session, orb_battle, monkeypatch, combat_server_dice):
    from services import dnd_dice
    from services.combat_ray_sickness_service import sources
    from tests.integration.test_p3_ray_sickness import human_save_battle, spell_name
    session, caster, combat, headers, _, ward = orb_battle
    await human_save_battle(db_session, orb_battle)
    ward.class_resources = {'indomitable_remaining': 1,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    ward.concentration = 'Bless'
    decision = await enemy_setup(db_session, orb_battle, monkeypatch, target=ward.id)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['known_spells'] = [spell_name()]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    decision.return_value.update(action_name=spell_name())
    await db_session.commit()
    combat_server_dice(d20=[15, 5, 20], damage=[3, 3, 6])
    rolls = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', rolls)
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url+'/ai-turn', headers=headers,
        json={'expected_turn_token': turn_token(combat)})
    assert waiting.status_code == 200 and waiting.json()['damage'] == 6, waiting.text
    assert not waiting.json().get('pending_concentration') and not waiting.json().get('pending_defense')
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'spell_save' and prompt['die'] == 'd6'
    assert 'save_result' not in prompt and 'continuation' not in prompt
    await refresh(db_session, ward, session)
    assert ward.hp_current == 94 and not sources(ward)
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    request = {'character_id': ward.id, 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'bardic_spell_save'}
    done = await client.post(url+'/reaction', headers=headers, json=request)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, session, combat)
    assert ward.hp_current == 94 and not sources(ward) and ward.concentration == 'Bless'
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert ward.class_resources['indomitable_remaining'] == 1
    assert session.game_state['enemies'][0]['spell_slots']['1st'] == 1
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    assert not combat.turn_states[ward.id].get('reaction_used')
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 3
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 1
    assert (await client.post(url+'/reaction', headers=headers, json=request)).json() == done.json()
    assert_public(done.json())
