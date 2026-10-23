"""A passenger's defenses resume the carrier's exact paid movement route."""
import asyncio
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from models import Character
from services.character_control_service import set_character_control
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.combat_ready_action_service import build_ready_attack_payload
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare

pytestmark = pytest.mark.integration


async def prepare_drag(client, db, battle, turn_intent, *, caster_kind='enemy', missile=False):
    session, caster, combat, headers, _, ward = battle
    url, _, source = await prepare(client, db, battle, turn_intent,
        caster_kind=caster_kind, missile=missile)
    for item in (session, caster, combat, ward):
        await db.refresh(item)
    carrier = Character(id=str(uuid4()), session_id=session.id, user_id=caster.user_id,
        is_player=False, name='Carrier', race='Human', char_class='Fighter', level=5,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 15, 'speed': 30},
        hp_current=100, conditions=[], class_resources={}, equipment={})
    db.add(carrier)
    session.game_state = {**session.game_state, 'companion_ids': [ward.id, carrier.id]}
    set_character_control(session, carrier, user_id=session.user_id)
    combat.turn_order = [combat.turn_order[0], {'character_id': carrier.id, 'name': carrier.name},
        *combat.turn_order[1:]]
    combat.current_turn_index = 1
    combat.turn_states = {**combat.turn_states, carrier.id: deepcopy(DEFAULT_TURN_STATE)}
    combat.entity_positions = {**combat.entity_positions,
        carrier.id: {'x': 8, 'y': 5}, ward.id: {'x': 8, 'y': 6}}
    ward.conditions = ['grappled']
    ward.condition_durations = {'grappled': {'source_id': carrier.id}}
    await db.commit()
    body = {'entity_id': carrier.id, 'to_x': 6, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{carrier.id}', 'request_id': str(uuid4())}
    return url, body, source, carrier


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_passenger_shield_resumes_carrier_and_hazards_once(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, missile, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle,
        combat_turn_intent, caster_kind=caster_kind, missile=missile)
    combat.grid_data = {f'{x}_6': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'}
        for x in (6, 7)}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    paused = waiting.json()
    assert paused['pending_movement'] and paused['x'] == 7 and paused['movement_used'] == 2
    assert FRAME not in str(paused) and PENDING_MOVE not in str(paused)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    assert PENDING_MOVE not in combat.turn_states.get(ward.id, {})
    frame = combat.turn_states[carrier.id][PENDING_MOVE]
    assert frame['ready_trigger_index'] == 1
    assert frame['ready_triggers'][1]['target_id'] == ward.id
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, kind)
    first, duplicate = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer)
        for _ in range(2)))
    assert first.status_code == duplicate.status_code == 200, (first.text, duplicate.text)
    assert first.json() == duplicate.json()
    result = first.json()
    assert not result['pending_movement']
    moved = result['movement_result']
    assert moved['entity_positions'][carrier.id] == {'x': 6, 'y': 5}
    assert moved['entity_positions'][ward.id] == {'x': 6, 'y': 6}
    assert moved['movement_used'] == 4
    assert len(moved['ready_action_results']) == 1
    assert not moved['opportunity_attacks']
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(ward)
    await db_session.refresh(carrier)
    await db_session.refresh(combat)
    expected = 0 if kind == 'shield' else 12 if missile else 6
    assert ward.hp_current == 96 - expected
    assert carrier.hp_current == 100
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    assert FRAME not in combat.turn_states[source]


async def test_changed_passenger_position_does_not_resume_stale_move(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice):
    _, _, combat, headers, _, ward = shield_battle
    url, body, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 9, 'y': 9}}
    await db_session.commit()
    answer = choice(ward, combat, waiting.json()['reaction_prompt'])
    rejected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 9, 'y': 9}
    assert combat.entity_positions[carrier.id] == {'x': 7, 'y': 5}
    assert ward.spell_slots == {'1st': 3} and ward.hp_current == 100


async def arm_ready_weapon(db, battle, source):
    session, caster, combat, _, _, ward = battle
    if source == caster.id:
        caster.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
        caster.concentration = None
    else:
        enemy = deepcopy(session.game_state['enemies'][0])
        enemy.update(concentration=None, attack_bonus=6, damage_dice='1d6', damage_bonus=2,
            damage_type='slashing', ability_scores={'str': 16, 'dex': 10},
            equipment={'weapons': [{'name': 'Longsword', 'equipped': True}]})
        enemy['derived'].update(attack_bonus=6, str_mod=3)
        session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {**combat.entity_positions, source: {'x': 7, 'y': 7}}
    combat.turn_states = {**combat.turn_states, source: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=source, actor_name='Readied fighter',
            target_id=ward.id, target_name=ward.name)}}
    await db.commit()


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_passenger_weapon_defense_records_actual_defender_hp(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, caster_kind, kind):
    _, _, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle,
        combat_turn_intent, caster_kind=caster_kind)
    await arm_ready_weapon(db_session, shield_battle, source)
    combat_server_dice(d20=[11], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    answer = choice(ward, combat, waiting.json()['reaction_prompt'], kind)
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200, response.text
    done = response.json()
    assert not done['pending_movement']
    moved = done['movement_result']
    attack = moved['ready_action_results'][0]
    await db_session.refresh(ward)
    await db_session.refresh(carrier)
    assert carrier.hp_current == 100
    assert attack['target_new_hp'] == ward.hp_current
    assert attack['incoming_attack']['target_state']['target_id'] == ward.id
    assert (ward.hp_current == 100) == (kind == 'shield')
    assert moved['movement_used'] == 4
    assert not moved['opportunity_attacks']
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved


@pytest.mark.parametrize('kind', ['protection', 'decline'])
async def test_guard_protects_passenger_then_passenger_can_shield(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, kind):
    from services.dnd_rules import calc_derived
    _, guard, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent)
    await arm_ready_weapon(db_session, shield_battle, source)
    guard.char_class, guard.subclass, guard.level = 'Fighter', 'Champion', 3
    guard.fighting_style = 'Protection'
    guard.derived = calc_derived('Fighter', 3, guard.ability_scores, 'Champion', fighting_style='Protection')
    guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
    combat.entity_positions = {**combat.entity_positions, guard.id: {'x': 8, 'y': 7}}
    await db_session.commit()
    combat_server_dice(d20=[11, 11], damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'ally_attack_declared' and prompt['protected_id'] == ward.id
    answer = choice(guard, combat, prompt, kind)
    protected = await client.post(url + '/reaction', headers=headers, json=answer)
    assert protected.status_code == 200, protected.text
    stage = protected.json()
    assert stage['pending_movement']
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert done.status_code == 200, done.text
    result = done.json()
    assert not result['pending_movement']
    attack = result['movement_result']['ready_action_results'][0]
    assert bool(attack['attack_result'].get('protection')) == (kind == 'protection')
    await db_session.refresh(ward)
    await db_session.refresh(carrier)
    await db_session.refresh(combat)
    assert ward.hp_current == carrier.hp_current == 100
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    assert not combat.turn_states[source].get('pending_movement_attack')
    replay = (await client.post(url + '/reaction', headers=headers, json=answer)).json()
    assert not replay['pending_movement']
    assert replay['movement_result'] == result['movement_result']


@pytest.mark.parametrize('first_target', ['carrier', 'passenger'])
async def test_multiple_participants_keep_trigger_cursor_and_single_damage(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, first_target):
    session, _, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle,
        combat_turn_intent, missile=True)
    other = carrier
    if first_target == 'passenger':
        other = Character(id=str(uuid4()), session_id=session.id, user_id=ward.user_id,
            is_player=False, name='Second passenger', race='Human', char_class='Wizard', level=5,
            ability_scores=deepcopy(ward.ability_scores), derived={'hp_max': 100, 'ac': 15, 'speed': 30},
            hp_current=100, conditions=['grappled'], condition_durations={'grappled': {'source_id': carrier.id}},
            class_resources={}, equipment={})
        db_session.add(other)
        session.game_state = {**session.game_state, 'companion_ids': [ward.id, carrier.id, other.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': other.id, 'name': other.name}]
        combat.entity_positions = {**combat.entity_positions, other.id: {'x': 8, 'y': 4}}
    other.char_class = 'Wizard'
    other.known_spells = ['护盾术']
    other.spell_slots = {'1st': 3}
    second = deepcopy(session.game_state['enemies'][0])
    second.update(id='second-mage', name='Second prepared mage')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second]}
    combat.turn_order = [*combat.turn_order, {'character_id': second['id'], 'name': second['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, second['id']: {'x': 2, 'y': 1}}
    ready = deepcopy(combat.turn_states[source]['ready_action'])
    ready.update(actor_id=second['id'], target_id=other.id, target_name=other.name)
    combat.turn_states = {**combat.turn_states, second['id']: {'ready_action': ready, 'action_used': True}}
    await db_session.commit()
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    for defender in ([carrier, ward] if first_target == 'carrier' else [ward, other]):
        prompt = waiting.json()['reaction_prompt']
        assert prompt['reactor_character_id'] == defender.id
        waiting = await client.post(url + '/reaction', headers=headers,
            json=choice(defender, combat, prompt, 'decline'))
        assert waiting.status_code == 200, waiting.text
    assert not waiting.json()['pending_movement']
    moved = waiting.json()['movement_result']
    assert len(moved['ready_action_results']) == 2 and moved['movement_used'] == 4
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(ward)
    await db_session.refresh(other)
    assert ward.hp_current == other.hp_current == 88


@pytest.mark.parametrize('after_commit', [False, True])
async def test_passenger_reaction_commit_fault_preserves_route_receipt(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, after_commit):
    _, _, combat, headers, _, ward = shield_battle
    url, body, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent, missile=True)
    combat_server_dice(damage=[3])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    answer = choice(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    from services import state_revision_service
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('passenger choice commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='passenger choice commit fault'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_movement']
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == done.json()['movement_result']
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 88
    assert combat.turn_states[carrier.id]['movement_used'] == 4


@pytest.mark.parametrize('handoff', [False, True])
async def test_passenger_guest_defends_without_control_of_carrier(client, db_session, shield_battle,
        sample_user, combat_server_dice, combat_turn_intent, monkeypatch, handoff):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, _, combat, host, _, ward = shield_battle
    url, body, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent, missile=True)
    guest = User(id=str(uuid4()), username='dragged-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=carrier.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(damage=[3])
    waiting = await client.post(url + '/move', headers=host, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert 'pending_attack_reaction' not in str(waiting.json())
    snapshot = (await client.get(url, headers=guest_headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    assert (await client.post(url + '/move', headers=guest_headers, json=body)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(FRAME not in str(data) and PENDING_MOVE not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    operator = guest_headers
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=sample_user.id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
        operator = host
    done = await client.post(url + '/reaction', headers=operator, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=operator, json=answer)).json() == done.json()
    moved = (await client.post(url + '/move', headers=host, json=body)).json()
    assert not moved['pending_movement'] and moved['movement_used'] == 4
    assert moved['entity_positions'][carrier.id] == {'x': 6, 'y': 5}


@pytest.mark.parametrize('action', ['dash', 'disengage'])
async def test_ai_carrier_retains_paid_decision_through_passenger_choice(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, action):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = shield_battle
    url, body, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent, missile=True)
    set_character_control(session, carrier, user_id=None)
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 2}, 'target': {'x': 5, 'y': 5}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': action, 'target_id': 'target', 'reason': 'fixed',
        '_planned': True, '_destination': {'x': 6, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(damage=[3])
    request = {'expected_turn_token': body['expected_turn_token']}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    finished = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert finished.status_code == 200 and finished.json()['next_turn_index'] == 2, finished.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert decision.await_count == 1 and ward.hp_current == 100
    assert combat.turn_states[carrier.id]['action_used']
    assert combat.turn_states[carrier.id]['movement_used'] == 4
    assert combat.turn_states[carrier.id]['movement_max'] == (12 if action == 'dash' else 6)
    assert PENDING_MOVE not in combat.turn_states[carrier.id]
    assert 'ai_attack_continuation' not in combat.turn_states[carrier.id]


@pytest.mark.parametrize('save_target', ['passenger', 'attacker'])
async def test_child_concentration_save_keeps_actual_hit_target(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, save_target):
    from services.dnd_rules import calc_derived
    from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
    session, caster, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle,
        combat_turn_intent, caster_kind='character')
    await arm_ready_weapon(db_session, shield_battle, source)
    defender = ward if save_target == 'passenger' else caster
    defender.char_class, defender.subclass, defender.level = 'Fighter', 'Eldritch Knight', 9
    defender.derived = {**calc_derived('Fighter', 9, defender.ability_scores, 'Eldritch Knight'),
        'hp_max': 100, 'ac': 15}
    defender.hp_current = 100
    defender.concentration = 'Bless'
    defender.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, defender, user_id=session.user_id)
    ward.known_spells = []
    if save_target == 'attacker':
        apply_armor_of_agathys_to_character(ward, spell_level=1)
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[8])
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['reactor_character_id'] == defender.id
    await db_session.refresh(ward)
    hp_after_hit = ward.hp_current
    combat_server_dice(d20=[20], damage=[8])
    done = await client.post(url + '/reaction', headers=headers, json={
        'character_id': defender.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']})
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(ward)
    await db_session.refresh(defender)
    await db_session.refresh(carrier)
    assert ward.hp_current == hp_after_hit and carrier.hp_current == 100
    attack = done.json()['movement_result']['ready_action_results'][0]
    assert attack['target_new_hp'] == hp_after_hit and attack['target_state']['target_id'] == ward.id
    assert defender.concentration == 'Bless' and defender.class_resources['indomitable_remaining'] == 0


async def test_dragged_enemy_receives_ready_attack_and_each_cell_hazard(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    session, _, combat, headers, _, ward = shield_battle
    url, body, source, carrier = await prepare_drag(client, db_session, shield_battle,
        combat_turn_intent, caster_kind='character')
    await arm_ready_weapon(db_session, shield_battle, source)
    ward.conditions, ward.condition_durations = [], {}
    prisoner = {'id': 'prisoner', 'name': 'Grappled enemy', 'hp_current': 40,
        'derived': {'hp_max': 40, 'ac': 10, 'speed': 30}, 'conditions': ['grappled'],
        'condition_durations': {'grappled': {'source_id': carrier.id}}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], prisoner]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'prisoner', 'name': prisoner['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 1, 'y': 2}, 'prisoner': {'x': 8, 'y': 6}}
    states = deepcopy(combat.turn_states)
    states[source]['ready_action'].update(target_id='prisoner', target_name=prisoner['name'])
    combat.turn_states = states
    combat.grid_data = {f'{x}_6': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'} for x in (6, 7)}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    combat_server_dice(d20=[18], damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200, done.text
    moved = done.json()
    assert not moved['pending_movement'] and moved['movement_used'] == 4
    assert moved['entity_positions']['prisoner'] == {'x': 6, 'y': 6}
    assert len(moved['ready_action_results']) == 1
    attack = moved['ready_action_results'][0]
    assert attack['target_is_enemy'] and attack['damage'] > 0
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(session)
    assert session.game_state['enemies'][-1]['hp_current'] == 40 - attack['damage'] - 4


async def test_forced_passenger_does_not_provoke_own_opportunity_attack(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent):
    session, _, combat, headers, _, _ = shield_battle
    url, body, source, _ = await prepare_drag(client, db_session, shield_battle, combat_turn_intent)
    # Adjacent only to the passenger before the first square; carrier is always
    # outside reach. Neither creature has a Ready declaration in this case.
    foe = deepcopy(session.game_state['enemies'][0])
    foe.update(concentration=None, attack_bonus=6, damage_dice='1d6', damage_type='slashing')
    session.game_state = {**session.game_state, 'enemies': [foe]}
    combat.turn_states = {key: value for key, value in combat.turn_states.items() if key != source}
    combat.entity_positions = {**combat.entity_positions, source: {'x': 9, 'y': 7}}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[6])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200, done.text
    assert not done.json()['opportunity_attacks'] and not done.json()['pending_movement']
    await db_session.refresh(combat)
    assert not combat.turn_states.get(source, {}).get('reaction_used')


async def test_monster_carrier_resumes_after_human_passenger_shield(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = shield_battle
    url, _, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent, missile=True)
    monster = {'id': 'monster-carrier', 'name': 'Enemy carrier', 'hp_current': 100,
        'derived': {'hp_max': 100, 'ac': 15, 'speed': 30}, 'conditions': [], 'speed': 30}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], monster]}
    combat.turn_order = [combat.turn_order[0], {'character_id': monster['id'], 'name': monster['name'], 'is_enemy': True},
        *combat.turn_order[2:]]
    positions = {key: value for key, value in combat.entity_positions.items() if key != carrier.id}
    combat.entity_positions = {**positions, monster['id']: {'x': 8, 'y': 5}}
    combat.turn_states = {**combat.turn_states, monster['id']: deepcopy(DEFAULT_TURN_STATE)}
    ward.condition_durations = {'grappled': {'source_id': monster['id']}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'disengage', 'target_id': caster.id, 'reason': 'fixed',
        '_planned': True, '_destination': {'x': 6, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(damage=[3])
    request = {'expected_turn_token': '1:1:monster-carrier'}
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    finished = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert finished.status_code == 200 and finished.json()['next_turn_index'] == 2, finished.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert decision.await_count == 1 and ward.hp_current == 100
    assert combat.entity_positions[monster['id']] == {'x': 6, 'y': 5}
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 6}
    assert combat.turn_states[monster['id']]['movement_used'] == 4


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_rescue_passenger_triggers_ready_spell_without_own_reaction(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, caster_kind):
    from services.dnd_rules import default_death_saves
    _, _, combat, headers, _, ward = shield_battle
    url, body, _, carrier = await prepare_drag(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=caster_kind, missile=True)
    ward.hp_current = 0
    ward.conditions = ['unconscious', 'prone']
    ward.condition_durations = {}
    ward.death_saves = default_death_saves(stable=True)
    await db_session.commit()
    started = await client.post(url + '/action', headers=headers, json={
        'entity_id': carrier.id, 'combat_id': combat.id, 'expected_turn_token': body['expected_turn_token'],
        'request_id': str(uuid4()), 'action_text': 'rescue_drag', 'target_id': ward.id})
    assert started.status_code == 200, started.text
    combat_server_dice(damage=[3])
    done = await post_with_ready_release(client, url, '/move', headers=headers, json=body)
    assert done.status_code == 200, done.text
    result = done.json()
    assert not result['pending_movement'] and result['movement_used'] == 4
    assert result['entity_positions'][ward.id] == {'x': 6, 'y': 6}
    assert len(result['ready_action_results']) == 1 and result['ready_action_results'][0]['damage'] == 12
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == result
    await db_session.refresh(ward)
    assert ward.hp_current == 0 and ward.death_saves['failures'] == 1 and not ward.death_saves['stable']
    assert ward.spell_slots == {'1st': 3}
