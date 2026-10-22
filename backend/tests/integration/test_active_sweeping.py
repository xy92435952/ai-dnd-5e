"""Active Sweeping Attack resumes secondary defenses under its damage receipt."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_reaction_sweeping import add_secondary
from tests.integration.test_ready_trigger_choice import choice
from tests.integration.test_active_concentration import decision

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, dice, monkeypatch, *, defense=None, primary_character=False,
        concentration=False, armor=False, last_enemy=False, rebuke=False, source_concentration=False):
    session, combat, actor, headers, attack_body, _ = fixture
    actor.hp_current, actor.derived = 50, {**actor.derived, 'hp_max': 50}
    actor.class_resources = {**actor.class_resources, 'indomitable_remaining': 1 if source_concentration else 0}
    if source_concentration:
        from services.dnd_rules import calc_derived
        actor.level = 10
        actor.derived = {**calc_derived('Fighter', 10, actor.ability_scores, actor.subclass), 'hp_max': 50}
        actor.concentration = 'Bless'
    target = await add_secondary(db, session, combat, actor, {'x': 6, 'y': 6}, defense=defense)
    if rebuke:
        target.known_spells, target.prepared_spells, target.spell_slots = ['Hellish Rebuke'], ['Hellish Rebuke'], {'1st': 1}
    if concentration:
        target.concentration = 'Bless'
        target.class_resources = {**target.class_resources, 'indomitable_remaining': 1}
    if armor:
        from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
        apply_armor_of_agathys_to_character(target, spell_level=1)
        actor.known_spells, actor.prepared_spells, actor.spell_slots = ['Absorb Elements'], ['Absorb Elements'], {'1st': 1}
        combat.turn_states = {**combat.turn_states, actor.id: {'reaction_used': False}}
    if last_enemy:
        enemies = deepcopy(session.game_state['enemies'])
        for enemy in enemies:
            enemy['hp_current'] = 1 if enemy['id'] == 'target' else 0
        session.game_state = {**session.game_state, 'enemies': enemies}
    primary = None
    if primary_character:
        primary = await add_secondary(db, session, combat, actor, {'x': 6, 'y': 5})
        primary.derived = {**primary.derived, 'ac': 10}
        primary.concentration, primary.class_resources = 'Bless', {'indomitable_remaining': 1}
        attack_body = {**attack_body, 'target_id': primary.id}
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    await db.commit()
    dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=attack_body)
    assert hit.status_code == 200 and hit.json()['pending_maneuver'], hit.text
    answer = choice(actor, combat, hit.json()['reaction_prompt'], 'sweeping_attack')
    answer['target_id'] = target.id
    chosen = await client.post(url + '/reaction', headers=headers, json=answer)
    assert chosen.status_code == 200, chosen.text
    dice(d20=[1], damage=[3, 3, 5])
    damage_body = {'pending_attack_id': hit.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert damage.status_code == 200, damage.text
    return url, target, primary, damage_body, damage.json()


@pytest.mark.parametrize('defense,kind,expected', [('shield', 'shield', 0), ('shield', 'decline', 5),
    ('parry', 'parry', 0), ('parry', 'decline', 5), (None, None, 5)])
async def test_secondary_defense_preserves_original_damage_and_replays(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense, kind, expected):
    session, combat, actor, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense=defense)
    primary_hp = first['target_new_hp']
    if kind:
        assert first['pending_after_damage'] and first['sweeping_attack']['awaiting_damage']
        await db_session.refresh(target)
        assert target.hp_current == 50
        prompt = first['reaction_prompt']
        assert prompt['reactor_character_id'] == target.id
        snapshot = (await client.get(url, headers=headers)).json()
        assert 'pending_active_aftermath' not in str(snapshot)
        combat_server_dice(d20=[20], damage=[3])
        answer = choice(target, combat, prompt, kind)
        results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
        assert all(r.status_code == 200 for r in results), [r.text for r in results]
        assert results[0].json() == results[1].json()
        assert not results[0].json()['pending_save']
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert not root['pending_save'] and root['target_new_hp'] == primary_hp
    assert root['sweeping_attack']['total_damage'] == expected
    assert root['sweeping_attack']['damage_roll']['total'] == 5
    assert root['target_results'][0]['hp_current'] == 50 - expected
    assert '等待' not in root['sweeping_attack']['narration'] and '等待' not in root['narration']
    await db_session.refresh(target)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert target.hp_current == 50 - expected and actor.class_resources['superiority_dice_remaining'] == 2
    assert not combat.turn_states[actor.id].get('pending_attack')


@pytest.mark.parametrize('defense,kind', [(None, 'indomitable'), (None, 'decline'), ('parry', 'indomitable')])
async def test_secondary_concentration_then_final_receipts(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense, kind):
    _, combat, _, headers, _, _ = sweeping_battle
    url, target, _, damage_body, current = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense=defense, concentration=True)
    if defense:
        combat_server_dice(d20=[1], damage=[1])
        response = await client.post(url + '/reaction', headers=headers,
            json=choice(target, combat, current['reaction_prompt'], 'decline'))
        assert response.status_code == 200, response.text
        current = response.json()
    assert current['pending_save'] and current['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[20], damage=[1])
    answer = decision(target, combat, current['reaction_prompt'], kind)
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['sweeping_attack']['total_damage'] == 5 and root['target_results'][0]['hp_current'] == 45
    assert root['sweeping_attack']['concentration_check']['broke'] == (kind == 'decline')
    await db_session.refresh(target)
    assert target.concentration == ('Bless' if kind == 'indomitable' else None)


async def test_primary_concentration_precedes_secondary_defense(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    _, combat, _, headers, _, _ = sweeping_battle
    url, target, primary, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense='shield', primary_character=True)
    assert first['reaction_prompt']['reactor_character_id'] == primary.id
    assert first['sweeping_attack'] is None
    combat_server_dice(d20=[20], damage=[5])
    response = await client.post(url + '/reaction', headers=headers,
        json=decision(primary, combat, first['reaction_prompt']))
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['reactor_character_id'] == target.id
    response = await client.post(url + '/reaction', headers=headers,
        json=choice(target, combat, response.json()['reaction_prompt'], 'shield'))
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['sweeping_attack']['total_damage'] == 0


async def test_secondary_armor_allows_original_actor_to_absorb_retaliation(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    _, combat, actor, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, armor=True)
    assert first['reaction_prompt']['reactor_character_id'] == actor.id
    answer = choice(actor, combat, first['reaction_prompt'], 'absorb_elements')
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    returned = root['sweeping_attack']['target_state']['retaliation']
    assert returned['damage'] == 2 and not returned['pending_damage']
    assert root['target_results'][0]['hp_current'] == 50


async def test_final_enemy_cleanup_waits_for_secondary_defense(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    session, combat, _, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense='shield', last_enemy=True)
    assert not first['combat_over'] and first['pending_save']
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(target, combat, first['reaction_prompt'], 'decline'))
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['combat_over'] and root['sweeping_attack']['total_damage'] == 5


@pytest.mark.parametrize('fault_after', [False, True])
async def test_secondary_commit_failure_replays_saved_damage(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, fault_after):
    from services import combat_active_after_damage_service as continuation
    session, combat, actor, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense='shield')
    answer = choice(target, combat, first['reaction_prompt'], 'decline')
    commit = continuation.commit_revisioned

    async def fail(db, session, **kwargs):
        if fault_after:
            await commit(db, session, **kwargs)
        raise RuntimeError('active sweep response lost')

    monkeypatch.setattr(continuation, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='active sweep response lost'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(continuation, 'commit_revisioned', commit)
    await db_session.refresh(target)
    assert target.hp_current == (45 if fault_after else 50)
    combat_server_dice(d20=[1], damage=[1])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['total_damage'] == first['total_damage'] and root['sweeping_attack']['total_damage'] == 5
    assert root['sweeping_attack']['damage_roll']['total'] == 5


async def test_multiplayer_only_secondary_controller_can_choose(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session, combat, actor, host, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, defense='shield')
    guest = User(id=str(uuid4()), username='active-sweep-defender', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    await db_session.refresh(target)
    session.is_multiplayer, session.host_user_id = True, actor.user_id
    target.user_id, target.is_player = guest.id, True
    set_character_control(session, target, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=actor.user_id, character_id=actor.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=target.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    host_root = (await client.post(url + '/damage-roll', headers=host, json=damage_body)).json()
    assert host_root['pending_save'] and host_root['reaction_prompt'] is None
    assert 'pending_active_aftermath' not in str((await client.get(url, headers=host)).json())
    snapshot = (await client.get(url, headers=auth)).json()
    prompt = snapshot['turn_states'][target.id]['pending_attack_reaction']
    answer = choice(target, combat, prompt, 'shield')
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    done = await client.post(url + '/reaction', headers=auth, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    root = (await client.post(url + '/damage-roll', headers=host, json=damage_body)).json()
    assert not root['pending_save'] and root['sweeping_attack']['total_damage'] == 0


@pytest.mark.parametrize('concentration', [False, True])
async def test_secondary_rebuke_and_source_concentration_finish_original_attack(client, db_session,
        sweeping_battle, combat_server_dice, monkeypatch, concentration):
    _, combat, actor, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, rebuke=True, source_concentration=concentration)
    assert first['sweeping_attack']['total_damage'] == 5
    combat_server_dice(d20=[1], damage=[3])
    commands = [choice(target, combat, first['reaction_prompt'], 'hellish_rebuke')]
    response = await client.post(url + '/reaction', headers=headers, json=commands[0])
    assert response.status_code == 200, response.text
    if concentration:
        # The spell save and then the concentration save each own one choice.
        assert response.json()['pending_save']
        commands.append(decision(actor, combat, response.json()['reaction_prompt'], 'decline'))
        response = await client.post(url + '/reaction', headers=headers, json=commands[-1])
        assert response.status_code == 200 and response.json()['pending_save'], response.text
        combat_server_dice(d20=[20], damage=[1])
        commands.append(decision(actor, combat, response.json()['reaction_prompt']))
        response = await client.post(url + '/reaction', headers=headers, json=commands[-1])
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    for command in commands:
        assert not (await client.post(url + '/reaction', headers=headers, json=command)).json()['pending_save']
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert not root['pending_save'] and root['sweeping_attack']['total_damage'] == 5
    assert root['actor_state']['hp_current'] == 44


async def test_armor_retaliation_concentration_keeps_parent_alive(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch):
    _, combat, actor, headers, _, _ = sweeping_battle
    url, target, _, damage_body, first = await begin(client, db_session, sweeping_battle,
        combat_server_dice, monkeypatch, armor=True, source_concentration=True)
    answer = choice(actor, combat, first['reaction_prompt'], 'absorb_elements')
    combat_server_dice(d20=[1], damage=[1])
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and response.json()['pending_save'], response.text
    combat_server_dice(d20=[20], damage=[1])
    response = await client.post(url + '/reaction', headers=headers,
        json=decision(actor, combat, response.json()['reaction_prompt']))
    assert response.status_code == 200 and not response.json()['pending_save'], response.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json()
    assert root['actor_state']['hp_current'] == 48 and root['sweeping_attack']['total_damage'] == 5
    assert root['sweeping_attack']['target_state']['retaliation']['damage'] == 2
    assert not root['sweeping_attack']['target_state']['retaliation']['concentration_check']['broke']
