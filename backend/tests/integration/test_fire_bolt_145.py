"""Fire Bolt creature casts through original commands and paid continuations."""
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration
NAME = '火焰射线'


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


async def configure(db, battle, *, level=5, target='target'):
    session, caster, combat, _, _ = battle[:5]
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, level
    caster.derived = {**calc_derived('Wizard', level, caster.ability_scores), 'hp_max': 100}
    caster.hp_current = 100
    caster.cantrips = [NAME]
    caster.known_spells = caster.prepared_spells = []
    caster.spell_slots = {'1st': 3}
    caster.equipment = {}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 5, 'y': 5}, target: {'x': 8, 'y': 5}}
    await db.commit()


def spy_dice(monkeypatch):
    from services import dnd_dice
    spy = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', spy)
    return spy


def assert_public(response):
    for private in ('single_attack', 'single_damage', 'single_cast_snapshot', 'fire_bolt_damage_snapshot'):
        assert private not in response.text, response.text


async def cast(client, battle, *, target='target'):
    session, caster, combat, headers, _ = battle[:5]
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json={
        'caster_id': caster.id, 'spell_name': NAME, 'spell_level': 0, 'target_ids': [target],
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert prepared.status_code == 200, prepared.text
    assert prepared.json().get('attack_roll') is None
    assert_public(prepared)
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert result.status_code == 200, result.text
    return url, request, result


@pytest.mark.parametrize('level,attack,immune,damage', [
    (1, 15, False, 3), (5, 15, False, 6), (11, 15, False, 9), (17, 15, False, 12),
    (17, 20, False, 24), (5, 1, False, 0), (5, 15, True, 0)])
async def test_creature_growth_critical_miss_and_fire_immunity(client, db_session, spell_battle,
        combat_server_dice, monkeypatch, level, attack, immune, damage):
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle, level=level)
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'immunities': ['fire'] if immune else []}]}
    await db_session.commit()
    combat_server_dice(d20=[attack], damage=[3])
    rolls = spy_dice(monkeypatch)
    url, request, result = await cast(client, spell_battle)
    assert result.json()['damage'] == damage, result.text
    assert_public(result)
    await refresh(db_session, session, caster, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage
    assert caster.spell_slots == {'1st': 3} and combat.turn_states[caster.id]['action_used']
    assert not session.game_state['enemies'][0].get('condition_durations')
    count = 1 + sum(level >= threshold for threshold in (5, 11, 17))
    assert rolls.call_count == 1 + (0 if attack == 1 else count * (2 if attack == 20 else 1))
    before = deepcopy((session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision))
    calls = rolls.call_count
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == result.json()
    snapshot = await client.get(url, headers=headers)
    assert_public(snapshot)
    await refresh(db_session, session, caster, combat)
    assert before == (session.game_state, caster.spell_slots, combat.turn_states, session.combat_revision)
    assert rolls.call_count == calls


@pytest.mark.parametrize('kind', ['enemy', 'companion'])
async def test_ai_creature_cantrip_has_saved_growth_and_no_slot_cost(client, db_session, spell_battle,
        combat_server_dice, monkeypatch, kind):
    from services import ai_combat_agent
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle, level=11)
    target = 'target'
    if kind == 'enemy':
        caster.cantrips = []
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'cantrips': [NAME], 'level': 11, 'spell_slots': {'1st': 2},
            'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}}]}
        combat.current_turn_index = 1
        target = caster.id
    else:
        set_character_control(session, caster, user_id=None)
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': target, 'spell_level': 0, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    result = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert result.status_code == 200 and result.json()['dice_result']['type'] == 'ai_spell', result.text
    assert result.json()['dice_result']['spell']['name'] == NAME
    assert result.json()['dice_result']['dice']['base_roll']['notation'] == '3d10'
    await refresh(db_session, session, caster, combat)
    assert (caster.hp_current if kind == 'enemy' else session.game_state['enemies'][0]['hp_current']) == 91
    assert caster.spell_slots == {'1st': 3}
    if kind == 'enemy':
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
    assert rolls.call_count == 4 and decision.await_count == 1
    assert_public(result)
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 409
    assert rolls.call_count == 4 and decision.await_count == 1


async def test_shield_then_absorb_keeps_original_growth_and_root_receipt(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, target=ward.id)
    ward.known_spells = ['Shield', 'Absorb Elements']
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url, parent, waiting = await cast(client, shield_battle, target=ward.id)
    assert waiting.json()['pending_defense'] and rolls.call_count == 1, waiting.text
    await refresh(db_session, combat, caster, ward)
    pending = combat.turn_states[caster.id]['pending_spell']
    assert pending['single_cast_snapshot']['spell']['fire_bolt_damage_snapshot']['character_level'] == 5
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_attack_bonus': 99}
    await db_session.commit()
    from services.spell_service import spell_service
    monkeypatch.setattr(spell_service, 'resolve_damage', lambda *_a, **_k: pytest.fail('live generic damage'))
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    decline = choice(ward, combat, prompt, 'decline')
    waiting = await client.post(url+'/reaction', headers=headers, json=decline)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    assert rolls.call_count == 3
    absorb = choice(ward, combat, prompt, 'absorb_elements')
    done = await client.post(url+'/reaction', headers=headers, json=absorb)
    assert done.status_code == 200 and not done.json().get('pending_save'), done.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 97 and ward.spell_slots == {'1st': 2}
    assert caster.spell_slots == {'1st': 3} and combat.turn_states[caster.id]['action_used']
    for body in (decline, absorb):
        replay = await client.post(url+'/reaction', headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
        assert_public(replay)
    root = await client.post(url+'/spell-confirm', headers=headers, json=parent)
    assert root.status_code == 200 and root.json()['damage'] == 3, root.text
    assert rolls.call_count == 3


async def test_ready_release_uses_declared_growth_despite_live_level_and_catalog(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.spell_service import SPELL_REGISTRY
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, target=ward.id)
    ward.known_spells = []
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id,
        'trigger': 'target_moves', 'spell_name': NAME, 'spell_level': 0,
        'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    await refresh(db_session, combat)
    ready = combat.turn_states[caster.id]['ready_action']
    assert ready['single_cast_snapshot']['spell']['damage_dice'] == '2d10'
    caster.level = 17
    caster.derived = {**caster.derived, 'spell_attack_bonus': 99}
    await db_session.commit()
    monkeypatch.setitem(SPELL_REGISTRY, NAME, {**SPELL_REGISTRY[NAME], 'damage_dice': '99d10',
        'cantrip_scale': {'1': '99d10'}})
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, combat)
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert done.status_code == 200 and not done.json().get('pending_movement'), done.text
    await refresh(db_session, ward, caster, combat)
    assert ward.hp_current == 94 and caster.spell_slots == {'1st': 3}
    assert combat.turn_states[caster.id]['reaction_used'] and rolls.call_count == 3
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    assert_public(replay)
    assert rolls.call_count == 3


@pytest.mark.parametrize('saved_kind', ['new', 'missing', 'legacy', 'blocked'])
async def test_ai_paid_hit_keeps_new_snapshot_or_original_legacy_path(client, db_session,
        shield_battle, combat_server_dice, monkeypatch, saved_kind):
    from services import ai_combat_agent
    from services.spell_service import spell_service
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, target=ward.id)
    caster.cantrips = []
    ward.known_spells = ['Shield', 'Absorb Elements']
    set_character_control(session, ward, user_id=caster.user_id)
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'cantrips': [NAME], 'level': 5, 'spell_slots': {'1st': 2},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}}]}
    combat.current_turn_index = 2
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': ward.id, 'spell_level': 0, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[10 if saved_kind == 'blocked' else 15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    parent = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=parent)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    await refresh(db_session, session, ward, combat)
    state = deepcopy(combat.turn_states)
    saved = state['target']['ai_spell_continuation']['hit_resolution']
    assert saved['spell_data']['fire_bolt_damage_snapshot']['character_level'] == 5
    if saved_kind in {'missing', 'legacy'}:
        saved['spell_data'].pop('fire_bolt_damage_snapshot')
    if saved_kind == 'legacy':
        # Explicit legacy fixture: retain its old saved attack/level/identity,
        # but it predates the single-policy marker and frozen growth field.
        saved.pop('single_attack')
        saved['spell_data']['damage_dice'] = '1d10'
        saved['spell_data'].pop('damage_type')
    combat.turn_states = state
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'level': 17}]}
    await db_session.commit()
    legacy_damage = Mock(wraps=spell_service.resolve_damage)
    monkeypatch.setattr(spell_service, 'resolve_damage', legacy_damage)
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    decline = choice(ward, combat, prompt, 'shield' if saved_kind == 'blocked' else 'decline')
    before = deepcopy((combat.turn_states, session.game_state, session.combat_revision, ward.hp_current, ward.spell_slots))
    resumed = await client.post(url+'/reaction', headers=headers, json=decline)
    if saved_kind == 'missing':
        assert resumed.status_code == 409, resumed.text
        await refresh(db_session, combat, session, ward)
        assert before == (combat.turn_states, session.game_state, session.combat_revision, ward.hp_current, ward.spell_slots)
        assert rolls.call_count == 1 and legacy_damage.call_count == 0
        return
    assert resumed.status_code == 200, resumed.text
    if saved_kind == 'new':
        assert resumed.json().get('pending_save'), resumed.text
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert prompt['resolution_stage'] == 'before_damage'
        absorb = choice(ward, combat, prompt, 'absorb_elements')
        final = await client.post(url+'/reaction', headers=headers, json=absorb)
        assert final.status_code == 200 and not final.json().get('pending_save'), final.text
        assert legacy_damage.call_count == 0
        expected_hp, expected_slots = 97, {'1st': 2}
    elif saved_kind == 'legacy':
        assert not resumed.json().get('pending_save'), resumed.text
        assert legacy_damage.call_count == 1
        assert legacy_damage.call_args.kwargs['character_level'] == 5
        expected_hp, expected_slots = 94, {'1st': 3}
    else:
        assert not resumed.json().get('pending_save'), resumed.text
        state = resumed.json()['target_state']
        assert state['new_hp'] == 100 and state['damage'] == 0
        assert state['spell_slots'] == {'1st': 2} and 'shield_spell' in state['conditions']
        assert legacy_damage.call_count == 0
        expected_hp, expected_slots = 100, {'1st': 2}
    await refresh(db_session, session, ward, combat)
    assert ward.hp_current == expected_hp and ward.spell_slots == expected_slots
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
    root = await client.post(url+'/ai-turn', headers=headers, json=parent)
    if saved_kind == 'legacy':
        # Legacy Shield-only AI parents keep their pre-single old-turn boundary.
        assert root.status_code == 409, root.text
        assert (await client.post(url+'/reaction', headers=headers, json=decline)).json() == resumed.json()
    else:
        assert root.status_code == 200 and not root.json().get('pending_save'), root.text
    assert_public(root)
    assert rolls.call_count == (1 if saved_kind == 'blocked' else 3) and decision.await_count == 1


async def test_enemy_ready_uses_original_growth_and_movement_parent(client, db_session,
        shield_battle, combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.combat_spell_resolution_service import build_spell_resolution_context
    from services.combat_single_spell_service import bind_fire_bolt_damage
    from services.spell_service import spell_service
    session, caster, combat, headers, _, mover = shield_battle
    await configure(db_session, shield_battle, target=mover.id)
    mover.known_spells = ['Absorb Elements']
    set_character_control(session, mover, user_id=caster.user_id)
    ready = build_ready_spell_payload(actor_id='target', actor_name='Fire mage',
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=0,
        trigger_match='any_movement', slot_already_consumed=True, slot_key=None, slots_remaining=None)
    ready.update(single_spell_policy=1, character_level=5)
    derived = {'hp_max': 100, 'ac': 10, 'spell_attack_bonus': 7, 'spell_save_dc': 15}
    ready['single_cast_snapshot'] = {'spell': bind_fire_bolt_damage(spell_service.get(NAME), 5),
        'derived': deepcopy(derived), 'spell_context': build_spell_resolution_context(derived)}
    session.game_state = {**session.game_state, 'enemies': [{
        'id': 'target', 'name': 'Fire mage', 'hp_current': 100, 'level': 17,
        'cantrips': [NAME], 'spell_slots': {'1st': 2},
        'derived': {**derived, 'spell_attack_bonus': -99}, 'conditions': [],
        'concentration': build_ready_spell_concentration_name(NAME)}]}
    combat.current_turn_index = 1
    combat.turn_states = {**(combat.turn_states or {}), 'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 4, 'y': 8}}
    await db_session.commit()
    monkeypatch.setattr(spell_service, 'resolve_damage', lambda *_a, **_k: pytest.fail('live generic damage'))
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    waiting = await client.post(url+'/move', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][mover.id]['pending_attack_reaction']
    assert prompt['resolution_stage'] == 'before_damage'
    answer = choice(mover, combat, prompt, 'absorb_elements')
    final = await client.post(url+'/reaction', headers=headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    root = await client.post(url+'/move', headers=headers, json=command)
    assert root.status_code == 200 and not root.json().get('pending_movement'), root.text
    assert root.json()['ready_action_results'][0]['damage'] == 3
    await refresh(db_session, session, mover, combat)
    assert mover.hp_current == 97 and mover.spell_slots == {'1st': 2}
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
    assert combat.turn_states['target']['reaction_used'] and rolls.call_count == 3
    assert_public(root)


async def test_new_marked_prepare_missing_snapshot_rejects_before_dice_or_payment(client,
        db_session, spell_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _ = spell_battle
    await configure(db_session, spell_battle)
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json={
        'caster_id': caster.id, 'spell_name': NAME, 'spell_level': 0, 'target_ids': ['target'],
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert prepared.status_code == 200 and rolls.call_count == 0, prepared.text
    await refresh(db_session, session, caster, combat)
    states = deepcopy(combat.turn_states)
    pending = states[caster.id]['pending_spell']
    assert pending['single_attack']['hit_id']
    pending.pop('single_cast_snapshot')
    combat.turn_states = states
    await db_session.commit()
    before = deepcopy((combat.turn_states, session.game_state, session.combat_revision, caster.spell_slots))
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert result.status_code == 409, result.text
    await refresh(db_session, session, caster, combat)
    assert before == (combat.turn_states, session.game_state, session.combat_revision, caster.spell_slots)
    assert rolls.call_count == 0
