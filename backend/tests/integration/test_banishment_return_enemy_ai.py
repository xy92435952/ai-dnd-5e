"""Enemy AI retains its paid hit across defenses, concentration and arrivals."""
from copy import deepcopy
from uuid import uuid4
import asyncio
import importlib
from unittest.mock import Mock

import pytest

from models import Character
from services.combat_banishment_service import begin_banishment
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(db, battle, *, defense=False, concentration=False, enemy_caster=False, position=None):
    session, hero, combat, headers, _ = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 13
    hero.ability_scores = {'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10}
    hero.derived = {**calc_derived('Fighter', 13, hero.ability_scores), 'hp_max': 30, 'ac': 14}
    hero.class_resources = {'indomitable_remaining': int(concentration)}
    hero.known_spells = ['Hellish Rebuke', *(['Shield'] if defense else [])]
    hero.concentration = 'Banishment'
    passenger = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id,
        name='Returning fighter', char_class='Fighter', race='Human', level=13, hp_current=60,
        is_player=True, ability_scores=hero.ability_scores,
        derived={**hero.derived, 'hp_max': 60}, class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db.add(passenger)
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': passenger.id, 'name': passenger.name, 'is_player': True}]
    position = position or {'x': 10, 'y': 8}
    combat.entity_positions = {**combat.entity_positions, passenger.id: position}
    combat.grid_data = {f'{position["x"]}_{position["y"]}': {'type': 'hazard', 'label': 'Return fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_dc': 12, 'save_ability': 'dex', 'no_damage_on_save': True}}
    if enemy_caster:
        hero.concentration = None
        session.game_state = {**session.game_state, 'enemies': [{**enemy, 'concentration': 'Banishment'}
            for enemy in session.game_state['enemies']]}
    await db.flush()
    await begin_banishment(db, session=session, combat=combat, caster_id='enemy' if enemy_caster else hero.id,
        target_ids=[passenger.id], spell_level=4, cast_id='enemy-hit-return')
    await db.commit()
    return f'/game/combat/{session.id}', {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}, passenger


@pytest.mark.parametrize('defense', [False, True])
@pytest.mark.parametrize('concentration', [False, True])
async def test_enemy_hit_waits_for_arrivals_before_rebuke_and_next_hit(client, db_session, incoming_battle,
        combat_server_dice, defense, concentration):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, defense=defense, concentration=concentration)
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    response = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    current = response.json()
    earlier = []
    for enabled in (defense, concentration):
        if not enabled:
            continue
        command = choice(hero, combat, current['reaction_prompt'], 'decline')
        if current['reaction_prompt'].get('trigger') != 'failed_saving_throw':
            command['target_id'] = 'enemy'
        earlier.append(command)
        response = await client.post(url+'/reaction', headers=headers, json=command)
        assert response.status_code == 200, response.text
        current = response.json()
    if not current.get('reaction_prompt'):
        response = await client.post(url+'/ai-turn', headers=headers, json=body)
        assert response.status_code == 200, response.text
        current = response.json()
    await db_session.refresh(combat)
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert current['ai_return'] and not current['ai_return_complete']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    first_damage = 30-hero.hp_current
    assert first_damage > 0 and current['damage'] == first_damage
    assert hero.concentration is None and hero.spell_slots['1st'] == 3
    assert turn_token(combat) == body['expected_turn_token']
    assert decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == current
    snapshot = (await client.get(url, headers=headers)).json()
    assert '_ai_incoming_return' not in str(snapshot) and 'ai_weapon_origin' not in str(snapshot)
    hazard = choice(passenger, combat, current['reaction_prompt'], 'decline')
    reply = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert reply.status_code == 200 and reply.json()['ai_turn_resumable'], reply.text
    await db_session.refresh(passenger)
    assert passenger.hp_current == 55
    rebuke = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert rebuke.status_code == 200, rebuke.text
    assert any(item['type'] == 'hellish_rebuke' for item in rebuke.json()['reaction_prompt']['options'])
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == rebuke.json()
    rebuke_command = choice(hero, combat, rebuke.json()['reaction_prompt'], 'hellish_rebuke')
    rebuke_command['target_id'] = 'enemy'
    combat_server_dice(d20=[1, 15], damage=[2, 2, 4])
    reply = await client.post(url+'/reaction', headers=headers, json=rebuke_command)
    assert reply.status_code == 200, reply.text
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['ai_return_complete'], final.text
    await db_session.refresh(hero)
    assert final.json()['damage'] == 30-hero.hp_current and hero.hp_current < 30-first_damage
    assert hero.spell_slots['1st'] == 2 and decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final.json()
    for command in [*earlier, hazard, rebuke_command]:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text


@pytest.mark.parametrize('phase', ['defense', 'concentration', 'arrival', 'rebuke', 'finish'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_enemy_return_command_recovers_faults(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, phase, after_commit):
    from api.combat import ai_turn_attack
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, defense=True, concentration=True)
    rolls = Mock(wraps=ai_turn_attack.svc.resolve_melee_attack)
    monkeypatch.setattr(ai_turn_attack.svc, 'resolve_melee_attack', rolls)

    async def request(stage, endpoint, payload, *, d20, damage):
        module = importlib.import_module('api.combat.ai_turn' if stage in {'arrival', 'finish'} else
            'services.combat_concentration_decision_service' if stage == 'concentration' else 'api.combat.reactions')
        commit = module.commit_revisioned
        async def fault(db, session, **kwargs):
            if after_commit:
                await commit(db, session, **kwargs)
            raise RuntimeError('enemy return transaction fault')
        combat_server_dice(d20=d20, damage=damage)
        if stage == phase:
            monkeypatch.setattr(module, 'commit_revisioned', fault)
            with pytest.raises(RuntimeError, match='enemy return transaction fault'):
                await client.post(url+endpoint, headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(d20=d20, damage=damage)
        reply = await client.post(url+endpoint, headers=headers, json=payload)
        assert reply.status_code == 200, reply.text
        return reply.json()

    combat_server_dice(d20=[15], damage=[6])
    start = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert start.status_code == 200, start.text
    defense = {**choice(hero, combat, start.json()['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    current = await request('defense', '/reaction', defense, d20=[1], damage=[5])
    concentration = choice(hero, combat, current['reaction_prompt'], 'decline')
    await request('concentration', '/reaction', concentration, d20=[1], damage=[5])
    current = await request('arrival', '/ai-turn', body, d20=[1], damage=[5])
    hazard = choice(passenger, combat, current['reaction_prompt'], 'decline')
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=hazard) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    current = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()
    rebuke = {**choice(hero, combat, current['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'enemy'}
    await request('rebuke', '/reaction', rebuke, d20=[1], damage=[2])
    final = await request('finish', '/ai-turn', body, d20=[15], damage=[4])
    assert final['ai_return_complete'] and final['damage'] == 10
    assert decision.await_count == 1 and rolls.call_count == (3 if phase == 'finish' and not after_commit else 2)
    for entity in (hero, passenger, session):
        await db_session.refresh(entity)
    assert hero.hp_current == 20 and hero.spell_slots['1st'] == 2 and passenger.hp_current == 55
    assert session.game_state['enemies'][0]['hp_current'] == 96
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final
    for command in (defense, concentration, hazard, rebuke):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text


async def test_armor_retaliation_kills_ai_before_return_and_remaining_attack(client, db_session, incoming_battle,
        combat_server_dice):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, enemy_caster=True)
    hero.class_resources = {**hero.class_resources, 'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 1} for e in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and not first.json()['combat_over'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    reply = await client.post(url+'/reaction', headers=headers,
        json=choice(passenger, combat, first.json()['reaction_prompt'], 'decline'))
    assert reply.status_code == 200, reply.text
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['outcome'] == 'victory', final.text
    assert final.json()['ai_return_complete'] and final.json()['damage'] == 6
    for entity in (hero, passenger, session):
        await db_session.refresh(entity)
    assert hero.hp_current == 29 and hero.spell_slots['1st'] == 3 and passenger.hp_current == 55
    assert not session.combat_active and decision.await_count == 1
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == final.json()


async def test_return_ready_consumes_reaction_before_rebuke(client, db_session, incoming_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, position={'x': 7, 'y': 5})
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    combat.turn_states = {hero.id: {'ready_action': build_ready_attack_payload(actor_id=hero.id,
        actor_name=hero.name, target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    release = choice(hero, combat, ready.json()['reaction_prompt'], 'ready_attack')
    release['target_id'] = passenger.id
    combat_server_dice(d20=[12], damage=[4])
    hit = await client.post(url+'/reaction', headers=headers, json=release)
    assert hit.status_code == 200, hit.text
    shield = {**choice(passenger, combat, hit.json()['reaction_prompt'], 'shield'), 'target_id': hero.id}
    resolved = await client.post(url+'/reaction', headers=headers, json=shield)
    assert resolved.status_code == 200 and resolved.json()['ai_turn_resumable'], resolved.text
    combat_server_dice(d20=[15], damage=[4])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['ai_return_complete'] and not final.json()['reaction_prompt'], final.text
    for entity in (hero, passenger):
        await db_session.refresh(entity)
    assert hero.hp_current == 20 and hero.spell_slots['1st'] == 3
    assert passenger.hp_current == 55 and passenger.spell_slots['1st'] == 0 and decision.await_count == 1
    for command in (hazard, release, shield):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text


async def test_rebuke_causes_second_return_before_ai_continues(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    second = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='Second return',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=True,
        ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived),
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(second)
    session.game_state = {**session.game_state, 'companion_ids': [passenger.id, second.id],
        'enemies': [{**enemy, 'concentration': 'Banishment'} for enemy in session.game_state['enemies']]}
    combat.turn_order = [*combat.turn_order, {'character_id': second.id, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, second.id: {'x': 11, 'y': 8}}
    combat.grid_data = {**combat.grid_data, '11_8': deepcopy(combat.grid_data['10_8'])}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id='enemy',
        target_ids=[second.id], spell_level=4, cast_id='enemy-rebuke-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard1 = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=hazard1)).status_code == 200
    rebuke_prompt = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()['reaction_prompt']
    rebuke = {**choice(hero, combat, rebuke_prompt, 'hellish_rebuke'), 'target_id': 'enemy'}
    combat_server_dice(d20=[1, 1, 1], damage=[2, 2, 5])
    reply = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert reply.status_code == 200, reply.text
    waiting = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['reaction_prompt']['reactor_character_id'] == second.id
    assert waiting.json()['damage'] == 6
    assert len(waiting.json()['banishment_return']['hazards']) == 1
    hazard2 = choice(second, combat, waiting.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=hazard2)).status_code == 200
    combat_server_dice(d20=[15], damage=[4])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['ai_return_complete'], final.text
    assert final.json()['damage'] == 10 and len(final.json()['banishment_return']['hazards']) == 2
    for entity in (hero, passenger, second):
        await db_session.refresh(entity)
    assert (hero.hp_current, passenger.hp_current, second.hp_current) == (20, 55, 55)
    assert hero.spell_slots['1st'] == 2 and decision.await_count == 1
    for command in (hazard1, rebuke, hazard2):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['ai_return_complete'], replay.text


async def test_enemy_return_driver_handoff_keeps_private_reactions(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime, timedelta
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, defense=True)
    guest = User(id=str(uuid4()), username=f'enemy-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    # Additional party identity persists independently of which user operates it.
    passenger.is_player = False
    set_character_control(session, passenger, user_id=hero.user_id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    defense = {**choice(hero, combat, first.json()['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    assert (await client.post(url+'/reaction', headers=headers, json=defense)).status_code == 200
    host.last_seen_at = now-timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).status_code == 403
    first_return = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert first_return.status_code == 200 and first_return.json()['reaction_prompt'] is None, first_return.text
    await db_session.refresh(combat)
    hazard = choice(passenger, combat, combat.turn_states[passenger.id]['pending_indomitable'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=hazard)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).status_code == 200
    rebuke_wait = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert rebuke_wait.status_code == 200 and not rebuke_wait.json()['reaction_prompt'], rebuke_wait.text
    await db_session.refresh(combat)
    rebuke = {**choice(hero, combat, combat.turn_states[hero.id]['pending_attack_reaction'], 'hellish_rebuke'), 'target_id': 'enemy'}
    assert (await client.post(url+'/reaction', headers=guest_headers, json=rebuke)).status_code == 403
    combat_server_dice(d20=[1, 15], damage=[2, 2, 4])
    assert (await client.post(url+'/reaction', headers=headers, json=rebuke)).status_code == 200
    final = await client.post(url+'/ai-turn', headers=guest_headers, json=body)
    assert final.status_code == 200 and final.json()['ai_return_complete'] and final.json()['damage'] == 10, final.text
    assert decision.await_count == 1
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets and any(packet.get('banishment_return') for packet in packets)
    assert all(all(key not in str(packet) for key in ('_ai_incoming_return', 'incoming_summary',
        'ai_weapon_origin', 'ai_return_key', 'return_summary', '_banishment_return_command')) for packet in packets)


async def test_second_hit_defense_and_declined_rebuke_preserve_first_hit(client, db_session, incoming_battle,
        combat_server_dice):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle, defense=True)
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    initial = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()
    defense1 = {**choice(hero, combat, initial['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    assert (await client.post(url+'/reaction', headers=headers, json=defense1)).status_code == 200
    arrival = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()
    hazard = choice(passenger, combat, arrival['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).status_code == 200
    first_rebuke = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()
    rebuke1 = {**choice(hero, combat, first_rebuke['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    assert (await client.post(url+'/reaction', headers=headers, json=rebuke1)).status_code == 200
    combat_server_dice(d20=[15], damage=[4])
    second_hit = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert second_hit.status_code == 200 and second_hit.json()['damage'] == 6, second_hit.text
    defense2 = {**choice(hero, combat, second_hit.json()['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    result = await client.post(url+'/reaction', headers=headers, json=defense2)
    assert result.status_code == 200 and result.json()['reaction_prompt'], result.text
    rebuke2 = {**choice(hero, combat, result.json()['reaction_prompt'], 'decline'), 'target_id': 'enemy'}
    assert (await client.post(url+'/reaction', headers=headers, json=rebuke2)).status_code == 200
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 10 and done.json()['ai_return_complete'], done.text
    await db_session.refresh(hero)
    assert hero.hp_current == 20 and hero.spell_slots['1st'] == 3 and decision.await_count == 1
    for command in (defense1, hazard, rebuke1, defense2, rebuke2):
        reply = await client.post(url+'/reaction', headers=headers, json=command)
        assert reply.status_code == 200 and reply.json()['ai_return_complete'], reply.text


@pytest.mark.parametrize('fault_after_commit', [None, False, True])
async def test_lethal_rebuke_finishes_ai_receipt_before_combat_deletion(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, fault_after_commit):
    session, hero, combat, headers, decision = incoming_battle
    url, body, passenger = await setup(db_session, incoming_battle)
    session.game_state = {**session.game_state, 'enemies': [{**enemy, 'hp_current': 4}
        for enemy in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).status_code == 200
    waiting = (await client.post(url+'/ai-turn', headers=headers, json=body)).json()
    rebuke = {**choice(hero, combat, waiting['reaction_prompt'], 'hellish_rebuke'), 'target_id': 'enemy'}
    module = importlib.import_module('api.combat.reactions')
    commit = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if fault_after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('lost lethal return response')
    combat_server_dice(d20=[1], damage=[2])
    if fault_after_commit is not None:
        monkeypatch.setattr(module, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='lost lethal return response'):
            await client.post(url+'/reaction', headers=headers, json=rebuke)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        if not fault_after_commit:
            combat_server_dice(d20=[1], damage=[2])
    result = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert result.status_code == 200 and result.json()['outcome'] == 'victory', result.text
    assert result.json()['ai_return_complete']
    done = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['ai_return_complete'] and done.json()['combat_over'], done.text
    assert done.json()['damage'] == 6 and done.json()['combat'] is None and not done.json()['reaction_prompt']
    assert (await client.post(url+'/ai-turn', headers=headers, json=body)).json() == done.json()
    assert (await client.post(url+'/reaction', headers=headers, json=rebuke)).json() == result.json()
    replay = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert replay.status_code == 200 and replay.json()['ai_return_complete'] and replay.json()['combat_over'], replay.text
    for entity in (hero, session):
        await db_session.refresh(entity)
    assert hero.hp_current == 24 and hero.spell_slots['1st'] == 2 and not session.combat_active
    assert decision.await_count == 1
