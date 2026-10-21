"""Riposte is a paid reaction attack after one actual, saved melee miss."""
import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn, react, legendary_battle, legendary_hit  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, level=10):
    session, hero, combat, _, _ = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', level
    hero.derived = {**calc_derived('Fighter', level, hero.ability_scores, hero.subclass), 'hp_max': 30, 'ac': 14}
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.known_spells, hero.prepared_spells, hero.concentration = [], [], None
    hero.class_resources = {'maneuvers_known': ['riposte'], 'superiority_dice_remaining': 3}
    combat.turn_states = {**combat.turn_states, hero.id: {'action_used': True, 'bonus_action_used': True,
        'attacks_made': 2, 'attacks_max': 2, 'reaction_used': False}}
    await db.commit()


@pytest.mark.parametrize('kind,level', [('hit', 3), ('hit', 10), ('hit', 18), ('miss', 10), ('critical', 10), ('resistance', 10), ('immune', 10), ('kill', 10)])
async def test_riposte_costs_once_and_preserves_own_attack_budget(client, db_session, incoming_battle, combat_server_dice, kind, level):
    session, hero, combat, headers, decision = incoming_battle
    await prepare(db_session, incoming_battle, level)
    enemy = {**session.game_state['enemies'][0]}
    if kind in {'resistance', 'immune'}: enemy['resistances' if kind == 'resistance' else 'immunities'] = ['slashing']
    if kind == 'kill': enemy['hp_current'] = 1
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    prompt = first['reaction_prompt']
    assert prompt['trigger'] == 'melee_attack_missed' and not first['attack_result']['hit']
    await db_session.refresh(combat)
    assert combat.turn_states['enemy']['ai_attack_continuation']['attacks_completed'] == 1
    assert (await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers)).status_code == 409
    combat_server_dice(d20=[1 if kind == 'miss' else 20 if kind == 'critical' else 15], damage=[4, 3] if kind == 'resistance' else [3])
    response = await react(client, incoming_battle, prompt, 'riposte')
    assert response.status_code == 200, response.text
    result = response.json()
    assert (await react(client, incoming_battle, prompt, 'riposte')).json() == result
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 30
    effect = result['reaction_effect']
    assert effect['attack']['hit'] == (kind != 'miss')
    if kind != 'miss':
        assert effect['riposte']['faces'] == (8 if level < 10 else 10 if level < 18 else 12)
        assert effect['riposte']['count'] == (2 if kind == 'critical' else 1)
        assert effect['riposte']['total'] == (6 if kind == 'critical' else 3)
        expected = 0 if kind == 'immune' else effect['raw_damage'] // 2 if kind == 'resistance' else effect['raw_damage']
        assert effect['damage'] == expected
        if kind == 'resistance':
            assert effect['raw_damage'] == 10 and expected == 5  # (7 weapon + 3 die) / 2, not 7/2 + 3/2.
    else:
        assert effect['damage'] == 0 and effect['riposte'] is None
    assert result['turn_state']['action_used'] and result['turn_state']['bonus_action_used']
    assert result['turn_state']['attacks_made'] == 2 and result['turn_state']['reaction_used']
    assert result['turn_state']['attacks_max'] == 2
    assert 'pending_riposte' not in result['turn_state']
    assert result['combat_over'] == (kind == 'kill')
    if kind != 'kill':
        assert session.game_state['enemies'][0]['hp_current'] == 100 - effect['damage']
        combat_server_dice(d20=[1], damage=[3])
        rest = await ai_turn(client, incoming_battle)
        assert not rest.get('reaction_prompt')
        assert decision.await_count == 1


async def test_decline_preserves_resources_and_next_miss_has_new_trigger(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, headers, decision = incoming_battle
    await prepare(db_session, incoming_battle)
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    declined = await react(client, incoming_battle, first['reaction_prompt'], 'decline')
    assert declined.status_code == 200, declined.text
    second = await ai_turn(client, incoming_battle)
    assert second['reaction_prompt']['pending_reaction_id'] != first['reaction_prompt']['pending_reaction_id']
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'decline')).json() == declined.json()
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'riposte')).status_code == 409
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert not combat.turn_states[hero.id]['reaction_used']
    assert decision.await_count == 1


@pytest.mark.parametrize('kind', ['hit', 'ranged', 'empty', 'used', 'unknown', 'self', 'far', 'incapacitated', 'charmed'])
async def test_ineligible_miss_does_not_offer_riposte(db_session, incoming_battle, kind):
    from services.combat_riposte_service import offer_riposte
    session, hero, combat, _, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    if kind == 'empty': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if kind == 'unknown': hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['parry']}
    if kind == 'used': combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': True}}
    if kind == 'far': combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 8, 'y': 5}}
    if kind == 'incapacitated': hero.conditions = ['incapacitated']
    if kind == 'charmed':
        hero.conditions = ['charmed']
        hero.condition_durations = {'charmed': {'source_id': 'enemy'}}
    prompt = await offer_riposte(db_session, session, combat, hero,
        attacker_id=hero.id if kind == 'self' else 'enemy', attacker_name='Attacker',
        attack={'hit': kind == 'hit'}, is_ranged=kind == 'ranged')
    assert prompt is None


async def test_legendary_melee_miss_allows_one_riposte(client, db_session, legendary_battle, combat_server_dice, boss_window_intent):
    _, hero, combat, _, _ = legendary_battle
    await prepare(db_session, legendary_battle)
    combat_server_dice(d20=[1], damage=[3])
    missed = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert missed['reaction_prompt']['trigger'] == 'melee_attack_missed'
    combat_server_dice(d20=[15], damage=[3])
    response = await react(client, legendary_battle, missed['reaction_prompt'], 'riposte')
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['damage'] > 0
    assert (await react(client, legendary_battle, missed['reaction_prompt'], 'riposte')).json() == response.json()


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_riposte_commit_fault_keeps_hit_resource_and_receipt_atomic(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage):
    from services import combat_riposte_service
    session, hero, combat, _, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    original = combat_riposte_service.commit_revisioned
    async def fail(db, current_session, **kwargs):
        if stage == 'after_commit': await original(db, current_session, **kwargs)
        raise RuntimeError('riposte commit fault')
    monkeypatch.setattr(combat_riposte_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='riposte commit fault'):
        await react(client, incoming_battle, first['reaction_prompt'], 'riposte')
    monkeypatch.setattr(combat_riposte_service, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if stage == 'before_commit' else 2)
    assert bool(combat.turn_states[hero.id].get('pending_riposte')) == (stage == 'before_commit')
    if stage == 'before_commit': assert session.game_state['enemies'][0]['hp_current'] == 100
    recovered = await react(client, incoming_battle, first['reaction_prompt'], 'riposte')
    assert recovered.status_code == 200, recovered.text
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'riposte')).json() == recovered.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - recovered.json()['reaction_effect']['damage']
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_riposte_private_prompt_and_control_transfer(client, db_session, incoming_battle, combat_server_dice, monkeypatch, sample_user):
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, host, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    guest = User(id=str(uuid4()), username='riposte-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert by_user[guest.id]['reaction_prompt'] is None
    assert 'pending_riposte' not in by_user[guest.id]['combat']['turn_states'][hero.id]
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    body = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'riposte',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
    assert (await client.post(url + '/reaction', headers=guest_headers, json=body)).status_code == 403
    assert (await client.post(url + '/reaction', headers=host, json={**body, 'target_id': 'other'})).status_code == 409
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=body)).status_code == 403
    snap = (await client.get(url, headers=guest_headers)).json()
    assert snap['turn_states'][hero.id]['pending_riposte']['pending_reaction_id'] == body['pending_reaction_id']
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/reaction', headers=guest_headers, json=body)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/reaction', headers=host, json=body)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest_headers, json=body)).json() == response.json()


async def test_riposte_revalidates_reach_using_the_weapon_actually_held(client, db_session, incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 4, 'y': 5}}
    await db_session.commit()
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'riposte')).status_code == 409
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    # The weapon actually held determines reach, not the original attacker's reach.
    hero.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await react(client, incoming_battle, first['reaction_prompt'], 'riposte')
    assert response.status_code == 200, response.text


async def test_old_maneuver_button_cannot_spend_riposte_without_a_miss(db_session, incoming_battle):
    from services.combat_maneuver_service import resolve_maneuver, CombatManeuverError
    session, hero, combat, _, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    combat.current_turn_index = 1
    with pytest.raises(CombatManeuverError, match='反应提示'):
        await resolve_maneuver(db_session, session=session, combat=combat, maneuver_name='riposte', target_id='enemy')
    assert hero.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('source,kind', [('opportunity', 'riposte'), ('opportunity', 'decline'),
    ('opportunity', 'kill'), ('ready', 'riposte'), ('ready', 'decline'), ('ready', 'kill')])
async def test_movement_miss_waits_then_resumes_same_move_once(client, db_session, incoming_battle, combat_server_dice, source, kind):
    from tests.integration.test_movement_incoming_reactions import prepare as prepare_move
    from tests.integration.test_ready_incoming_reactions import prepare_ready
    session, hero, combat, headers, _ = incoming_battle
    body = await (prepare_move(db_session, incoming_battle) if source == 'opportunity' else prepare_ready(db_session, incoming_battle))
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['riposte']}
    if kind == 'kill': session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first_response = await client.post(url + '/move', headers=headers, json=body)
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first['pending_movement'] and first['reaction_prompt']['trigger'] == 'melee_attack_missed'
    assert first['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == first
    combat_server_dice(d20=[15], damage=[3])
    result_response = await react(client, incoming_battle, first['reaction_prompt'], 'decline' if kind == 'decline' else 'riposte')
    assert result_response.status_code == 200, result_response.text
    result = result_response.json()
    assert not result['pending_movement']
    assert result['combat_over'] == (kind == 'kill')
    assert result['entity_positions'][hero.id] == {'x': body['to_x'], 'y': body['to_y']}
    moved = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert not moved['pending_movement']
    assert moved['movement_used'] == (2 if source == 'opportunity' else 1)
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'decline' if kind == 'decline' else 'riposte')).json() == result
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if kind == 'decline' else 3)
    assert hero.hp_current == 30


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_readied_miss_counterattack_and_parent_move_commit_together(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage):
    from tests.integration.test_ready_incoming_reactions import prepare_ready
    from services import state_revision_service
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['riposte']}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=body)
    assert first.status_code == 200, first.text
    original = state_revision_service.commit_revisioned
    async def fail(db, current_session, **kwargs):
        if stage == 'after_commit': await original(db, current_session, **kwargs)
        raise RuntimeError('riposte move commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='riposte move commit fault'):
        await react(client, incoming_battle, first.json()['reaction_prompt'], 'riposte')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (4 if stage == 'before_commit' else 3)
    assert bool(combat.turn_states[hero.id].get('pending_movement_continuation')) == (stage == 'before_commit')
    if stage == 'before_commit': assert session.game_state['enemies'][0]['hp_current'] == 100
    response = await react(client, incoming_battle, first.json()['reaction_prompt'], 'riposte')
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    assert (await react(client, incoming_battle, first.json()['reaction_prompt'], 'riposte')).json() == response.json()
    moved = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert moved['movement_used'] == 1 and not moved['pending_movement']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - response.json()['reaction_effect']['damage']


async def test_exhausted_saved_riposte_can_still_be_declined(client, db_session, incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    await prepare(db_session, incoming_battle)
    combat_server_dice(d20=[1], damage=[3])
    first = await ai_turn(client, incoming_battle)
    await db_session.refresh(hero)
    hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    await db_session.commit()
    assert (await react(client, incoming_battle, first['reaction_prompt'], 'riposte')).status_code == 409
    declined = await react(client, incoming_battle, first['reaction_prompt'], 'decline')
    assert declined.status_code == 200, declined.text
    assert 'pending_riposte' not in declined.json()['turn_state']
    assert not declined.json()['turn_state']['reaction_used']
