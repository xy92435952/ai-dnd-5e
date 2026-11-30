"""Opportunity Precision interrupts the original enemy move before leaving reach."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from tests.opportunity_trigger_helpers import post_ai_with_opportunity_release, accept_opportunity

from services.character_control_service import set_character_control
from services.combat_movement_precision_service import FRAME, PROMPT
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ai_enemy_movement import setup_enemy_move

pytestmark = pytest.mark.integration


def make_master(session, actor, level=10):
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', level
    actor.ability_scores = {**actor.ability_scores, 'str': 16, 'dex': 14}
    actor.derived = calc_derived('Fighter', level, actor.ability_scores, actor.subclass)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.known_spells = []
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    set_character_control(session, actor, user_id=session.user_id)


async def prepare(client, db, battle, intent, monkeypatch, *, primary=False, level=10, action='dash'):
    session, hero, combat, headers, _, ward = battle
    url, request, decision = await setup_enemy_move(client, db, battle, intent, monkeypatch, action, ready=False)
    actor = hero if primary else ward
    make_master(session, actor, level)
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 6}}
    if primary:
        # Move toward the other party member, passing the primary player's reach.
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 5, 'y': 5}}
        decision.return_value = {**decision.return_value, 'target_id': ward.id}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['ac'] = 20
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db.commit()
    return session, actor, combat, headers, url, request, decision


def choice(actor, combat, prompt, kind='precision_attack'):
    return {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id']}


@pytest.mark.parametrize('primary', [False, True])
@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
async def test_precision_keeps_original_dice_and_movement_until_decision(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, primary, level, die):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, primary=primary, level=level)
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll' and prompt['attack_source'] == 'opportunity'
    assert '借机攻击' in prompt['context'] and '原反应已消耗' in prompt['context']
    assert prompt['reactor_character_id'] == actor.id
    assert FRAME not in str(first.json())
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    original = deepcopy(prompt['attack_result'])
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 1
    assert combat.turn_states[actor.id]['reaction_used'] and actor.class_resources['superiority_dice_remaining'] == 3
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id][PROMPT]['attack_result'] == original
    assert FRAME not in str(snapshot)
    assert (await post_ai_with_opportunity_release(client, url, headers=headers, json=request)).status_code == 409
    # A resumed attack must never ask for this new d20.
    combat_server_dice(d20=[1], damage=[5, 3])
    command = choice(actor, combat, prompt)
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in responses), [reply.text for reply in responses]
    assert responses[0].json() == responses[1].json()
    response = responses[0].json()
    assert not response['pending_movement']
    attacks = response['movement_result']['opportunity_attacks']
    assert len(attacks) == 1 and attacks[0]['damage'] == 6
    roll = attacks[0]['attack_result']
    assert roll['d20'] == original['d20'] == 10 and roll['attack_total'] == original['attack_total'] + 5
    assert roll['precision_attack']['die'] == die and response['dice_roll']['result'] == 5
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response
    combat_server_dice(d20=[2], damage=[1])
    done = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 0, done.text
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert FRAME not in combat.turn_states[actor.id] and PROMPT not in combat.turn_states[actor.id]


@pytest.mark.parametrize('kind,bonus', [('decline', 5), ('precision_attack', 1)])
async def test_missing_attack_finishes_without_reaction_refund(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, bonus):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    combat_server_dice(d20=[20], damage=[bonus])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, first.json()['reaction_prompt'], kind))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert actor.class_resources['superiority_dice_remaining'] == (3 if kind == 'decline' else 2)
    assert combat.turn_states[actor.id]['reaction_used']


@pytest.mark.parametrize('mode', ['sentinel', 'lethal', 'resistance'])
async def test_precision_hit_applies_stop_damage_and_resistance_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, mode):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    enemies = deepcopy(session.game_state['enemies'])
    if mode == 'sentinel': actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    if mode == 'lethal': enemies[0]['hp_current'] = 5
    if mode == 'resistance': enemies[0]['resistances'] = ['slashing']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, first.json()['reaction_prompt']))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    if mode == 'sentinel':
        assert combat.turn_states['target']['movement_max'] == 0
    combat_server_dice(d20=[2], damage=[1])
    done = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and decision.await_count == 1, done.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = session.game_state['enemies'][0]
    assert enemy['hp_current'] == (0 if mode == 'lethal' else 97 if mode == 'resistance' else 94)
    assert combat.entity_positions['target'] == {'x': 6 if mode == 'resistance' else 7, 'y': 5}
    if mode == 'sentinel':
        assert done.json()['next_turn_index'] == 0
        # The old turn snapshot still records the stop. Verify the next turn's
        # movement allowance when the monster becomes the active combatant.
        for next_id in (actor.id, 'target'):
            advanced = await client.post(url + '/end-turn', headers=headers,
                json=await combat_turn_intent(session.id))
            assert advanced.status_code == 200, advanced.text
            await db_session.refresh(combat)
            assert combat.turn_order[combat.current_turn_index]['character_id'] == next_id
        assert combat.turn_states['target']['movement_max'] == 6


@pytest.mark.parametrize('after_commit', [False, True])
async def test_atomic_choice_fault_keeps_original_move_and_costs(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    command = choice(actor, combat, first.json()['reaction_prompt'])
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('opportunity response lost')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[1], damage=[5, 3])
    with pytest.raises(RuntimeError, match='opportunity response lost'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    combat_server_dice(d20=[1], damage=[5, 3])
    recovered = await client.post(url + '/reaction', headers=headers, json=command)
    assert recovered.status_code == 200 and not recovered.json()['pending_movement'], recovered.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 94 and actor.class_resources['superiority_dice_remaining'] == 2
    combat_server_dice(d20=[2], damage=[1])
    assert (await post_ai_with_opportunity_release(client, url, headers=headers, json=request)).status_code == 200
    assert decision.await_count == 1


@pytest.mark.parametrize('change', ['resource', 'known', 'target', 'identity', 'turn', 'position'])
async def test_invalid_choice_does_not_spend_and_resource_loss_allows_decline(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, change):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    command = choice(actor, combat, first.json()['reaction_prompt'])
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'resource': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if change == 'known': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if change == 'target': command['target_id'] = actor.id
    if change == 'identity': command['pending_reaction_id'] = str(uuid4())
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 1, 'y': 1}}
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert actor.class_resources['superiority_dice_remaining'] == (0 if change == 'resource' else 3)
    if change in {'resource', 'known'}:
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['turn_states'][actor.id][PROMPT]['options'] == []
        response = await client.post(url + '/reaction', headers=headers, json={**command, 'reaction_type': 'decline'})
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text


async def test_frozen_weapon_help_and_guiding_bolt_survive_choice(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    combat.turn_states = {**combat.turn_states, actor.id: {'being_helped': True}}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['conditions'] = ['guiding_bolt']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[10, 7])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['attack_result']['advantage']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert 'guiding_bolt' not in session.game_state['enemies'][0]['conditions']
    assert not combat.turn_states[actor.id]['being_helped']
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.derived = {**actor.derived, 'ability_modifiers': {**actor.derived['ability_modifiers'], 'str': 10}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    attack = response.json()['movement_result']['opportunity_attacks'][0]
    assert attack['damage'] == 6 and attack['attack_result']['advantage']


@pytest.mark.parametrize('mode', ['one', 'twenty', 'empty', 'unknown', 'ai', 'feint'])
async def test_unavailable_or_unhelpful_precision_does_not_pause(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, mode):
    from services.combat_death_save_service import turn_token
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    if mode == 'empty': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'unknown': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if mode == 'ai': set_character_control(session, actor, user_id=None)
    if mode == 'feint': actor.condition_durations = {'feinting_attack': {'combat_id': combat.id,
        'turn_token': turn_token(combat), 'target_id': 'target', 'maneuver': {'name': 'feinting', 'die': '1d10', 'spent': True}}}
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'one' else 20 if mode == 'twenty' else 10], damage=[3])
    response = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'empty' else 3)
    assert combat.turn_states[actor.id]['reaction_used'] and FRAME not in combat.turn_states[actor.id]


@pytest.mark.parametrize('obstacle', ['blinded', 'invisible', 'wall', 'plane'])
async def test_opportunity_requires_visible_target_on_same_plane(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, obstacle):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    if obstacle == 'blinded': actor.conditions = ['blinded']
    if obstacle == 'invisible':
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['conditions'] = ['invisible']
        session.game_state = {**session.game_state, 'enemies': enemies}
    if obstacle == 'wall':
        actor.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 9, 'y': 6}}
        combat.grid_data = {'8_6': {'type': 'wall'}}
    if obstacle == 'plane': actor.class_resources = {**actor.class_resources, 'current_plane': 'ethereal'}
    await db_session.commit()
    combat_server_dice(d20=[10])
    response = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    assert not response.json().get('opportunity_attacks')
    await db_session.refresh(combat)
    assert not combat.turn_states.get(actor.id, {}).get('reaction_used')


@pytest.mark.parametrize('handoff', ['none', 'host', 'ai'])
async def test_guest_and_human_companion_control_private_choice(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, actor, combat, host, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    _, hero, _, _, _, _ = shield_battle
    guest = User(id=str(uuid4()), username='opportunity-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=host, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt'] is None and FRAME not in str(first.json())
    assert all(FRAME not in str(call.args[2]) for call in sent.await_args_list)
    assert all(PROMPT not in str(call.args[2]) for call in sent.await_args_list if call.args[1] == hero.user_id)
    offered = (await client.get(url, headers=auth)).json()['turn_states'][actor.id]['pending_opportunity_trigger']
    accepted = await client.post(url + '/reaction', headers=auth, json=choice(actor, combat, offered, 'opportunity_attack'))
    assert accepted.status_code == 200, accepted.text
    prompt = accepted.json()['reaction_prompt']
    command = choice(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    if handoff != 'none':
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=hero.user_id if handoff == 'host' else None)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=auth, json=command)).status_code == 403
    combat_server_dice(d20=[1], damage=[5, 3])
    controller = auth if handoff == 'none' else host
    response = await client.post(url + '/reaction', headers=controller, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 94 and actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('first_kind', ['decline', 'precision_attack', 'sentinel'])
async def test_multiple_opportunities_resume_in_order_without_repeating_first(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, first_kind):
    from models import Character
    session, second, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    _, first_actor, _, _, _, _ = shield_battle
    make_master(session, first_actor)
    target = Character(id=str(uuid4()), user_id=first_actor.user_id, session_id=session.id, name='AI destination',
        char_class='Fighter', race='Human', level=1, is_player=False, hp_current=30, ability_scores=first_actor.ability_scores,
        derived={'hp_max': 30, 'ac': 15}, conditions=[], class_resources={})
    db_session.add(target)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], target.id]}
    combat.entity_positions = {**combat.entity_positions, first_actor.id: {'x': 8, 'y': 4}, target.id: {'x': 5, 'y': 5}}
    decision.return_value = {**decision.return_value, 'target_id': target.id}
    if first_kind == 'sentinel': first_actor.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    await db_session.commit()
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == first_actor.id
    first_command = choice(first_actor, combat, prompt, 'decline' if first_kind == 'decline' else 'precision_attack')
    combat_server_dice(d20=[10], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=first_command)
    response = await accept_opportunity(client, url, headers, response)
    assert response.status_code == 200, response.text
    if first_kind == 'sentinel':
        assert not response.json()['pending_movement'] and not response.json()['reaction_prompt']
    else:
        prompt = response.json()['reaction_prompt']
        assert response.json()['pending_movement'] and prompt['reactor_character_id'] == second.id
        await db_session.refresh(combat)
        assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
        combat_server_dice(d20=[1], damage=[5, 3])
        response = await client.post(url + '/reaction', headers=headers, json=choice(second, combat, prompt))
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    replay = await client.post(url + '/reaction', headers=headers, json=first_command)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    attacks = replay.json()['movement_result']['opportunity_attacks']
    assert len(attacks) == (1 if first_kind == 'sentinel' else 2)
    assert attacks[0]['actor_id'] == first_actor.id
    await db_session.refresh(first_actor)
    await db_session.refresh(second)
    await db_session.refresh(session)
    assert first_actor.class_resources['superiority_dice_remaining'] == (3 if first_kind == 'decline' else 2)
    assert second.class_resources['superiority_dice_remaining'] == (3 if first_kind == 'sentinel' else 2)
    assert session.game_state['enemies'][0]['hp_current'] == (88 if first_kind == 'precision_attack' else 94)
    assert decision.await_count == 1


async def test_last_enemy_defeated_during_precision_finishes_combat_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['hp_current'] = 5
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db_session.commit()
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    command = choice(actor, combat, first.json()['reaction_prompt'])
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and response.json()['combat_over'], response.text
    assert not response.json()['pending_movement']
    replay = await client.post(url + '/reaction', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and decision.await_count == 1


async def test_original_enemy_attack_resumes_after_precision_without_new_decision(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action='attack')
    combat_server_dice(d20=[10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, first.json()['reaction_prompt']))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    combat_server_dice(d20=[2], damage=[1])
    done = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['attack_result']['d20'] == 2, done.text
    assert decision.await_count == 1
    await db_session.refresh(combat)
    assert combat.turn_states['target']['attacks_made'] == 1


@pytest.mark.parametrize('lethal', [False, True])
async def test_skirmisher_retreat_preserves_attack_already_made(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, lethal):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action='attack')
    _, hero, _, _, _, _ = shield_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(tactical_role='skirmisher', hp_current=5 if lethal else 100,
        actions=[{'name': 'Bow', 'type': 'ranged_attack', 'attack_bonus': 0, 'damage_dice': '1d4', 'damage_type': 'piercing'}])
    session.game_state = {**session.game_state, 'enemies': enemies}
    # The planner will avoid an adjacent opponent. A reach weapon can intercept
    # this otherwise selected retreat farther along its route.
    actor.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 7}}
    await db_session.commit()
    hp_before = hero.hp_current
    combat_server_dice(d20=[2, 10])
    first = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert first.status_code == 200 and first.json().get('pending_movement'), {
        key: first.json().get(key) for key in ('attack_result', 'opportunity_attacks', 'skirmisher_reposition', 'entity_positions', 'narration')}
    prompt = first.json()['reaction_prompt']
    assert prompt['attack_source'] == 'opportunity'
    await db_session.refresh(combat)
    assert combat.turn_states['target']['attacks_made'] == 1
    saved_attack = deepcopy(combat.turn_states['target']['ai_attack_continuation']['post_attack']['attack_result'])
    combat_server_dice(d20=[20], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    done = await post_ai_with_opportunity_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['attack_result'] == saved_attack and decision.await_count == 1
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.hp_current == hp_before and combat.turn_states['target']['attacks_made'] == 1
    assert session.game_state['enemies'][0]['hp_current'] == (0 if lethal else 94)
