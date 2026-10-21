import asyncio
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_incoming_attack_timing import incoming_battle, ai_turn, legendary_battle, legendary_hit  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind,level', [('normal', 3), ('normal', 10), ('normal', 18),
    ('resistance', 10), ('temporary_hp', 10), ('critical', 10), ('decline', 10), ('negative_dex', 3)])
async def test_parry_precedes_damage_and_replays_one_server_die(client, db_session, incoming_battle, combat_server_dice, kind, level):
    session, hero, combat, headers, decision = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', level
    hero.ability_scores = {**hero.ability_scores, 'dex': 4 if kind == 'negative_dex' else 14}
    hero.derived = {**calc_derived('Fighter', level, hero.ability_scores, hero.subclass), 'hp_max': 30, 'ac': 14}
    hero.known_spells, hero.prepared_spells = [], []
    hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3, 'indomitable_remaining': 0}
    if kind == 'resistance': hero.derived = {**hero.derived, 'resistances': ['slashing']}
    if kind == 'temporary_hp': hero.class_resources = {**hero.class_resources, 'temporary_hp': 5}
    await db_session.commit()
    combat_server_dice(d20=[20 if kind == 'critical' else 12], damage=[6])
    first = await ai_turn(client, incoming_battle)
    assert first['reaction_prompt'], first
    assert any(item['type'] == 'parry' for item in first['reaction_prompt']['options'])
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 and hero.class_resources['superiority_dice_remaining'] == 3
    pending = combat.turn_states[hero.id]['pending_attack_reaction']
    raw = pending['events'][0]['damage']
    combat_server_dice(d20=[20], damage=[1 if kind == 'negative_dex' else 3])
    body = {'character_id': hero.id, 'combat_id': combat.id,
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id'],
        'reaction_type': 'decline' if kind == 'decline' else 'parry'}
    url = f'/game/combat/{session.id}/reaction'
    responses = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    assert responses[0].json() == responses[1].json()
    response = responses[0].json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    reduction = 0 if kind in {'decline', 'negative_dex'} else 5
    expected = max(0, raw - reduction)
    if kind == 'resistance': expected //= 2
    assert hero.hp_current == 30 - max(0, expected - (5 if kind == 'temporary_hp' else 0))
    assert hero.class_resources['superiority_dice_remaining'] == (3 if kind == 'decline' else 2)
    assert bool(combat.turn_states[hero.id].get('reaction_used')) == (kind != 'decline')
    if kind != 'decline':
        parry = response['reaction_effect']['parry']
        assert parry['reduction'] == reduction
        assert parry['faces'] == (8 if level < 10 else 10 if level < 18 else 12)
        assert len(parry['rolls']) == 1  # Incoming critical hits never double a defensive die.
        assert response['reaction_effect']['incoming_attack']['damage'] == expected
        assert response['dice_roll']['rolls'] == parry['rolls']
    assert decision.await_count == 1


@pytest.mark.parametrize('kind', ['ranged', 'miss', 'self', 'immune', 'used', 'empty', 'unknown', 'old_stage', 'no_stage', 'old_basis'])
async def test_parry_is_only_offered_for_an_eligible_unapplied_melee_hit(db_session, incoming_battle, kind):
    from services.combat_incoming_attack_service import capture_incoming_hit
    from services.combat_reaction_prompt_service import build_reaction_prompt
    from types import SimpleNamespace
    _, hero, _, _, _ = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 3
    hero.class_resources = {'maneuvers_known': [] if kind == 'unknown' else ['parry'],
        'superiority_dice_remaining': 0 if kind == 'empty' else 3}
    hero.known_spells, hero.prepared_spells = [], []
    if kind == 'immune': hero.derived = {**hero.derived, 'immunities': ['slashing']}
    attack = {'hit': kind != 'miss', 'attack_total': 20, 'target_ac': 14, 'is_crit': False}
    pending = capture_incoming_hit(hero, attacker_id=hero.id if kind == 'self' else 'enemy',
        attacker_name='Enemy', attack_roll=attack, damage=8, damage_type='slashing', is_ranged=kind == 'ranged')
    if kind == 'old_stage': pending['resolution_stage'] = 'after_damage'
    if kind == 'no_stage': pending.pop('resolution_stage')
    if kind == 'old_basis': pending.pop('damage_basis')
    before = deepcopy(hero.class_resources)
    _, available, prompt = build_reaction_prompt(hero, {'pending_attack_reaction': pending, 'reaction_used': kind == 'used'},
        hero.id, 'Enemy', 'enemy', 8, SimpleNamespace(attack_roll=attack))
    assert not available and prompt is None
    assert hero.class_resources == before


@pytest.fixture
async def parry_battle(incoming_battle, db_session):
    session, hero, combat, headers, decision = incoming_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 10
    hero.ability_scores = {**hero.ability_scores, 'dex': 14}
    hero.derived = {**calc_derived('Fighter', 10, hero.ability_scores, hero.subclass), 'hp_max': 30, 'ac': 14}
    hero.known_spells, hero.prepared_spells = [], []
    hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 3, 'indomitable_remaining': 0}
    await db_session.commit()
    return incoming_battle


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_parry_commit_fault_replays_without_repaying(client, db_session, parry_battle, monkeypatch, combat_server_dice, stage):
    from api.combat import reactions
    session, hero, combat, headers, _ = parry_battle
    first = await ai_turn(client, parry_battle)
    body = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
    combat_server_dice(d20=[20], damage=[3])
    original = reactions.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('parry commit fault')
    monkeypatch.setattr(reactions, 'commit_revisioned', fail)
    url = f'/game/combat/{session.id}/reaction'
    with pytest.raises(RuntimeError, match='parry commit fault'):
        await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(reactions, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if stage == 'before_commit' else 2)
    if stage == 'before_commit': assert 'pending_attack_reaction' in combat.turn_states[hero.id]
    recovered = await client.post(url, headers=headers, json=body)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url, headers=headers, json=body)).json() == recovered.json()
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_only_current_owner_can_choose_and_recover_parry(client, db_session, parry_battle, sample_user):
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, combat, headers, _ = parry_battle
    first = await ai_turn(client, parry_battle)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='parry-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']}
    url = f'/game/combat/{session.id}/reaction'
    assert (await client.post(url, headers=guest_headers, json=body)).status_code == 403
    assert (await client.post(url, headers=headers, json={**body, 'target_id': 'other'})).status_code == 409
    chosen = await client.post(url, headers=headers, json=body)
    assert chosen.status_code == 200, chosen.text
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_headers, json=body)).json() == chosen.json()
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_parry_zero_damage_preserves_concentration_but_not_prevents_melee_hit_retaliation(client, db_session,
        parry_battle, legendary_battle, boss_window_intent, combat_server_dice):
    session, hero, combat, headers, _ = parry_battle
    hero.hp_current = 2
    hero.class_resources = {**hero.class_resources, 'temporary_hp': 1,
        'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
    await db_session.commit()
    first = await legendary_hit(client, legendary_battle, boss_window_intent)
    assert first['reaction_prompt'] and first['damage'] == 0
    combat_server_dice(d20=[20], damage=[8])
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']})
    assert response.status_code == 200, response.text
    incoming = response.json()['reaction_effect']['incoming_attack']
    assert incoming['damage'] == 0 and not incoming['hit_blocked'] and not incoming['concentration_check']
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.hp_current == 2 and hero.concentration == 'Bless'
    assert hero.class_resources['temporary_hp'] == 1 and hero.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 95


async def test_parry_resumes_remaining_ai_attacks_without_new_decision_or_second_reaction(client, db_session, parry_battle):
    session, hero, combat, headers, decision = parry_battle
    first = await ai_turn(client, parry_battle)
    response = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
        'pending_reaction_id': first['reaction_prompt']['pending_reaction_id']})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    hp_after_parry = hero.hp_current
    continued = await ai_turn(client, parry_battle)
    assert not continued.get('reaction_prompt') and continued['next_turn_index'] == 1
    assert decision.await_count == 1
    await db_session.refresh(hero)
    assert hero.hp_current < hp_after_parry and hero.class_resources['superiority_dice_remaining'] == 2
