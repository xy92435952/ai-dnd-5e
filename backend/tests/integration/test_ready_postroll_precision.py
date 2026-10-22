"""Human Ready: saved miss -> Precision -> incoming defenses -> original movement."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_movement_precision_service import PROMPT, FRAME
from tests.integration.test_ready_precision import setup_ready, declare, incoming_battle  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, *, level=10, ranged=False, parry=False):
    session, hero, combat, headers, _ = battle
    actor, body, move = await setup_ready(db, battle, level=level, ranged=ranged, human=True)
    body.pop('attack_maneuver')
    await declare(client, battle, body)
    await db.refresh(combat)
    combat.current_turn_index = 1
    if parry:
        hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    await db.commit()
    return actor, move, f'/game/combat/{session.id}', headers


async def trigger(client, url, headers, actor, combat, move):
    response = await client.post(url + '/move', headers=headers, json=move)
    assert response.status_code == 200, response.text
    command = choice(actor, combat, response.json()['reaction_prompt'])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    return response.json(), command


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
@pytest.mark.parametrize('ranged', [False, True])
async def test_saved_miss_precision_damage_and_replays(client, db_session, incoming_battle, combat_server_dice, level, die, ranged):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle, level=level, ranged=ranged)
    combat_server_dice(d20=[10], damage=[3])
    waiting, trigger_command = await trigger(client, url, headers, actor, combat, move)
    assert waiting['pending_movement'] and waiting['awaiting_attack']
    prompt = waiting['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll'
    original_roll = deepcopy(prompt['attack_result'])
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.hp_current == 50 and actor.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[actor.id]['reaction_used']
    assert FRAME in combat.turn_states[actor.id] and FRAME not in str(waiting)
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    assert FRAME not in str(snapshot)
    if ranged:
        assert not any(w['name'] == 'Javelin' for w in actor.equipment['weapons'])
    command = choice(actor, combat, prompt, 'precision_attack')
    # A new d20 would fumble; recovery must use the original ten.
    combat_server_dice(d20=[1], damage=[5, 3])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    assert replies[0].json()['dice_roll'] == {'faces': int(die[2:]), 'count': 1, 'rolls': [5],
        'result': 5, 'label': '精准攻击优势骰'}
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert not final['pending_movement']
    ready = final['ready_action_results']
    assert len(ready) == 1
    roll = ready[0]['attack_result']
    assert roll['hit'] and roll['attack_total'] == original_roll['attack_total'] + 5
    assert roll['precision_attack']['die'] == die
    assert {k: v for k, v in roll.items() if k not in {'precision_attack', 'hit', 'attack_total'}} == {
        k: v for k, v in original_roll.items() if k not in {'hit', 'attack_total'}}
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 44
    assert FRAME not in combat.turn_states[actor.id] and PROMPT not in combat.turn_states[actor.id]
    assert 'ready_action' not in combat.turn_states[actor.id]
    assert (await client.post(url + '/reaction', headers=headers, json=trigger_command)).json()['pending_movement'] is False
    replay = (await client.post(url + '/reaction', headers=headers, json=command)).json()
    assert not replay['pending_movement'] and FRAME not in str(replay)


@pytest.mark.parametrize('kind,bonus', [('decline', 5), ('precision_attack', 1)])
async def test_miss_can_finish_without_reroll_or_free_reaction(client, db_session, incoming_battle, combat_server_dice, kind, bonus):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    combat_server_dice(d20=[10])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    combat_server_dice(d20=[20], damage=[bonus])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, waiting['reaction_prompt'], kind))
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == 50
    assert actor.class_resources['superiority_dice_remaining'] == (3 if kind == 'decline' else 2)
    assert combat.turn_states[actor.id]['reaction_used'] and 'ready_action' not in combat.turn_states[actor.id]


@pytest.mark.parametrize('die', [1, 20])
async def test_natural_results_do_not_offer_precision(client, db_session, incoming_battle, combat_server_dice, die):
    _, _, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    combat_server_dice(d20=[die], damage=[3])
    final, _ = await trigger(client, url, headers, actor, combat, move)
    assert not final['pending_movement'] and not final.get('reaction_prompt')
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3


async def test_precision_then_parry_updates_both_parent_receipts(client, db_session, incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle, parry=True)
    combat_server_dice(d20=[10])
    waiting, trigger_command = await trigger(client, url, headers, actor, combat, move)
    command = choice(actor, combat, waiting['reaction_prompt'], 'precision_attack')
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['pending_movement'] and result['reaction_prompt']['reactor_character_id'] == hero.id
    await db_session.refresh(hero)
    assert hero.hp_current == 50
    combat_server_dice(d20=[20], damage=[2])
    defense = choice(hero, combat, result['reaction_prompt'], 'parry')
    response = await client.post(url + '/reaction', headers=headers, json=defense)
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement']
    await db_session.refresh(hero)
    assert hero.hp_current == 48
    for replay_command in [trigger_command, command, defense]:
        replay = await client.post(url + '/reaction', headers=headers, json=replay_command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert replay.json()['movement_result']['ready_action_results'][0]['damage'] == 2


@pytest.mark.parametrize('change', ['resource', 'known', 'target', 'identity', 'combat', 'turn', 'position'])
async def test_stale_choices_do_not_spend_and_exhausted_choices_allow_decline(client, db_session, incoming_battle, combat_server_dice, change):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    combat_server_dice(d20=[10])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    command = choice(actor, combat, waiting['reaction_prompt'], 'precision_attack')
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'resource': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if change == 'known': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if change == 'target': command['target_id'] = actor.id
    if change == 'identity': command['pending_reaction_id'] = str(uuid4())
    if change == 'combat': command['combat_id'] = str(uuid4())
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 1, 'y': 1}}
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert hero.hp_current == 50 and actor.class_resources['superiority_dice_remaining'] == (0 if change == 'resource' else 3)
    if change in {'resource', 'known'}:
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['turn_states'][actor.id][PROMPT]['options'] == []
        response = await client.post(url + '/reaction', headers=headers, json={**command, 'reaction_type': 'decline'})
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_lost_response_restores_same_attack_and_atomic_costs(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after_commit):
    from services import state_revision_service
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle, ranged=True)
    combat_server_dice(d20=[10])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    command = choice(actor, combat, waiting['reaction_prompt'], 'precision_attack')
    commit = state_revision_service.commit_revisioned

    async def fault(*args, **kwargs):
        if args[0].sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(*args, **kwargs)
        if after_commit: await commit(*args, **kwargs)
        raise RuntimeError('simulated lost precision response')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[1], damage=[5, 3])
    with pytest.raises(RuntimeError, match='simulated lost precision response'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    await db_session.rollback()
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert hero.hp_current == 44 and actor.class_resources['superiority_dice_remaining'] == 2
    assert not any(w['name'] == 'Javelin' for w in actor.equipment['weapons'])


@pytest.mark.parametrize('resistant', [False, True])
async def test_precision_restores_critical_hit_with_frozen_weapon(client, db_session, incoming_battle,
        combat_server_dice, resistant):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    await db_session.refresh(hero)
    hero.conditions = ['paralyzed']
    if resistant: hero.derived = {**hero.derived, 'resistances': ['slashing']}
    await db_session.commit()
    combat_server_dice(d20=[10, 9])
    waiting = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, first.json()['reaction_prompt']))
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['attack_result']['critical_on_hit']
    await db_session.refresh(actor)
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.derived = {**actor.derived, 'ability_modifiers': {**actor.derived['ability_modifiers'], 'str': 10}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'precision_attack'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    ready = response.json()['movement_result']['ready_action_results'][0]
    assert ready['attack_result']['is_crit'] and ready['attack_result']['advantage']
    assert ready['damage'] == (4 if resistant else 9)
    await db_session.refresh(hero)
    assert hero.hp_current == 50 - ready['damage']


@pytest.mark.parametrize('handoff', ['none', 'host', 'ai'])
async def test_private_choice_and_replay_follow_current_operator(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, host = await prepare(client, db_session, incoming_battle)
    guest = User(id=str(uuid4()), username='precision-guest', password_hash='unused')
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
    first = await client.post(url + '/move', headers=host, json=move)
    assert first.status_code == 200, first.text
    ready = (await client.get(url, headers=auth)).json()['turn_states'][actor.id]['pending_ready_trigger']
    response = await client.post(url + '/reaction', headers=auth, json=choice(actor, combat, ready))
    assert response.status_code == 200, response.text
    prompt = response.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll'
    assert all(FRAME not in str(call.args[2]) for call in sent.await_args_list)
    assert all(PROMPT not in str(call.args[2]) for call in sent.await_args_list if call.args[1] == hero.user_id)
    host_view = (await client.get(url, headers=host)).json()
    assert PROMPT not in host_view['turn_states'][actor.id] and FRAME not in str(host_view)
    command = choice(actor, combat, prompt, 'precision_attack')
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
    assert FRAME not in str(response.json())
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == response.json()
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 44


async def postroll_sentry(db, session, combat, hero, target):
    from tests.integration.test_ready_trigger_choice import add_sentry
    actor = await add_sentry(db, session, combat, hero, target)
    states = deepcopy(combat.turn_states)
    states[actor.id]['ready_action'].pop('attack_maneuver')
    combat.turn_states = states
    target.derived = {**target.derived, 'ac': 20}
    await db.commit()
    return actor


async def finish_precision_and_defenses(client, db, url, headers, combat, actor, response, dice):
    from models import Character
    trigger_command = choice(actor, combat, response.json()['reaction_prompt'])
    dice(d20=[10])
    waiting = await client.post(url + '/reaction', headers=headers, json=trigger_command)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll'
    command = choice(actor, combat, prompt, 'precision_attack')
    dice(d20=[1], damage=[5, 3])
    done = await client.post(url + '/reaction', headers=headers, json=command)
    assert done.status_code == 200, done.text
    for _ in range(6):
        pending = done.json().get('reaction_prompt')
        if not pending: break
        defender = await db.get(Character, pending['reactor_character_id'])
        done = await client.post(url + '/reaction', headers=headers, json=choice(defender, combat, pending, 'decline'))
        assert done.status_code == 200, done.text
    assert not done.json().get('pending_movement'), done.text
    for body in [trigger_command, command]:
        replay = await client.post(url + '/reaction', headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text
    return done.json()


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
async def test_postroll_returns_through_nested_ready_movement(client, db_session, maneuver_battle, combat_server_dice, root_kind):
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, _, _, _ = await setup_chain(client, db_session, maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    first = await client.post(url + endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await finish_precision_and_defenses(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['reaction_used'] and FRAME not in combat.turn_states[actor.id]
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())
    replay = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not replay.get('pending_movement') and FRAME not in str(replay)


async def test_postroll_returns_to_paid_pushing_attack(client, db_session, pushing_battle, combat_server_dice):
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward): await db_session.refresh(entity)
    combat.grid_data = {}
    actor = await postroll_sentry(db_session, session, combat, hero, ward)
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    await finish_precision_and_defenses(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft'] == 15
    assert final['damage_roll'] == first.json()['damage_roll'] and final['total_damage'] == first.json()['total_damage']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
async def test_enemy_ai_keeps_original_decision_across_postroll_choice(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action):
    from tests.integration.test_ai_enemy_movement import setup_enemy_move
    from services.combat_ready_action_service import build_ready_attack_payload
    from services.dnd_rules import calc_derived
    session, actor, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch, action, ready=False)
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', 10
    actor.ability_scores = {**actor.ability_scores, 'str': 16}
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived']['ac'] = 20
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, actor.id: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=actor.id, actor_name=actor.name, target_id='target', target_name='Moving monster')}}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    await finish_precision_and_defenses(client, db_session, url, headers, combat, actor, first, combat_server_dice)
    combat_server_dice(d20=[2], damage=[1])
    completed = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert completed.status_code == 200 and completed.json()['next_turn_index'] == 0, completed.text
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 94
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5} and combat.turn_states['target']['movement_used'] == 2


async def test_precision_hit_still_allows_shield_before_damage(client, db_session, incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    hero.subclass = 'Eldritch Knight'
    hero.known_spells, hero.prepared_spells, hero.spell_slots = ['Shield'], ['Shield'], {'1st': 1}
    await db_session.commit()
    combat_server_dice(d20=[10])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    command = choice(actor, combat, waiting['reaction_prompt'], 'precision_attack')
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    shield = response.json()['reaction_prompt']
    assert shield['resolution_stage'] == 'before_damage'
    assert any(option['type'] == 'shield' for option in shield['options'])
    await db_session.refresh(hero)
    assert hero.hp_current == 50
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, shield, 'shield'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 50 and hero.spell_slots['1st'] == 0
    assert actor.class_resources['superiority_dice_remaining'] == 2
    replay = await client.post(url + '/reaction', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    assert replay.json()['movement_result']['ready_action_results'][0]['damage'] == 0


async def test_help_and_guiding_bolt_consumed_with_original_roll_only(client, db_session, incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    hero.conditions = ['guiding_bolt']
    states = deepcopy(combat.turn_states)
    states[actor.id]['being_helped'] = True
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[10, 7])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    roll = waiting['reaction_prompt']['attack_result']
    assert roll['advantage']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert not combat.turn_states[actor.id]['being_helped'] and 'guiding_bolt' not in hero.conditions
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, waiting['reaction_prompt'], 'precision_attack'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert response.json()['movement_result']['ready_action_results'][0]['attack_result']['advantage']
    await db_session.refresh(combat)
    assert not combat.turn_states[actor.id]['being_helped']


@pytest.mark.parametrize('reason', ['unknown', 'empty', 'declared', 'feint'])
async def test_no_postroll_offer_if_unavailable_or_attack_already_has_maneuver(client, db_session,
        incoming_battle, combat_server_dice, reason):
    from services.combat_death_save_service import turn_token
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    if reason == 'unknown': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if reason == 'empty': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if reason == 'declared':
        states = deepcopy(combat.turn_states)
        states[actor.id]['ready_action']['attack_maneuver'] = 'precision'
        combat.turn_states = states
    if reason == 'feint':
        actor.condition_durations = {'feinting_attack': {'combat_id': combat.id, 'turn_token': turn_token(combat),
            'target_id': hero.id, 'maneuver': {'name': 'feinting', 'die': '1d10', 'spent': True}}}
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[1])
    result, _ = await trigger(client, url, headers, actor, combat, move)
    assert not result['pending_movement'] and not result.get('reaction_prompt')
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if reason == 'empty' else 2 if reason == 'declared' else 3)


async def test_saved_ready_frame_without_general_movement_metadata_still_resumes(client, db_session,
        incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    combat_server_dice(d20=[10])
    waiting, _ = await trigger(client, url, headers, actor, combat, move)
    await db_session.refresh(combat)
    states = deepcopy(combat.turn_states)
    for key in ('source', 'movement_owner_id', 'movement_depth'):
        states[actor.id][FRAME].pop(key)
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, waiting['reaction_prompt'], 'precision_attack'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 44 and actor.class_resources['superiority_dice_remaining'] == 2
