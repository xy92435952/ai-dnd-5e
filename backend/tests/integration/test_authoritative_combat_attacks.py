"""Real HTTP boundaries with deterministic server RNG, including retry/restore."""
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select, func

from api.auth import create_token
from models import CombatState, GameLog
from services.gameplay_domain import read_gameplay_state

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('choice,level,paralyzed,roll,fault_stage', [
    ('precision_attack', 3, False, 8, None), ('precision_attack', 10, False, 8, None),
    ('precision_attack', 18, False, 8, None), ('precision_attack', 10, True, 8, None),
    ('precision_attack', 10, False, 1, None), ('decline', 10, False, 8, None),
    ('precision_attack', 10, False, 8, 'before_commit'), ('precision_attack', 10, False, 8, 'after_commit'),
])
async def test_precision_choice_keeps_one_attack_and_resumes_damage_once(client, db_session, battle,
        sample_character, monkeypatch, choice, level, paralyzed, roll, fault_stage):
    from copy import deepcopy
    from services import dnd_dice
    from services.dnd_rules import calc_derived
    session, combat, headers, body, calls = battle
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', level
    hero.ability_scores = dict(str=14, dex=12, con=14, int=10, wis=10, cha=10)
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, 'Battle Master')
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['precision', 'trip', 'disarm']}
    game_state = deepcopy(session.game_state)
    game_state['enemies'][0]['derived']['ac'] = 14
    if paralyzed:
        game_state['enemies'][0]['conditions'] = ['paralyzed']
    session.game_state = game_state
    combat.turn_states = {hero.id: {'reaction_used': True, 'additional_actions_remaining': int(level == 3)}}
    await db_session.commit()
    faces = 8 if level < 10 else 10 if level < 18 else 12
    def rng(low, high):
        calls.append(high)
        return 5 if high == 20 else roll if high == faces else 3
    monkeypatch.setattr(dnd_dice.random, 'randint', rng)
    url = f'/game/combat/{session.id}'
    pending = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert pending.status_code == 200 and pending.json()['pending_maneuver'], pending.text
    assert calls.count(20) == (2 if paralyzed else 1)
    prompt = pending.json()['reaction_prompt']
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][hero.id]['pending_attack']['maneuver_prompt'] == prompt
    if level == 3:
        assert snapshot['turn_states'][hero.id]['attacks_made'] == 1
        assert snapshot['turn_states'][hero.id]['action_used']
        assert snapshot['turn_states'][hero.id]['additional_actions_remaining'] == 1
    replay = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert replay.json() == pending.json()
    assert (await client.post(url + '/attack-roll', headers=headers, json={**body, 'request_id': str(uuid4())})).status_code == 409
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    assert (await client.post(url + '/reaction', headers=headers, json={**answer, 'target_id': 'different'})).status_code == 409
    assert (await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': pending.json()['pending_attack_id']})).status_code == 400
    if fault_stage:
        from services import combat_precision_attack_service as decisions
        real_commit = decisions.commit_revisioned
        async def fail_commit(db, session, **kwargs):
            if fault_stage == 'after_commit':
                await real_commit(db, session, **kwargs)
            raise RuntimeError('injected precision failure')
        monkeypatch.setattr(decisions, 'commit_revisioned', fail_commit)
        with pytest.raises(RuntimeError, match='injected precision failure'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(decisions, 'commit_revisioned', real_commit)
        await db_session.refresh(hero)
        await db_session.refresh(combat)
        assert hero.class_resources['superiority_dice_remaining'] == (3 if fault_stage == 'before_commit' else 2)
        assert bool(combat.turn_states[hero.id]['pending_attack'].get('maneuver_prompt')) == (fault_stage == 'before_commit')
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    result = results[0].json()
    success = choice == 'precision_attack' and roll == 8
    assert result['hit'] == success and not result['pending_maneuver']
    assert calls.count(20) == (2 if paralyzed else 1)
    assert calls.count(faces) == int(choice == 'precision_attack') + int(fault_stage == 'before_commit')
    assert (await client.post(url + '/reaction', headers=headers, json={**answer,
        'reaction_type': 'decline' if choice == 'precision_attack' else 'precision_attack'})).status_code == 409
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (2 if choice == 'precision_attack' else 3)
    assert combat.turn_states[hero.id]['attacks_made'] == 1 and combat.turn_states[hero.id]['reaction_used']
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == result
    if success:
        assert result['is_crit'] == paralyzed
        damages = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers,
            json={'pending_attack_id': result['pending_attack_id']}) for _ in range(2)))
        assert all(r.status_code == 200 for r in damages), [r.text for r in damages]
        assert damages[0].json() == damages[1].json()
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == 100 - damages[0].json()['total_damage']
        assert bool(damages[0].json()['critical_damage_rolls']) == paralyzed
        if level == 3:
            await db_session.refresh(combat)
            assert combat.turn_states[hero.id]['attacks_made'] == 0
            assert not combat.turn_states[hero.id]['action_used']
            assert combat.turn_states[hero.id]['additional_actions_remaining'] == 0
    else:
        assert not combat.turn_states[hero.id].get('pending_attack')
    from services.character_control_service import set_character_control
    set_character_control(session, hero, user_id='different-controller')
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).status_code == 403


@pytest.fixture
async def battle(db_session, sample_session, sample_character, sample_user, monkeypatch):
    from services import dnd_dice
    from api.combat import attack_rolls
    sample_session.combat_active = True
    sample_session.game_state = {**sample_session.game_state, "enemies": [{
        "id": "target", "name": "Target", "hp_current": 100, "derived": {"hp_max": 100, "ac": 10}}]}
    sample_character.equipment = {"weapons": [{"name": "Greatsword", "damage": "2d6", "equipped": True, "type": "martial_melee"}]}
    combat = CombatState(session_id=sample_session.id, round_number=1, current_turn_index=0,
                         turn_order=[{"character_id": sample_character.id, "is_player": True}, {"character_id": "target", "is_enemy": True}],
                         entity_positions={sample_character.id: {"x": 5, "y": 5}, "target": {"x": 6, "y": 5}}, turn_states={})
    db_session.add(combat)
    await db_session.commit()
    calls = []
    def rng(low, high):
        calls.append(high)
        return 15 if high == 20 else 3
    monkeypatch.setattr(dnd_dice.random, "randint", rng)
    monkeypatch.setattr(attack_rolls, "narrate_action", AsyncMock(return_value="mechanical test"))
    headers = {"Authorization": f"Bearer {create_token(sample_user.id, sample_user.username)}"}
    body = {"entity_id": sample_character.id, "target_id": "target", "combat_id": combat.id,
            "expected_turn_token": f"1:0:{sample_character.id}", "request_id": str(uuid4())}
    return sample_session, combat, headers, body, calls


@pytest.mark.parametrize('name,weapon,distance,d20,resistant,level', [
    ('lunging', 'Greatsword', 2, 15, False, 5), ('lunging', 'Greatsword', 2, 20, True, 5),
    ('lunging', 'Greatsword', 2, 2, False, 5), ('lunging', 'Glaive', 3, 15, False, 5),
    (None, 'Glaive', 2, 15, False, 5), ('precision', 'Greatsword', 1, 5, False, 5),
    ('precision', 'Greatsword', 1, 1, False, 5), ('lunging', 'Greatsword', 2, 15, False, 10),
    ('lunging', 'Greatsword', 2, 20, False, 18),
])
async def test_declared_attack_maneuvers_keep_reach_and_damage_on_one_attack(client, db_session, battle, sample_character,
        monkeypatch, name, weapon, distance, d20, resistant, level):
    from copy import deepcopy
    from services.dnd_rules import calc_derived
    from services import dnd_dice
    session, combat, headers, body, calls = battle
    hero = sample_character
    hero.level, hero.subclass = level, 'Battle Master'
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, hero.subclass)
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['lunging', 'precision', 'rally']}
    hero.equipment = {'weapons': [{'name': weapon, 'damage': '2d6' if weapon == 'Greatsword' else '1d10',
        'damage_type': 'slashing', 'equipped': True}]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 5 + distance, 'y': 5}}
    state = deepcopy(session.game_state)
    state['enemies'][0]['derived']['ac'] = 10 if d20 == 1 else 14
    state['enemies'][0]['resistances'] = ['slashing'] if resistant else []
    session.game_state = state
    await db_session.commit()
    die_faces = 8 if level < 10 else 10 if level < 18 else 12
    def rng(low, high):
        calls.append(high)
        return d20 if high == 20 else 6 if name == 'precision' and high == die_faces else 3
    monkeypatch.setattr(dnd_dice.random, 'randint', rng)
    request = {**body, 'weapon_name': weapon, **({'maneuver': name} if name else {})}
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/attack-roll', headers=headers, json=request)
    assert first.status_code == 200, first.text
    hit = d20 not in {1, 2}
    assert first.json()['hit'] == hit and not first.json()['pending_maneuver']
    assert (await client.post(url + '/attack-roll', headers=headers, json=request)).json() == first.json()
    assert calls.count(20) == 1
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (2 if name else 3)
    if name:
        assert first.json()['maneuver']['name'] == name
        changed = {**request, 'maneuver': 'precision' if name == 'lunging' else 'lunging'}
        assert (await client.post(url + '/attack-roll', headers=headers, json=changed)).status_code == 409
    if not hit:
        assert calls == ([die_faces, 20] if name == 'precision' else [20])
        return
    damages = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': first.json()['pending_attack_id']}) for _ in range(2)))
    assert all(r.status_code == 200 for r in damages), [r.text for r in damages]
    assert damages[0].json() == damages[1].json()
    result = damages[0].json()
    weapon_dice = 2 if weapon == 'Greatsword' else 1
    crit_factor = 2 if d20 == 20 else 1
    bonus = 3 * crit_factor if name == 'lunging' else 0
    raw = 3 * weapon_dice * crit_factor + 3 + bonus
    assert result['damage_before_resistance'] == raw
    assert result['total_damage'] == (raw // 2 if resistant else raw)
    if name == 'lunging':
        assert result['maneuver_damage']['rolls'] == [3] * crit_factor
        assert result['maneuver_damage']['faces'] == die_faces
    else:
        assert result['maneuver_damage'] is None
    if weapon == 'Greatsword' and distance == 2:
        before = list(calls)
        followup = {**body, 'request_id': str(uuid4()), 'weapon_name': weapon}
        assert (await client.post(url + '/attack-roll', headers=headers, json=followup)).status_code == 400
        assert calls == before  # Lunging never extends the next attack.


@pytest.mark.parametrize('invalid', ['unlearned', 'empty', 'range', 'ranged_lunging', 'spell'])
async def test_declared_maneuver_rejections_do_not_roll_or_spend(client, db_session, battle, sample_character, invalid):
    from services.dnd_rules import calc_derived
    session, combat, headers, body, calls = battle
    hero = sample_character
    hero.level, hero.subclass = 5, 'Battle Master'
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, hero.subclass)
    hero.class_resources = {'superiority_dice_remaining': 0 if invalid == 'empty' else 3,
        'maneuvers_known': ['trip'] if invalid == 'unlearned' else ['lunging']}
    if invalid == 'range':
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 8, 'y': 5}}
    await db_session.commit()
    result = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers,
        json={**body, 'maneuver': 'lunging', 'action_type': 'spell' if invalid == 'spell' else 'ranged' if invalid == 'ranged_lunging' else 'melee'})
    assert result.status_code == 400, result.text
    assert calls == []
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (0 if invalid == 'empty' else 3)
    assert not combat.turn_states


@pytest.mark.parametrize('ammo', [0, 3])
async def test_declared_precision_uses_one_arrow_and_one_die_or_rejects_empty_quiver(client, db_session, battle, sample_character, ammo):
    session, _, headers, body, calls = battle
    hero = sample_character
    hero.level, hero.subclass = 10, 'Battle Master'
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['precision']}
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': ammo}]}
    await db_session.commit()
    payload = {**body, 'weapon_name': 'Longbow', 'action_type': 'ranged', 'maneuver': 'precision'}
    url = f'/game/combat/{session.id}/attack-roll'
    first = await client.post(url, headers=headers, json=payload)
    assert first.status_code == (200 if ammo else 400), first.text
    if ammo:
        assert first.json()['maneuver']['die'] == '1d10'
        assert (await client.post(url, headers=headers, json=payload)).json() == first.json()
        assert calls.count(10) == 1  # Superiority die, not weapon damage.
    else:
        assert calls == []
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['ammo'] == (ammo - 1 if ammo else 0)
    assert hero.class_resources['superiority_dice_remaining'] == (2 if ammo else 3)


async def test_weapon_reach_preview_matches_two_step_attack_without_mutation(client, db_session, battle, sample_character):
    session, combat, headers, body, calls = battle
    sample_character.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}, {'name': 'Longsword'}]}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    for weapon, reach, in_range in [('Glaive', 10, True), ('Longsword', 5, False)]:
        sample_character.equipment = {'weapons': [{'name': name, 'equipped': name == weapon} for name in ('Glaive', 'Longsword')]}
        await db_session.commit()
        response = await client.post(url + '/predict', headers=headers, json={
            'attacker_id': sample_character.id, 'target_id': 'target', 'action_key': 'atk', 'weapon_name': weapon})
        assert response.status_code == 200, response.text
        assert response.json()['in_range'] == in_range
        assert response.json()['melee_reach_ft'] == reach and response.json()['distance_ft'] == 10
    assert not calls
    await db_session.refresh(combat)
    assert not combat.turn_states
    sample_character.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}, {'name': 'Longsword', 'equipped': False}]}
    await db_session.commit()
    attack = await client.post(url + '/attack-roll', headers=headers, json={**body, 'weapon_name': 'Glaive'})
    assert attack.status_code == 200, attack.text


@pytest.mark.parametrize('weapon,ranged,critical,expected,rolls,damage_type', [
    (None, False, False, 3, 0, 'bludgeoning'), (None, False, True, 3, 0, 'bludgeoning'),
    ('Greatsword', False, True, 14, 4, 'slashing'), ('Rapier', False, False, 7, 1, 'piercing'),
    ('Javelin', True, False, 5, 1, 'piercing'),
])
async def test_selected_physical_weapon_or_unarmed_damage_survives_http_replay(client, db_session, battle,
        sample_character, monkeypatch, weapon, ranged, critical, expected, rolls, damage_type):
    from services.dnd_rules import calc_derived
    from services import dnd_dice
    session, combat, auth, base, calls = battle
    hero = sample_character
    hero.level, hero.char_class, hero.subclass = 5, 'Fighter', 'Champion'
    hero.ability_scores = dict(str=14, dex=18, con=14, int=10, wis=10, cha=10)
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, 'Champion')
    hero.equipment = {'weapons': [{'name': weapon, 'equipped': True}] if weapon else [{'name': 'Greatsword', 'equipped': False}]}
    await db_session.commit()
    def rng(low, high):
        calls.append(high)
        return (20 if critical else 15) if high == 20 else 3
    monkeypatch.setattr(dnd_dice.random, 'randint', rng)
    url = f'/game/combat/{session.id}'
    attack_body = {**base, 'weapon_name': weapon, 'action_type': 'ranged' if ranged else 'melee'}
    rolled = await client.post(url + '/attack-roll', headers=auth, json=attack_body)
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()['hit']
    snapshot = (await client.get(url, headers=auth)).json()
    pending = snapshot['turn_states'][hero.id]['pending_attack']
    assert pending['damage_type'] == damage_type
    assert pending['weapon_profile']['unarmed'] == (weapon is None)
    damage_body = {'pending_attack_id': rolled.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=auth, json=damage_body)
    assert damage.status_code == 200, damage.text
    assert damage.json()['total_damage'] == expected
    assert len(damage.json()['damage_rolls']) + len(damage.json().get('critical_damage_rolls', [])) == rolls
    before = list(calls)
    assert (await client.post(url + '/damage-roll', headers=auth, json=damage_body)).json() == damage.json()
    assert calls == before
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected


async def test_attack_and_damage_retry_once_and_hide_receipts(client, db_session, battle):
    session, combat, headers, body, calls = battle
    url = f"/game/combat/{session.id}"
    a, b = await asyncio.gather(*(client.post(url + "/attack-roll", headers=headers, json=body) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json() and a.json()["d20"] == 15
    assert calls.count(20) == 1
    pending_id = a.json()["pending_attack_id"]
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["combat_id"] == combat.id
    assert snapshot.json()["turn_states"][body["entity_id"]]["pending_attack"]["pending_attack_id"] == pending_id
    c, d = await asyncio.gather(*(client.post(url + "/damage-roll", headers=headers,
                                             json={"pending_attack_id": pending_id}) for _ in range(2)))
    assert c.status_code == d.status_code == 200, (c.text, d.text)
    assert c.json() == d.json()
    assert c.json()["damage_rolls"] == [3, 3]
    await db_session.refresh(session)
    assert session.game_state["enemies"][0]["hp_current"] == 100 - c.json()["total_damage"]
    assert session.combat_revision == 2
    assert len(read_gameplay_state(session).adjudication.combat_commands) == 2
    public = await client.get(f"/game/sessions/{session.id}", headers=headers)
    assert "combat_commands" not in str(public.json()["game_state"])
    assert await db_session.scalar(select(func.count()).select_from(GameLog).where(GameLog.session_id == session.id, GameLog.log_type == "combat")) == 2


@pytest.mark.parametrize("field,value", [("d20_value", 20), ("second_d20_value", 20), ("lucky_d20_value", 20), ("bardic_inspiration_roll", 99)])
async def test_client_dice_rejected_before_spending(client, db_session, battle, field, value):
    session, combat, headers, body, calls = battle
    result = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers, json={**body, field: value})
    assert result.status_code == 422
    assert calls == []
    await db_session.refresh(combat)
    assert combat.turn_states == {}


async def test_pending_hit_blocks_overwrite_other_actions_and_changed_retry(combat_turn_intent, client, battle):
    session, _, headers, body, _ = battle
    url = f"/game/combat/{session.id}"
    first = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert first.status_code == 200, first.text
    for route, payload in [("attack-roll", {**body, "request_id": str(uuid4())}),
                           ("attack-roll", {**body, "target_id": "other"}),
                           ("end-turn", await combat_turn_intent(session.id)), ("ai-turn", {}), ("action", {"action_text": "dodge"}),
                           ("move", {"entity_id": body["entity_id"], "to_x": 4, "to_y": 5})]:
        response = await client.post(url + "/" + route, headers=headers, json=payload)
        assert response.status_code == 409, (route, response.text)
    forged = await client.post(url + "/damage-roll", headers=headers,
                               json={"pending_attack_id": first.json()["pending_attack_id"], "damage_values": [999]})
    assert forged.status_code == 422
    narrative = await client.post("/game/action", headers=headers, json={"session_id": session.id, "action_text": "attack"})
    assert narrative.status_code == 409


async def test_attack_cannot_enter_another_battle_with_recycled_turn_number(client, battle):
    session, _, headers, body, calls = battle
    response = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers, json={**body, "combat_id": "previous-battle"})
    assert response.status_code == 409 and calls == []


async def test_killing_damage_receipt_survives_combat_cleanup(client, db_session, battle):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import write_gameplay_state
    session, _, headers, body, _ = battle
    session.game_state = {**session.game_state, "enemies": [{"id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    core = read_gameplay_state(session)
    core.world.entities["named-npc"] = WorldEntity(id="named-npc", kind="npc", name="Target", state={"hp": 1})
    write_gameplay_state(session, core)
    await db_session.commit()
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    damage_body = {"pending_attack_id": attack.json()["pending_attack_id"]}
    result = await client.post(url + "/damage-roll", headers=headers, json=damage_body)
    assert result.status_code == 200 and result.json()["combat_over"], result.text
    retry = await client.post(url + "/damage-roll", headers=headers, json=damage_body)
    assert retry.status_code == 200 and retry.json() == result.json()
    await db_session.refresh(session)
    assert not session.combat_active and session.combat_revision == 2
    npc = read_gameplay_state(session).world.entities["named-npc"]
    assert npc.state == {"hp": 0, "hp_current": 0, "dead": True, "life_state": "dead"}


async def test_server_critical_rolls_all_weapon_dice(client, battle, monkeypatch):
    from services import dnd_dice
    session, _, headers, body, _ = battle
    monkeypatch.setattr(dnd_dice.random, "randint", lambda low, high: 20 if high == 20 else 3)
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert attack.status_code == 200 and attack.json()["is_crit"], attack.text
    damage = await client.post(url + "/damage-roll", headers=headers, json={"pending_attack_id": attack.json()["pending_attack_id"]})
    assert damage.status_code == 200, damage.text
    assert damage.json()["damage_rolls"] == [3, 3]
    assert damage.json()["critical_damage_rolls"] == [3, 3]
    assert damage.json()["crit_extra"] == 6


async def test_optional_resource_dice_are_server_generated_and_spent_once(client, db_session, battle, sample_character):
    session, _, headers, body, calls = battle
    sample_character.class_resources = {"lucky_points_remaining": 2, "bardic_inspiration": {"die": "d6", "uses_remaining": 1}}
    await db_session.commit()
    payload = {**body, "use_lucky": True, "use_bardic_inspiration": True}
    url = f"/game/combat/{session.id}/attack-roll"
    first = await client.post(url, headers=headers, json=payload)
    assert first.status_code == 200, first.text
    second = await client.post(url, headers=headers, json=payload)
    assert second.json() == first.json()
    assert first.json()["lucky"]["rolled_d20"] == 15
    assert first.json()["bardic_inspiration"]["roll"] == 3
    assert calls == [20, 20, 6]
    await db_session.refresh(sample_character)
    assert sample_character.class_resources["lucky_points_remaining"] == 1
    assert sample_character.class_resources["bardic_inspiration"]["uses_remaining"] == 0


async def test_invalid_optional_resource_rolls_back_other_costs_and_receipt(client, db_session, battle, sample_character):
    session, combat, headers, body, _ = battle
    sample_character.class_resources = {"lucky_points_remaining": 2}
    await db_session.commit()
    response = await client.post(f"/game/combat/{session.id}/attack-roll", headers=headers,
                                 json={**body, "use_lucky": True, "use_bardic_inspiration": True})
    assert response.status_code == 400, response.text
    await db_session.refresh(sample_character)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert sample_character.class_resources["lucky_points_remaining"] == 2
    assert not combat.turn_states
    assert not read_gameplay_state(session).adjudication.combat_commands
    assert session.combat_revision == 0


async def test_evicted_receipt_remains_spent_and_does_not_repeat(client, db_session, battle):
    from services.combat_command_service import remember_combat_response
    session, combat, headers, body, calls = battle
    url = f"/game/combat/{session.id}/attack-roll"
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(session)
    for index in range(65):
        remember_combat_response(session, key=f"test:{index}", combat_id=combat.id,
                                 actor_id=body["entity_id"], payload={"test": index}, response={"result": index})
    await db_session.commit()
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 409 and "已结算" in response.text
    assert calls == [20]
    assert session.combat_revision == 1


async def test_pending_hit_survives_ai_handoff_and_damage_receipt_checks_current_operator(client, db_session, battle, sample_character, sample_user):
    from services.character_control_service import set_character_control
    session, _, headers, body, _ = battle
    url = f"/game/combat/{session.id}"
    attack = await client.post(url + "/attack-roll", headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    change = await client.post(f"/game/sessions/{session.id}/characters/{sample_character.id}/controller", headers=headers, json={"kind": "ai"})
    assert change.status_code == 200, change.text
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()["turn_states"][sample_character.id]["pending_attack"]["pending_attack_id"] == attack.json()["pending_attack_id"]
    payload = {"pending_attack_id": attack.json()["pending_attack_id"]}
    damage = await client.post(url + "/damage-roll", headers=headers, json=payload)
    assert damage.status_code == 200, damage.text
    await db_session.refresh(session)
    # A former operator cannot retrieve a private receipt after losing control.
    set_character_control(session, sample_character, user_id="different-controller")
    await db_session.commit()
    denied = await client.post(url + "/damage-roll", headers=headers, json=payload)
    assert denied.status_code == 403


async def test_legacy_attack_receipt_replays_after_combat_cleanup_without_target(client, db_session, battle):
    session, combat, headers, body, calls = battle
    session.game_state = {**session.game_state, "enemies": [{"id": "target", "name": "Target", "hp_current": 1, "derived": {"hp_max": 1, "ac": 10}}]}
    await db_session.commit()
    request = {k: v for k, v in body.items() if k != 'target_id'}
    request['action_text'] = 'attack'
    url = f'/game/combat/{session.id}/action'
    first = await client.post(url, headers=headers, json=request)
    assert first.status_code == 200 and first.json()['combat_over'], first.text
    replay = await client.post(url, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    assert calls == [20, 6, 6]


async def test_offhand_uses_other_weapon_and_keeps_negative_modifier(client, db_session, battle, sample_character):
    session, combat, headers, body, calls = battle
    sample_character.equipment = {'weapons': [
        {'name': 'Handaxe', 'damage': '1d6', 'damage_type': 'slashing', 'equipped': True, 'type': 'simple_melee', 'properties': ['light']},
        {'name': 'Club', 'damage': '1d4', 'damage_type': 'bludgeoning', 'equipped': True, 'type': 'simple_melee', 'properties': ['light']},
    ]}
    sample_character.derived = {**sample_character.derived, 'ability_modifiers': {'str': -1, 'dex': -2}, 'attack_bonus': 5}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    main = await client.post(url+'/action', headers=headers, json={**body, 'action_text': 'attack', 'weapon_name': 'Handaxe'})
    assert main.status_code == 200, main.text
    request = {**body, 'request_id': str(uuid4()), 'is_offhand': True}
    hit = await client.post(url+'/attack-roll', headers=headers, json=request)
    assert hit.status_code == 200, hit.text
    assert hit.json()['damage_dice'] == '1d4-1'
    damage = await client.post(url+'/damage-roll', headers=headers, json={'pending_attack_id': hit.json()['pending_attack_id']})
    assert damage.status_code == 200 and damage.json()['total_damage'] == 2, damage.text
    assert damage.json()['damage_type'] == 'bludgeoning'
    assert calls == [20, 6, 20, 4]
    await db_session.refresh(combat)
    assert combat.turn_states[body['entity_id']]['attacks_made'] == 1
    assert combat.turn_states[body['entity_id']]['bonus_action_used'] is True
