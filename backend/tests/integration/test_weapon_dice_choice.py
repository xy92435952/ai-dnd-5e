"""A saved weapon roll is a choice, never a second attack or repeated payment."""
import asyncio
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_opportunity_precision import prepare as opportunity, choice
from tests.integration.test_ready_postroll_precision import prepare as ready, trigger
from tests.integration.test_ready_precision import incoming_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401

pytestmark = pytest.mark.integration


def equip(actor):
    actor.subclass = 'Champion'
    actor.fighting_style = 'Great Weapon Fighting'
    actor.derived = calc_derived('Fighter', actor.level, actor.ability_scores, actor.subclass,
        fighting_style=actor.fighting_style)
    actor.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    actor.class_resources = {}
    actor.known_spells = []


async def active(client, db, battle, dice, *, critical=False):
    session, actor, combat, headers = battle
    equip(actor)
    await db.commit()
    dice(d20=[20 if critical else 15], damage=[1, 2, 3, 1])
    url = f'/game/combat/{session.id}'
    response = await client.post(url + '/attack-roll', headers=headers, json={'combat_id': combat.id,
        'entity_id': actor.id, 'request_id': str(uuid4()), 'expected_turn_token': f'1:0:{actor.id}',
        'target_id': 'target', 'action_type': 'melee'})
    assert response.status_code == 200 and response.json()['hit'], response.text
    origin = {'pending_attack_id': response.json()['pending_attack_id']}
    response = await client.post(url + '/damage-roll', headers=headers, json=origin)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['trigger'] == 'weapon_damage_dice'
    return url, origin, response.json()


@pytest.mark.parametrize('critical', [False, True])
@pytest.mark.parametrize('accept', [False, True])
async def test_active_subset_crit_and_keep_original_are_exactly_once(client, db_session, fighter_battle,
        combat_server_dice, critical, accept):
    session, actor, combat, headers = fighter_battle
    url, origin, waiting = await active(client, db_session, fighter_battle, combat_server_dice, critical=critical)
    prompt = waiting['reaction_prompt']
    assert [d['value'] for d in prompt['dice']] == ([1, 2, 3, 1] if critical else [1, 2])
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 1000
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_weapon_dice']['pending_reaction_id'] == prompt['pending_reaction_id']
    blocked = await client.post(url + '/class-feature', headers=headers, json={'feature_name': 'action_surge'})
    assert blocked.status_code == 409, blocked.text
    command = choice(actor, combat, prompt, 'gwf_reroll' if accept else 'decline')
    if accept:
        command['gwf_dice'] = [1, 3] if critical else [1]
    combat_server_dice(d20=[1], damage=[6, 1])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    result = results[0].json()
    rolled = result['weapon_dice_choice']
    assert rolled['rolls'] == ([1, 6] if accept else [1, 2])
    assert rolled.get('critical_rolls', []) == ([3, 1] if critical else [])
    await db_session.refresh(session)
    expected = sum(rolled['rolls']) + sum(rolled.get('critical_rolls', [])) + actor.derived['ability_modifiers']['str']
    assert session.game_state['enemies'][0]['hp_current'] == 1000 - expected
    current = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]
    assert current['attacks_made'] == 1 and not current['reaction_used']
    assert not current.get('pending_weapon_dice') and not current.get('pending_attack')
    replay = await client.post(url + '/damage-roll', headers=headers, json=origin)
    assert replay.status_code == 200 and not replay.json().get('pending_damage'), replay.text
    assert replay.json()['total_damage'] == expected


@pytest.mark.parametrize('indices,status', [([0, 0], 409), ([2], 409), ([-1], 409), ([40], 409), ([True], 422), ([], 422)])
async def test_reject_bad_die_selection_without_consuming_prompt(client, db_session, fighter_battle,
        combat_server_dice, indices, status):
    _, actor, combat, headers = fighter_battle
    url, _, waiting = await active(client, db_session, fighter_battle, combat_server_dice, critical=True)
    command = {**choice(actor, combat, waiting['reaction_prompt'], 'gwf_reroll'), 'gwf_dice': indices}
    denied = await client.post(url + '/reaction', headers=headers, json=command)
    assert denied.status_code == status, denied.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_weapon_dice']


async def test_opportunity_weapon_choice_continues_saved_enemy_movement(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, origin, decision = await opportunity(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    equip(actor)
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[1, 2, 3, 1])
    first = await client.post(url + '/ai-turn', headers=headers, json=origin)
    assert first.status_code == 200, first.text
    launch = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    waiting = await client.post(url + '/reaction', headers=headers, json=launch)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_damage_dice'
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    combat_server_dice(d20=[1], damage=[6, 1])
    command = {**choice(actor, combat, prompt, 'gwf_reroll'), 'gwf_dice': [1, 3]}
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 86  # 1+6+3+1+STR3
    assert decision.await_count == 1
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    replay = await client.post(url + '/ai-turn', headers=headers, json=origin)
    assert replay.status_code == 200 and not replay.json().get('pending_movement'), replay.text


async def test_ready_weapon_choice_preserves_original_trigger_and_reaction(client, db_session, incoming_battle,
        combat_server_dice):
    _, target, combat, _, _ = incoming_battle
    actor, move, url, headers = await ready(client, db_session, incoming_battle)
    equip(actor)
    target.class_resources = {}
    target.known_spells = []
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[1, 2, 3, 1])
    waiting, launch = await trigger(client, url, headers, actor, combat, move)
    prompt = waiting['reaction_prompt']
    assert prompt['trigger'] == 'weapon_damage_dice'
    await db_session.refresh(target)
    assert target.hp_current == 50
    combat_server_dice(d20=[1], damage=[6, 1])
    command = {**choice(actor, combat, prompt, 'gwf_reroll'), 'gwf_dice': [1, 3]}
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    await db_session.refresh(target)
    await db_session.refresh(combat)
    assert target.hp_current == 36
    assert combat.turn_states[actor.id]['reaction_used']
    assert not combat.turn_states[actor.id].get('movement_attack_continuation')
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == response.json()
    assert not (await client.post(url + '/reaction', headers=headers, json=launch)).json().get('pending_movement')


@pytest.mark.parametrize('after', [False, True])
async def test_choice_commit_fault_keeps_original_weapon_roll_and_replays_once(client, db_session, fighter_battle,
        combat_server_dice, monkeypatch, after):
    from services import combat_weapon_dice_choice_service as choices
    session, actor, combat, headers = fighter_battle
    url, _, waiting = await active(client, db_session, fighter_battle, combat_server_dice)
    command = {**choice(actor, combat, waiting['reaction_prompt'], 'gwf_reroll'), 'gwf_dice': [1]}
    combat_server_dice(d20=[1], damage=[6])
    original = choices.commit_revisioned
    async def fault(db, session, **kw):
        if after: await original(db, session, **kw)
        raise RuntimeError('weapon choice commit fault')
    monkeypatch.setattr(choices, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='weapon choice commit fault'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(choices, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (990 if after else 1000)
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 990
    assert combat.turn_states[actor.id]['attacks_made'] == 1
    assert response.json()['weapon_dice_choice']['gwf_original_rolls'] == [1, 2]


async def test_pending_weapon_choice_follows_current_controller_including_replays(client, db_session, fighter_battle,
        combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, actor, combat, headers = fighter_battle
    url, origin, waiting = await active(client, db_session, fighter_battle, combat_server_dice)
    command = choice(actor, combat, waiting['reaction_prompt'], 'decline')
    guest = User(id=str(uuid4()), username='weapon-recipient', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player')])
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    snap = (await client.get(url, headers=headers)).json()
    assert not snap['turn_states'][actor.id].get('pending_weapon_dice')
    assert (await client.post(url + '/reaction', headers=headers, json=command)).status_code == 403
    assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).status_code == 200
    assert (await client.post(url + '/reaction', headers=headers, json=command)).status_code == 403
    assert (await client.post(url + '/damage-roll', headers=headers, json=origin)).status_code == 403
