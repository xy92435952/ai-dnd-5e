"""Real spell commands must preserve object identity and creature separation."""
from copy import deepcopy
from uuid import uuid4
import pytest

from schemas.gameplay import WorldEntity
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from services.combat_death_save_service import turn_token
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_fire_bolt_145 import configure, cast, refresh, spy_dice

pytestmark = pytest.mark.integration
OBJECT = 'authored-wooden-chest'


async def object_battle(db, battle, *, carried=False, threshold=0, hidden=False):
    await configure(db, battle)
    session, caster, combat, _, _ = battle[:5]
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'room'}}
    state = read_gameplay_state(session)
    state.world.entities[OBJECT] = WorldEntity.model_validate({'id': OBJECT, 'kind': 'object',
        'name': '木箱', 'location_id': 'room', 'visibility': {'scope': 'dm' if hidden else 'party'},
        'object_combat': {'material': 'wood', 'ac': 15, 'hp_max': 30, 'hp_current': 30,
            'flammable': True, 'worn_or_carried': carried, 'damage_threshold': threshold}})
    write_gameplay_state(session, state)
    combat.grid_data = {**combat.grid_data, '_object_bindings': {'version': 1, 'location_id': 'room',
        'plane': plane_of(None, session), 'object_ids': [OBJECT], 'positions': {OBJECT: {'x': 8, 'y': 5}},
        'geometry_revisions': {OBJECT: 0}}}
    await db.commit()


@pytest.mark.parametrize('attack,carried,threshold,damage,burning', [
    (15, False, 0, 6, True), (15, True, 0, 6, False),
    (15, False, 10, 0, True), (1, False, 0, 0, False), (20, False, 0, 12, True)])
async def test_object_attack_damage_ignition_and_replay(client, db_session, spell_battle,
        combat_server_dice, monkeypatch, attack, carried, threshold, damage, burning):
    await object_battle(db_session, spell_battle, carried=carried, threshold=threshold)
    session, caster, combat, headers, _ = spell_battle
    old_enemies = deepcopy(session.game_state['enemies'])
    combat_server_dice(d20=[attack], damage=[3])
    rolls = spy_dice(monkeypatch)
    url, request, response = await cast(client, spell_battle, target=OBJECT)
    result = response.json()
    assert result['damage'] == damage and result['target_new_hp'] == 30-damage, result
    assert result['target_state']['target_kind'] == 'object'
    assert result['target_state']['burning'] is burning
    assert not result.get('pending_save') and not result.get('reaction_prompt')
    await refresh(db_session, session, caster, combat)
    profile = read_gameplay_state(session).world.entities[OBJECT].object_combat
    assert profile.hp_current == 30-damage and profile.burning is burning
    assert session.game_state['enemies'] == old_enemies and caster.hp_current == 100
    assert caster.spell_slots == {'1st': 3} and combat.turn_states[caster.id]['action_used']
    assert OBJECT not in combat.entity_positions
    count = rolls.call_count
    replay = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert replay.json() == result and rolls.call_count == count
    view = await client.get(url, headers=headers)
    assert view.json()['objects'][0]['burning'] is burning
    for private in ('object_combat', '_object_bindings', 'fire_bolt_object_plan', 'fire_bolt_object_damage', 'fire_bolt_damage_snapshot'):
        assert private not in view.text and private not in response.text


async def test_private_object_rejects_before_dice_cost_and_no_position_leak(client, db_session,
        spell_battle, monkeypatch):
    await object_battle(db_session, spell_battle, hidden=True)
    session, caster, combat, headers, _ = spell_battle
    rolls = spy_dice(monkeypatch)
    url = f'/game/combat/{session.id}'
    view = await client.get(url, headers=headers)
    assert view.json()['objects'] == [] and OBJECT not in view.text
    request = {'caster_id': caster.id, 'spell_name': '火焰射线', 'spell_level': 0,
        'target_ids': [OBJECT], 'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    response = await client.post(url+'/spell-roll', headers=headers, json=request)
    assert response.status_code == 400 and rolls.call_count == 0, response.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'1st': 3} and not combat.turn_states.get(caster.id, {}).get('action_used')


async def test_unpaid_object_invalidated_before_confirmation_has_zero_cost(client, db_session,
        spell_battle, monkeypatch):
    await object_battle(db_session, spell_battle)
    session, caster, combat, headers, _ = spell_battle
    url = f'/game/combat/{session.id}'
    before = await client.post(url+'/spell-roll', headers=headers, json={'caster_id': caster.id,
        'spell_name': '火焰射线', 'spell_level': 0, 'target_ids': [OBJECT],
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert before.status_code == 200, before.text
    await db_session.refresh(session)
    world = read_gameplay_state(session)
    world.world.entities[OBJECT].state['departed'] = True
    write_gameplay_state(session, world)
    await db_session.commit()
    rolls = spy_dice(monkeypatch)
    result = await client.post(url+'/spell-confirm', headers=headers,
        json={'pending_spell_id': before.json()['pending_spell_id']})
    assert result.status_code == 200 and result.json()['cancelled'] and rolls.call_count == 0, result.text
    await refresh(db_session, caster, combat)
    assert not combat.turn_states[caster.id]['action_used'] and caster.spell_slots == {'1st': 3}


async def test_ready_trigger_creature_is_not_the_object_victim(client, db_session, shield_battle,
        combat_server_dice, monkeypatch):
    from services.character_control_service import set_character_control
    from tests.ready_trigger_helpers import post_with_ready_release
    session, caster, combat, headers, _, ward = shield_battle
    await object_battle(db_session, shield_battle)
    ward.known_spells = ['Shield', 'Absorb Elements']
    set_character_control(session, ward, user_id=caster.user_id)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 4}}
    original_hp = ward.hp_current
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    declared = await client.post(url+'/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'spell', 'target_id': ward.id, 'spell_target_id': OBJECT,
        'trigger': 'target_moves', 'spell_name': '火焰射线', 'spell_level': 0,
        'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)})
    assert declared.status_code == 200, declared.text
    await refresh(db_session, combat)
    ready = combat.turn_states[caster.id]['ready_action']
    assert ready['target_id'] == ward.id and ready['spell_target_id'] == OBJECT
    caster.level = 17
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await refresh(db_session, combat)
    combat_server_dice(d20=[15], damage=[3])
    rolls = spy_dice(monkeypatch)
    move = {'entity_id': ward.id, 'to_x': 7, 'to_y': 4, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    result = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    await refresh(db_session, session, caster, ward, combat)
    profile = read_gameplay_state(session).world.entities[OBJECT].object_combat
    assert profile.hp_current == 24 and profile.burning
    assert ward.hp_current == original_hp and ward.spell_slots == {'1st': 3}
    assert caster.spell_slots == {'1st': 3} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used'] and rolls.call_count == 3
    replay = await client.post(url+'/move', headers=headers, json=move)
    assert replay.status_code == 200 and rolls.call_count == 3, replay.text
