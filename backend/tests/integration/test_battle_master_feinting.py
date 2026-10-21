"""A turn-bound bonus action grants exactly one attack's advantage and damage."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_feinting_service import EFFECT, REASON
from services.dnd_rules import calc_derived
from tests.integration.test_battle_master_trip import battle, trip_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def feint_battle(db_session, trip_battle):
    session, combat, hero, headers, attack, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['feinting', 'precision', 'trip']}
    body = {'maneuver_name': 'feinting', 'target_id': 'target', 'request_id': str(uuid4()),
        'character_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
    combat.turn_states = {hero.id: {'reaction_used': True, 'movement_used': 4, 'attacks_made': 0, 'attacks_max': 2}}
    await db_session.commit()
    return session, combat, hero, headers, attack, body, calls


async def feint(client, fixture):
    session, _, _, headers, _, body, _ = fixture
    result = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert result.status_code == 200, result.text
    return result.json()


@pytest.mark.parametrize('mode', ['hit', 'miss', 'crit', 'resistance', 'level3', 'level18', 'cancelled', 'before_commit', 'after_commit'])
async def test_weapon_attack_feint_lifecycle(client, db_session, feint_battle, monkeypatch, mode):
    session, combat, hero, headers, attack_body, body, calls = feint_battle
    if mode.startswith('level'):
        hero.level = int(mode.removeprefix('level'))
        hero.derived = calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass)
    if mode == 'cancelled': hero.conditions = ['poisoned']
    if mode == 'resistance':
        game = deepcopy(session.game_state)
        game['enemies'][0]['resistances'] = ['slashing']
        session.game_state = game
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    if mode.endswith('commit'):
        from api.combat import maneuvers
        real = maneuvers.commit_revisioned
        async def fail(db, session, **kwargs):
            if mode == 'after_commit': await real(db, session, **kwargs)
            raise RuntimeError('feint commit fault')
        monkeypatch.setattr(maneuvers, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='feint commit fault'):
            await feint(client, feint_battle)
        monkeypatch.setattr(maneuvers, 'commit_revisioned', real)
    results = await asyncio.gather(*(client.post(url + '/maneuver', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    assert results[0].json()['turn_state']['bonus_action_used']
    assert results[0].json()['turn_state']['reaction_used']
    assert results[0].json()['turn_state']['movement_used'] == 4
    assert calls == []  # No superiority or attack roll during the bonus action.
    preview = await client.post(url + '/predict', headers=headers,
        json={'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk'})
    assert preview.status_code == 200, preview.text
    assert REASON in str(preview.json())
    await db_session.refresh(hero)
    assert EFFECT in hero.condition_durations
    calls.clear()
    def rng(low, high):
        calls.append(high)
        return (1 if mode == 'miss' else 20 if mode == 'crit' else 15) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    rolled = await client.post(url + '/attack-roll', headers=headers, json=attack_body)
    assert rolled.status_code == 200, rolled.text
    roll = rolled.json()
    assert roll['maneuver']['name'] == 'feinting' if 'maneuver' in roll else roll['pending_attack']['maneuver']['name'] == 'feinting'
    assert not roll.get('reaction_prompt') and not roll.get('pending_maneuver')
    assert calls.count(20) == (1 if mode == 'cancelled' else 2)
    assert (await client.post(url + '/attack-roll', headers=headers, json=attack_body)).json() == roll
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations and 'feinting' not in hero.conditions
    assert hero.class_resources['superiority_dice_remaining'] == 2
    if mode != 'miss':
        damage_body = {'pending_attack_id': roll['pending_attack_id']}
        damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
        assert damage.status_code == 200, damage.text
        assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == damage.json()
        die = damage.json()['maneuver_damage']
        assert die['name'] == 'feinting' and die['faces'] == (8 if hero.level < 10 else 12 if hero.level >= 18 else 10)
        assert die['total'] == (6 if mode == 'crit' else 3)
    else:
        assert not roll['hit'] and calls == [20, 20]


@pytest.mark.parametrize('mode', ['far', 'self', 'dead', 'plane', 'bonus', 'resource', 'unlearned', 'unbound', 'stale'])
async def test_invalid_feint_does_not_spend(client, db_session, feint_battle, mode):
    session, combat, hero, headers, _, body, calls = feint_battle
    if mode == 'far': combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    if mode == 'self': body = {**body, 'target_id': hero.id}
    if mode in {'dead', 'plane'}:
        game = deepcopy(session.game_state)
        game['enemies'][0].update({'hp_current': 0} if mode == 'dead' else {'class_resources': {'current_plane': 'ethereal'}})
        session.game_state = game
    if mode == 'bonus': combat.turn_states = {hero.id: {'bonus_action_used': True}}
    if mode == 'resource': hero.class_resources = {**hero.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'unlearned': hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['precision']}
    if mode == 'unbound': body = {'maneuver_name': 'feinting', 'target_id': 'target'}
    if mode == 'stale': body = {**body, 'expected_turn_token': 'old'}
    await db_session.commit()
    before = deepcopy(hero.class_resources)
    result = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert result.status_code in {400, 409, 422}, result.text
    await db_session.refresh(hero)
    assert hero.class_resources == before and EFFECT not in hero.condition_durations
    assert calls == []


async def test_feint_expires_at_actual_turn_end(client, db_session, feint_battle, combat_turn_intent):
    session, combat, hero, headers, _, _, _ = feint_battle
    await feint(client, feint_battle)
    result = await client.post(f'/game/combat/{session.id}/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations and 'feinting' not in hero.conditions
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_declared_maneuver_cannot_stack_or_consume_feint(client, db_session, feint_battle):
    session, combat, hero, headers, attack, _, calls = feint_battle
    await feint(client, feint_battle)
    rejected = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers,
        json={**attack, 'maneuver': 'precision'})
    assert rejected.status_code == 400, rejected.text
    await db_session.refresh(hero)
    assert EFFECT in hero.condition_durations and hero.class_resources['superiority_dice_remaining'] == 2
    assert calls == []


@pytest.mark.parametrize('mode', ['hit', 'miss', 'crit', 'resistance', 'near', 'blind_enemy', 'incapacitated_enemy'])
async def test_spell_attack_uses_feint_once(client, db_session, feint_battle, combat_server_dice, mode):
    session, combat, hero, headers, _, _, _ = feint_battle
    hero.cantrips = ['火焰射线']
    await db_session.commit()
    await feint(client, feint_battle)
    if mode not in {'near', 'blind_enemy', 'incapacitated_enemy'}:
        # The five-foot requirement applies to the bonus action, not the later attack.
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    state = deepcopy(session.game_state)
    if mode == 'resistance': state['enemies'][0]['resistances'] = ['fire']
    if mode == 'blind_enemy': state['enemies'][0]['conditions'] = ['blinded']
    if mode == 'incapacitated_enemy': state['enemies'][0]['conditions'] = ['incapacitated']
    session.game_state = state
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'miss' else 20 if mode == 'crit' else 15], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {'caster_id': hero.id, 'target_ids': ['target'], 'spell_name': '火焰射线', 'spell_level': 0,
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4())}
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    roll = prepared.json()['attack_roll']
    assert roll['feinting_attack']['name'] == 'feinting'
    assert roll.get('d20_selection', 'single') == ('single' if mode == 'near' else 'advantage')
    assert (await client.post(url + '/spell-roll', headers=headers, json=body)).json() == prepared.json()
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations and hero.class_resources['superiority_dice_remaining'] == 2
    confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=confirmation)
    assert result.status_code == 200, result.text
    assert (await client.post(url + '/spell-confirm', headers=headers, json=confirmation)).json() == result.json()
    if mode == 'miss':
        assert result.json()['damage'] == 0
        assert 'maneuver_damage' not in result.json()['dice_detail']
    else:
        dice = result.json()['dice_detail']
        assert dice['maneuver_damage']['total'] == (6 if mode == 'crit' else 3)
        assert result.json()['damage'] == dice['total']  # Public spell total is before defenses.
        assert result.json()['target_state']['damage'] == (dice['total'] // 2 if mode == 'resistance' else dice['total'])
    await db_session.refresh(session)
    actual = (result.json().get('target_state') or {}).get('damage', 0)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - actual


async def test_attacking_other_target_does_not_consume_feint(client, db_session, feint_battle):
    session, combat, hero, headers, attack, _, _ = feint_battle
    game = deepcopy(session.game_state)
    game['enemies'].append({**deepcopy(game['enemies'][0]), 'id': 'other', 'name': 'Other'})
    session.game_state = game
    combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'other': {'x': 5, 'y': 6}}
    await db_session.commit()
    await feint(client, feint_battle)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/attack-roll', headers=headers,
        json={**attack, 'target_id': 'other', 'request_id': str(uuid4())})
    assert prepared.status_code == 200, prepared.text
    assert not prepared.json().get('feinting_attack')
    await db_session.refresh(hero)
    assert EFFECT in hero.condition_durations
    # Decline the ordinary post-hit maneuver choice, if offered, before completing damage.
    if prepared.json().get('reaction_prompt'):
        prompt = prepared.json()['reaction_prompt']
        declined = await client.post(url + '/reaction', headers=headers, json={
            'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'decline',
            'target_id': 'other', 'pending_reaction_id': prompt['pending_reaction_id']})
        assert declined.status_code == 200, declined.text
    damage = await client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': prepared.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    prepared = await client.post(url + '/attack-roll', headers=headers, json=attack)
    assert prepared.status_code == 200, prepared.text
    assert REASON in prepared.json()['advantage_sources']
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations


@pytest.mark.parametrize('kind', ['direct', 'opportunity', 'ready', 'ai_spell', 'confusion'])
async def test_shared_attack_entries_honor_feint(client, db_session, feint_battle, monkeypatch, kind):
    from services import combat_attack_service, combat_ai_spell_service
    from services.combat_service import CombatService
    from services.combat_grid_service import has_ally_adjacent_to
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    from services.combat_ready_action_service import build_ready_attack_payload, resolve_ready_actions_for_movement
    from services.combat_direct_attack_service import prepare_direct_attack
    from services.combat_confusion_service import resolve_confusion_random_melee_attack
    session, combat, hero, _, _, _, _ = feint_battle
    await feint(client, feint_battle)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = deepcopy(combat.turn_states)
    state[hero.id]['reaction_used'] = False
    if kind == 'ready':
        state[hero.id]['ready_action'] = build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id='target', target_name='Target', trigger_match='leaves_reach')
    combat.turn_states = state
    if kind == 'ai_spell':
        hero.cantrips = ['火焰射线']
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    await db_session.commit()
    module = combat_ai_spell_service if kind == 'ai_spell' else combat_attack_service
    real, observed = module.roll_attack, []
    def track(*args, **kwargs):
        result = real(*args, **kwargs)
        observed.append(result)
        return result
    monkeypatch.setattr(module, 'roll_attack', track)
    if kind == 'direct':
        result = await prepare_direct_attack(db_session, combat=combat, session=session, player=hero,
            player_id=hero.id, target_id='target', enemies=session.game_state['enemies'], is_ranged=False)
        assert result.damage_roll['maneuver_damage']['total'] == 3
    elif kind == 'opportunity':
        result = await resolve_opportunity_attacks(db_session, session, combat, 'target',
            {'x': 6, 'y': 5}, {'x': 7, 'y': 5}, combat.entity_positions)
        assert result
    elif kind == 'ready':
        result = await resolve_ready_actions_for_movement(db=db_session, session=session, combat=combat,
            moving_id='target', old_pos={'x': 6, 'y': 5}, new_pos={'x': 7, 'y': 5},
            combat_service=CombatService(), has_ally_adjacent_to=has_ally_adjacent_to)
        assert result
    elif kind == 'confusion':
        result = await resolve_confusion_random_melee_attack(db_session, session=session, combat=combat,
            entity_id=hero.id, actor=hero, confusion_turn={'outcome': 'random_melee_attack'},
            enemies=session.game_state['enemies'])
        assert result
    else:
        state = deepcopy(session.game_state)
        result = await combat_ai_spell_service.resolve_ai_spell_action(db_session, session=session,
            actor_name=hero.name, is_enemy=False, caster=hero, actor_derived=hero.derived,
            decided_target_id='target', decided_reason='test',
            decision={'action_type': 'spell', 'action_name': '火焰射线', 'spell_level': 0},
            state=state, enemies=state['enemies'], enemies_alive=state['enemies'], all_characters=[],
            positions=combat.entity_positions, grid_data=combat.grid_data, turn_states=combat.turn_states, combat=combat)
        assert result and result.dice_detail, result
        assert result.dice_detail['maneuver_damage']['total'] == 3
    assert len(observed) == 1 and observed[0]['d20_selection'] == 'advantage'
    assert observed[0]['feinting_attack']['name'] == 'feinting'
    await db_session.commit()
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations and hero.class_resources['superiority_dice_remaining'] == 2


async def test_feint_owner_handoff_and_retry(client, db_session, feint_battle, sample_user):
    from models import User, SessionMember
    from api.auth import create_token
    from services.character_control_service import set_character_control
    session, combat, hero, headers, _, body, calls = feint_battle
    guest = User(id=str(uuid4()), username='feint-guest', password_hash='not-a-password')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}/maneuver'
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    first = await feint(client, feint_battle)
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    retry = await client.post(url, headers=guest_headers, json=body)
    assert retry.status_code == 200, retry.text
    assert retry.json() == first
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and calls == []


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
@pytest.mark.parametrize('spell', [False, True])
async def test_consumption_and_attack_receipt_commit_together(client, db_session, feint_battle, monkeypatch, stage, spell):
    from api.combat import attack_rolls, spell_rolls
    session, combat, hero, headers, attack, _, _ = feint_battle
    hero.cantrips = ['火焰射线']
    await db_session.commit()
    await feint(client, feint_battle)
    module = spell_rolls if spell else attack_rolls
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('feint roll commit fault')
    body = {'caster_id': hero.id, 'target_ids': ['target'], 'spell_name': '火焰射线', 'spell_level': 0,
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4())} if spell else attack
    url = f'/game/combat/{session.id}/' + ('spell-roll' if spell else 'attack-roll')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='feint roll commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(hero)
    assert (EFFECT in hero.condition_durations) == (stage == 'before_commit')
    assert hero.class_resources['superiority_dice_remaining'] == 2
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    maneuver = result.json()['attack_roll']['feinting_attack'] if spell else result.json()['maneuver']
    assert maneuver['name'] == 'feinting'
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()


async def test_automatic_damage_preserves_feint_and_end_combat_clears_it(client, db_session, feint_battle):
    session, combat, hero, headers, _, _, _ = feint_battle
    hero.known_spells = ['魔法飞弹']
    hero.prepared_spells = ['魔法飞弹']
    hero.spell_slots = {'1st': 1}
    await db_session.commit()
    await feint(client, feint_battle)
    url = f'/game/combat/{session.id}'
    body = {'caster_id': hero.id, 'target_ids': ['target'], 'spell_name': '魔法飞弹', 'spell_level': 1,
        'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4())}
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    result = await client.post(url + '/spell-confirm', headers=headers,
        json={'pending_spell_id': prepared.json()['pending_spell_id']})
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    assert EFFECT in hero.condition_durations
    assert 'maneuver_damage' not in result.json()['dice_detail']
    ended = await client.post(url + '/end', headers=headers)
    assert ended.status_code == 200, ended.text
    await db_session.refresh(hero)
    assert EFFECT not in hero.condition_durations and 'feinting' not in hero.conditions
    assert hero.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('near_hostile', [False, True])
async def test_enemy_spell_close_penalty_uses_party_not_fellow_enemies(db_session, feint_battle, near_hostile):
    from services.combat_ai_spell_service import _roll_ai_spell_attack
    from services.spell_service import spell_service
    from services.dnd_rules import roll_dice
    session, combat, hero, _, _, _, _ = feint_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies.append({**deepcopy(enemies[0]), 'id': 'friend'})
    positions = {**combat.entity_positions, 'friend': {'x': 6, 'y': 6},
        hero.id: {'x': 5 if near_hostile else 8, 'y': 5}}
    roll, _ = await _roll_ai_spell_attack(db_session, session=session, combat=combat,
        is_enemy=True, caster=enemies[0], actor_derived={'spell_attack_bonus': 5},
        spell_name='火焰射线', spell_data=spell_service.get('火焰射线'), spell_target=hero.id,
        enemies=enemies, all_characters=[{'id': hero.id, 'hp_current': hero.hp_current}],
        positions=positions, grid_data={}, turn_states={}, roll_dice_func=roll_dice)
    assert roll['disadvantage'] is near_hostile


@pytest.mark.parametrize('dead', [False, True])
async def test_unconscious_creature_is_not_a_corpse(client, db_session, feint_battle, dead):
    from models import Character
    session, combat, hero, headers, _, body, calls = feint_battle
    ally = Character(id=str(uuid4()), session_id=session.id, is_player=False,
        name='Downed companion', race='Human', char_class='Wizard', level=3,
        ability_scores=dict(hero.ability_scores), derived=calc_derived('Wizard', 3, hero.ability_scores),
        hp_current=0, conditions=['unconscious'], death_saves={'failures': 3 if dead else 1})
    db_session.add(ally)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': ally.id, 'is_companion': True}]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    result = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json={**body, 'target_id': ally.id})
    assert result.status_code == (400 if dead else 200), result.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if dead else 2)
    assert calls == []
