"""Paid weapon hits resume their actual arrivals before remaining damage triggers."""
import asyncio
from copy import deepcopy
from unittest.mock import Mock

from sqlalchemy import select

import pytest

from services.combat_banishment_service import begin_banishment, LEDGER_KEY
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_active_concentration import concentration_battle  # noqa: F401
from tests.integration.test_active_damage_reactions import damage_battle, roll_damage  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, battle, *, concentration_choice=True, mode='hazard', enemy_caster=False):
    session, returned, combat, headers, caster, source, _ = battle
    from services.combat_concentration_end_service import end_concentration_for_character
    await end_concentration_for_character(db, session, caster)
    caster.concentration = None if enemy_caster else 'Banishment'
    if enemy_caster:
        session.game_state = {**session.game_state, 'enemies': [{**enemy,
            'concentration': 'Banishment', 'hp_current': 100} for enemy in session.game_state['enemies']]}
    caster.class_resources = {'indomitable_remaining': int(concentration_choice)}
    returned.level, returned.hp_current = 13, 60
    returned.derived = {**calc_derived('Fighter', 13, returned.ability_scores), 'hp_max': 60, 'ac': 15}
    returned.class_resources = {'indomitable_remaining': 2, 'native_plane': 'astral'}
    position = deepcopy(combat.entity_positions[returned.id])
    cell = f'{position["x"]}_{position["y"]}'
    combat.grid_data = {**combat.grid_data, cell: {'type': 'hazard', 'label': 'Return fire',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'half_on_save': True}}
    if mode == 'rebuke':
        caster.known_spells, caster.spell_slots = ['Hellish Rebuke'], {'1st': 1}
    if mode == 'ready':
        from services.combat_ready_action_service import build_ready_attack_payload
        combat.turn_states = {**combat.turn_states, caster.id: {'ready_action': build_ready_attack_payload(
            actor_id=caster.id, actor_name=caster.name, target_id=returned.id, target_name=returned.name, is_ranged=False)}}
    await begin_banishment(db, session=session, combat=combat, caster_id='enemy' if enemy_caster else caster.id,
        target_ids=[returned.id], spell_level=4, cast_id='active-return')
    await db.commit()
    return f'/game/combat/{session.id}', headers


@pytest.mark.parametrize('concentration_choice', [False, True])
@pytest.mark.parametrize('mode', ['hazard', 'ready', 'rebuke'])
async def test_active_damage_and_saves_keep_parent_through_returns(client, db_session, concentration_battle,
        combat_server_dice, concentration_choice, mode):
    session, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=concentration_choice, mode=mode)
    before = turn_token(combat)
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, damage_request = await roll_damage(client, concentration_battle)
    damage_dice, damage = first['damage_rolls'], first['total_damage']
    responses = []
    current = first
    if concentration_choice:
        assert current['reaction_prompt']['reactor_character_id'] == caster.id
        answer = choice(caster, combat, current['reaction_prompt'], 'decline')
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
        responses.append(answer)
        current = reply.json()
    assert current['reaction_prompt']['reactor_character_id'] == returned.id, current
    await db_session.refresh(caster)
    await db_session.refresh(returned)
    await db_session.refresh(combat)
    assert caster.hp_current == 30 - damage and caster.concentration is None
    assert returned.hp_current == 60 and turn_token(combat) == before
    assert current['banishment_return']['pending_reaction_id'] == current['reaction_prompt']['pending_reaction_id']
    assert '_banishment_return_command' not in str(current) and 'attack_aftermath' not in str(current)
    hazard = choice(returned, combat, current['reaction_prompt'], 'decline')
    answers = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=hazard) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in answers), [reply.text for reply in answers]
    assert answers[0].json() == answers[1].json()
    responses.append(hazard)
    current = answers[0].json()
    await db_session.refresh(returned)
    assert returned.hp_current == 55
    if mode != 'hazard':
        assert current['reaction_prompt']['reactor_character_id'] == caster.id, current
        options = [item['type'] for item in current['reaction_prompt']['options']]
        assert ('ready_attack' if mode == 'ready' else 'hellish_rebuke') in options
        followup = choice(caster, combat, current['reaction_prompt'], 'decline')
        reply = await client.post(url+'/reaction', headers=headers, json=followup)
        assert reply.status_code == 200, reply.text
        responses.append(followup)
        current = reply.json()
    assert not current['reaction_prompt'] and not current['combat_over'], current
    await db_session.refresh(combat)
    assert turn_token(combat) == before and combat.turn_states[source.id]['attacks_made'] == 1
    assert '_banishment_return_command' not in combat.grid_data
    assert not any(row.get('pending_active_aftermath') for row in combat.turn_states.values())
    assert combat.grid_data[LEDGER_KEY]['casts']['active-return']['targets'][returned.id]['return_event']['status'] == 'complete'
    for endpoint, request in [('/damage-roll', damage_request), *[('/reaction', answer) for answer in responses]]:
        replay = await client.post(url+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json()['pending_save'] and replay.json()['banishment_return']['hazards'][0]['rolled_damage'] == 5
        assert not replay.json()['combat']['reaction_pending']
        if endpoint == '/damage-roll':
            assert replay.json()['damage_rolls'] == damage_dice and replay.json()['total_damage'] == damage


@pytest.mark.parametrize('objective', [False, True, 'lethal_return'])
async def test_automatic_victory_and_objective_wait_for_final_hit_returns(client, db_session,
        concentration_battle, combat_server_dice, objective):
    from models import CombatState
    session, returned, combat, _, caster, source, body = concentration_battle
    # Kill the actual concentrating enemy. Winning by killing an unrelated
    # enemy now transfers the still-active spell to the world instead.
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False,
        enemy_caster=objective != 'lethal_return')
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 8, 'y': 5}}
    body['target_id'] = 'enemy'
    if objective:
        combat.round_number = 2
        body['expected_turn_token'] = turn_token(combat)
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'return-test',
            'participant_ids': [returned.id if objective == 'lethal_return' else source.id],
            'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'hold', 'title': '守住出口', 'kind': 'hold_rounds', 'rounds': 1,
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    if objective == 'lethal_return':
        body['target_id'] = caster.id
        returned.hp_current = 1
        returned.derived = {**returned.derived, 'hp_max': 3}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, request = await roll_damage(client, concentration_battle)
    assert first['reaction_prompt']['reactor_character_id'] == returned.id and not first['combat_over']
    await db_session.refresh(session)
    assert session.combat_active and not session.game_state.get('last_encounter_result')
    answer = choice(returned, combat, first['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_failed' if objective == 'lethal_return' else
        'objective_success' if objective else 'victory')
    await db_session.refresh(session)
    await db_session.refresh(returned)
    assert not session.combat_active and returned.hp_current == (0 if objective == 'lethal_return' else 55)
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    state = deepcopy(session.game_state)
    if objective:
        assert state['last_encounter_result']['reward_ids'] == ([] if objective == 'lethal_return' else ['loot_gold_0'])
    for endpoint, payload in [('/damage-roll', request), ('/reaction', answer)]:
        replay = await client.post(url+endpoint, headers=headers, json=payload)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text
    await db_session.refresh(session)
    assert session.game_state == state


@pytest.mark.parametrize('phase', ['damage', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_fault_retries_paid_attack_and_return_without_duplicate_costs(client, db_session,
        concentration_battle, combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import attack_rolls
    from services import state_revision_service, combat_attack_damage_service
    from tests.integration.test_active_hit_confirmation import attack
    _, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False)
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first = await attack(client, concentration_battle)
    body = {'pending_attack_id': first['pending_attack_id']}
    rolled = Mock(wraps=combat_attack_damage_service.roll_pending_damage)
    monkeypatch.setattr(combat_attack_damage_service, 'roll_pending_damage', rolled)
    path, request = '/damage-roll', body
    if phase == 'return':
        damage = await client.post(url+path, headers=headers, json=body)
        assert damage.status_code == 200, damage.text
        request = choice(returned, combat, damage.json()['reaction_prompt'], 'decline')
        path = '/reaction'
    module = attack_rolls if phase == 'damage' else state_revision_service
    original = module.commit_revisioned
    async def fault(db, session, **options):
        if after_commit:
            await original(db, session, **options)
        raise RuntimeError('active return commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='active return commit fault'):
        await client.post(url+path, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    if phase == 'damage' and not after_commit:
        combat_server_dice(d20=[1, 1], damage=[8, 5])
    replay = await client.post(url+path, headers=headers, json=request)
    assert replay.status_code == 200, replay.text
    if phase == 'damage':
        done = await client.post(url+'/reaction', headers=headers,
            json=choice(returned, combat, replay.json()['reaction_prompt'], 'decline'))
        assert done.status_code == 200, done.text
    await db_session.refresh(returned)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    root = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert root.status_code == 200 and not root.json()['reaction_prompt'], root.text
    assert caster.hp_current == 30 - root.json()['total_damage'] and returned.hp_current == 55
    assert combat.turn_states[source.id]['attacks_made'] == 1
    assert rolled.call_count == (2 if phase == 'damage' and not after_commit else 1)


async def test_defense_then_concentration_then_return_and_rebuke_keep_all_receipts(client, db_session,
        concentration_battle, combat_server_dice):
    _, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, mode='rebuke')
    caster.class_resources = {**caster.class_resources, 'superiority_dice_remaining': 4, 'maneuvers_known': ['parry']}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, body = await roll_damage(client, concentration_battle)
    origins = []
    prompt = first['reaction_prompt']
    for actor in (caster, caster, returned, caster):
        assert prompt['reactor_character_id'] == actor.id, prompt
        answer = choice(actor, combat, prompt, 'decline')
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
        origins.append(answer)
        prompt = reply.json()['reaction_prompt']
    assert prompt is None
    for endpoint, req in [('/damage-roll', body), *[('/reaction', answer) for answer in origins]]:
        replay = await client.post(url+endpoint, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['banishment_return']['hazards'][0]['rolled_damage'] == 5


async def test_actual_ready_shield_after_return_keeps_original_attack_dice(client, db_session,
        concentration_battle, combat_server_dice):
    _, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False, mode='ready')
    returned.known_spells, returned.spell_slots = ['Shield'], {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, body = await roll_damage(client, concentration_battle)
    arrival = choice(returned, combat, first['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200, second.text
    launch = choice(caster, combat, second.json()['reaction_prompt'], 'ready_attack')
    combat_server_dice(d20=[10], damage=[3])
    third = await client.post(url+'/reaction', headers=headers, json=launch)
    assert third.status_code == 200 and third.json()['reaction_prompt'], third.text
    shield = choice(returned, combat, third.json()['reaction_prompt'], 'shield')
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(returned)
    assert returned.hp_current == 55 and returned.spell_slots['1st'] == 1
    for endpoint, req in [('/damage-roll', body), *[('/reaction', r) for r in (arrival, launch, shield)]]:
        replay = await client.post(url+endpoint, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        if endpoint == '/damage-roll':
            assert replay.json()['damage_rolls'] == first['damage_rolls']


async def test_rebuke_after_return_can_cause_another_return_in_the_same_damage_command(client, db_session,
        concentration_battle, combat_server_dice):
    session, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False, mode='rebuke')
    source.concentration = 'Banishment'
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'class_resources': {'native_plane': 'astral'}}]}
    position = combat.entity_positions['enemy']
    combat.grid_data = {**combat.grid_data, f'{position["x"]}_{position["y"]}': {
        'type': 'hazard', 'label': 'Second return fire', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=source.id,
        target_ids=['enemy'], spell_level=4, cast_id='second-return')
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, body = await roll_damage(client, concentration_battle)
    arrival = choice(returned, combat, first['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    rebuke = choice(caster, combat, second.json()['reaction_prompt'], 'hellish_rebuke')
    combat_server_dice(d20=[1, 1], damage=[4, 4, 3])
    done = await client.post(url+'/reaction', headers=headers, json=rebuke)
    saves = []
    for _ in range(2):
        assert done.status_code == 200 and done.json()['reaction_prompt'], done.text
        decline = choice(source, combat, done.json()['reaction_prompt'], 'decline')
        saves.append(decline)
        done = await client.post(url+'/reaction', headers=headers, json=decline)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    await db_session.refresh(source)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert source.concentration is None and caster.spell_slots['1st'] == 0
    for endpoint, request in [('/damage-roll', body), *[('/reaction', r) for r in (arrival, rebuke, *saves)]]:
        replay = await client.post(url+endpoint, headers=headers, json=request)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        hazards = replay.json()['banishment_return']['hazards']
        assert [row['target_id'] for row in hazards] == [returned.id, 'enemy']
        assert hazards[0]['rolled_damage'] == 5
        if endpoint == '/damage-roll':
            assert replay.json()['damage_rolls'] == first['damage_rolls']


async def test_return_hazard_control_handoff_keeps_original_attacker_receipt_private(client, db_session,
        concentration_battle, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False)
    guest = User(id=str(uuid4()), username='active-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    returned.user_id, returned.is_player = guest.id, True
    set_character_control(session, returned, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=source.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=returned.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[session.user_id, guest.id]))
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first, body = await roll_damage(client, concentration_battle)
    assert not first['reaction_prompt'] and first['banishment_return']['pending_reaction_id'] is None
    assert (await client.post(url+'/damage-roll', headers=guest_headers, json=body)).status_code == 403
    snapshot = await client.get(url, headers=guest_headers)
    prompt = snapshot.json()['turn_states'][returned.id]['pending_indomitable']
    assert prompt['pending_reaction_id'] not in str(first)
    answer = choice(returned, combat, prompt, 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, returned, user_id=session.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    replay = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and all('_banishment_return_command' not in str(packet) and 'attack_aftermath' not in str(packet)
        and 'return_event_id' not in str(packet) for packet in packets)


async def test_legacy_action_replays_same_paid_damage_through_return(client, db_session,
        concentration_battle, combat_server_dice):
    _, returned, combat, _, caster, source, attack_body = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False)
    body = {key: attack_body[key] for key in ('request_id', 'combat_id', 'expected_turn_token', 'entity_id', 'target_id')}
    body['action_text'] = '攻击'
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    first = await client.post(url+'/action', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    answer = choice(returned, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    replay = await client.post(url+'/action', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    assert replay.json()['damage_rolls'] == first.json()['damage_rolls']
    await db_session.refresh(combat)
    assert combat.turn_states[source.id]['attacks_made'] == 1


async def test_weapon_die_choice_receipt_follows_return_ready(client, db_session,
        concentration_battle, combat_server_dice):
    from tests.integration.test_weapon_dice_choice import equip
    _, returned, combat, _, caster, source, _ = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False, mode='ready')
    equip(source)
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[1, 2, 5])
    first, body = await roll_damage(client, concentration_battle)
    assert first['reaction_prompt']['trigger'] == 'weapon_damage_dice'
    keep = choice(source, combat, first['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=keep)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    arrival = choice(returned, combat, second.json()['reaction_prompt'], 'decline')
    third = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert third.status_code == 200 and third.json()['reaction_prompt'], third.text
    ready = choice(caster, combat, third.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=ready)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    for endpoint, req in [('/damage-roll', body), *[('/reaction', r) for r in (keep, arrival, ready)]]:
        replay = await client.post(url+endpoint, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert replay.json()['banishment_return']['hazards'][0]['rolled_damage'] == 5
        if req is keep:
            assert replay.json()['weapon_dice_choice']['rolls'] == [1, 2]


async def test_return_ready_completion_offers_original_maneuver_movement(client, db_session,
        concentration_battle, combat_server_dice):
    session, returned, combat, _, caster, source, attack_body = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False, mode='ready')
    source.subclass = 'Battle Master'
    source.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['maneuvering']}
    source.derived = calc_derived('Fighter', source.level, source.ability_scores, 'Battle Master')
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 3, 5])
    hit = await client.post(url+'/attack-roll', headers=headers, json=attack_body)
    assert hit.status_code == 200 and hit.json()['reaction_prompt'], hit.text
    maneuver = {**choice(source, combat, hit.json()['reaction_prompt'], 'maneuvering_attack'), 'target_id': source.id}
    chosen = await client.post(url+'/reaction', headers=headers, json=maneuver)
    assert chosen.status_code == 200, chosen.text
    body = {'pending_attack_id': hit.json()['pending_attack_id']}
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    arrival = choice(returned, combat, first.json()['reaction_prompt'], 'decline')
    second = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert second.status_code == 200 and second.json()['reaction_prompt'], second.text
    ready = choice(caster, combat, second.json()['reaction_prompt'], 'decline')
    third = await client.post(url+'/reaction', headers=headers, json=ready)
    assert third.status_code == 200 and third.json()['pending_movement'], third.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][source.id]['pending_maneuver_move']
    move = choice(source, combat, prompt, 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=move)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for endpoint, req in [('/damage-roll', body), *[('/reaction', r) for r in (arrival, ready, move)]]:
        replay = await client.post(url+endpoint, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(source)
    assert source.class_resources['superiority_dice_remaining'] == 2


async def test_return_hazard_completion_offers_smite_once(client, db_session,
        concentration_battle, combat_server_dice):
    _, returned, combat, _, _, source, attack_body = concentration_battle
    url, headers = await setup(db_session, concentration_battle, concentration_choice=False, enemy_caster=True)
    source.char_class, source.subclass, source.level = 'Paladin', 'Devotion', 4
    source.derived = calc_derived('Paladin', 4, source.ability_scores, 'Devotion')
    source.spell_slots, source.class_resources = {'1st': 2}, {}
    source.known_spells = []
    combat.entity_positions = {**combat.entity_positions, source.id: {'x': 6, 'y': 4}}
    await db_session.commit()
    combat_server_dice(d20=[10, 1, 1], damage=[8, 5])
    hit = await client.post(url+'/attack-roll', headers=headers, json={**attack_body, 'target_id': 'enemy'})
    assert hit.status_code == 200 and hit.json()['hit'], hit.text
    body = {'pending_attack_id': hit.json()['pending_attack_id']}
    first = await client.post(url+'/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['reaction_prompt'], first.text
    assert not first.json()['can_smite']
    arrival = choice(returned, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=arrival)
    assert done.status_code == 200 and done.json()['can_smite'], done.text
    snapshot = (await client.get(url, headers=headers)).json()
    smite = snapshot['turn_states'][source.id]['pending_smite']
    for endpoint, req in [('/damage-roll', body), ('/reaction', arrival)]:
        replay = await client.post(url+endpoint, headers=headers, json=req)
        assert replay.status_code == 200 and replay.json()['can_smite'], replay.text
    assert (await client.get(url, headers=headers)).json()['turn_states'][source.id]['pending_smite'] == smite
    await db_session.refresh(source)
    assert source.spell_slots['1st'] == 2
