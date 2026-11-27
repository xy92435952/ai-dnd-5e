from asyncio import gather
from copy import deepcopy

import pytest

from api.combat import ai_turn as ai_turn_route
from services.ai_counterspell_service import identity
from services.combat_command_service import combat_receipt
from tests.integration.test_ai_rebuke_enemy_absorb_235 import recorded_dice
from tests.integration.test_incoming_attack_timing import incoming_battle, react

pytestmark = pytest.mark.integration


async def begin_elemental_weapon(client, db, battle, recorded_dice, *, attacks, expected_hp=27):
    session, hero, combat, headers, _ = battle
    monster, = session.game_state['enemies']
    session.game_state = {**session.game_state, 'enemies': [{
        **monster, 'multiattack': attacks, 'derived': {
            **monster['derived'], 'damage_dice': '1d12', 'damage_bonus': 0, 'damage_type': 'fire',
        },
    }]}
    hero.known_spells = ['Absorb Elements']
    hero.concentration = None
    await db.commit()
    queue, rolls = recorded_dice
    queue(d20=[12, 16][:attacks], damage=[6, 8][:attacks])
    root = {'combat_id': combat.id, 'expected_turn_token': '1:0:enemy'}
    url = f'/game/combat/{session.id}/ai-turn'
    attack = await client.post(url, headers=headers, json=root)
    assert attack.status_code == 200, attack.text
    assert attack.json()['target_new_hp'] == 30
    parent = attack.json()['reaction_prompt']
    assert any(row['type'] == 'absorb_elements' for row in parent['options'])
    choice = await react(client, battle, parent, 'absorb_elements')
    assert choice.status_code == 200, choice.text
    assert choice.json()['reaction_effect']['incoming_attack']['damage'] == 3
    await db.refresh(hero)
    assert hero.hp_current == expected_hp and hero.spell_slots == {'1st': 2}
    assert rolls == [(20, 12), (12, 6)]
    return url, root, parent, choice.json()


async def test_resumed_npc_multiattack_includes_paid_hit_once(client, db_session, incoming_battle, recorded_dice):
    session, hero, combat, headers, decision = incoming_battle
    url, root, prompt, choice = await begin_elemental_weapon(client, db_session, incoming_battle, recorded_dice,
        attacks=2)
    settled = await client.post(url, headers=headers, json=root)
    assert settled.status_code == 200, settled.text
    result = settled.json()
    assert result['damage'] == 7 and result['target_new_hp'] == 23
    assert result['attack_result']['d20'] == 12 and result['next_turn_index'] == 1
    assert result['reaction_prompt'] is None
    for retry in await gather(*(client.post(url, headers=headers, json=root) for _ in range(2))):
        assert retry.status_code == 200 and retry.json() == result
    assert (await react(client, incoming_battle, prompt, 'absorb_elements')).json() == choice
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert hero.hp_current == 23 and hero.spell_slots == {'1st': 2}
    assert combat.turn_states['enemy']['attacks_made'] == 2
    assert decision.await_count == 1
    assert recorded_dice[1] == [(20, 12), (12, 6), (20, 16), (12, 8)]
    snapshot = await client.get(url.removesuffix('/ai-turn'), headers=headers)
    assert '_ai_weapon_reaction_turn' not in snapshot.text
    assert 'ai_attack_continuation' not in snapshot.text


async def test_npc_weapon_resume_rollback_and_lost_response(client, db_session, incoming_battle, recorded_dice,
        monkeypatch):
    session, hero, combat, headers, decision = incoming_battle
    url, root, _, _ = await begin_elemental_weapon(client, db_session, incoming_battle, recorded_dice, attacks=1)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    old_state = deepcopy(combat.turn_states)
    key = identity(combat.id, root['expected_turn_token'])
    assert combat_receipt(session, key) is None

    async def fail_commit(*args, **kwargs):
        raise RuntimeError('failed after saving the NPC turn receipt')

    with monkeypatch.context() as fault:
        fault.setattr(ai_turn_route, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='failed after saving'):
            await client.post(url, headers=headers, json=root)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.current_turn_index == 0 and combat.turn_states == old_state
    assert combat_receipt(session, key) is None
    assert hero.hp_current == 27 and hero.spell_slots == {'1st': 2}

    broadcast = ai_turn_route._broadcast_ai_turn_result
    from services.state_revision_service import COMBAT_BATCH_KEY

    async def disconnect_before_response(*args, **kwargs):
        db = args[2]
        if not db.sync_session.info.get(COMBAT_BATCH_KEY):
            raise RuntimeError('connection dropped after commit')
        return await broadcast(*args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(ai_turn_route, '_broadcast_ai_turn_result', disconnect_before_response)
        with pytest.raises(RuntimeError, match='dropped after commit'):
            await client.post(url, headers=headers, json=root)

    recovered = await client.post(url, headers=headers, json=root)
    assert recovered.status_code == 200, recovered.text
    result = recovered.json()
    assert result['damage'] == 3 and result['target_new_hp'] == 27
    assert result['attack_result']['d20'] == 12 and result['next_turn_index'] == 1
    assert (await client.post(url, headers=headers, json=root)).json() == result
    assert recorded_dice[1] == [(20, 12), (12, 6)] and decision.await_count == 1

async def test_paid_npc_hit_replays_when_defense_retaliation_ends_combat(client, db_session, incoming_battle,
        recorded_dice):
    session, hero, combat, headers, decision = incoming_battle
    monster, = session.game_state['enemies']
    monster['hp_current'] = 4
    hero.class_resources = {'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    combat_id = combat.id
    url, root, _, choice = await begin_elemental_weapon(client, db_session, incoming_battle, recorded_dice,
        attacks=1, expected_hp=30)
    assert choice['combat_over'] and choice['outcome'] == 'victory'
    from models import CombatState
    assert await db_session.get(CombatState, combat_id, populate_existing=True) is None
    recovered = await client.post(url, headers=headers, json=root)
    assert recovered.status_code == 200, recovered.text
    result = recovered.json()
    assert result['combat_over'] and result['outcome'] == 'victory' and result['combat'] is None
    assert result['damage'] == 3 and result['target_new_hp'] == 30 and result['attack_result']['d20'] == 12
    assert (await client.post(url, headers=headers, json=root)).json() == result
    await db_session.refresh(session)
    assert not session.combat_active and decision.await_count == 1
    assert recorded_dice[1] == [(20, 12), (12, 6)]
