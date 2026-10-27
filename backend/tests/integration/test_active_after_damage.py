"""Ordinary weapon damage keeps post-damage spells attached to its saved result."""
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character
from tests.integration.test_active_concentration import decision
from tests.integration.test_active_hit_confirmation import hit_battle, attack  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def after_battle(db_session, hit_battle, monkeypatch):
    session, _, _, _, ward, actor, _ = hit_battle
    set_character_control(session, ward, user_id=session.user_id)
    ward.known_spells, ward.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    ward.class_resources = {'indomitable_remaining': 0}
    actor.known_spells, actor.spell_slots = [], {'1st': 2}
    actor.class_resources = {'indomitable_remaining': 0}
    monkeypatch.setattr('api.combat.reactions.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return hit_battle


async def begin(client, battle, dice):
    session, _, combat, headers, ward, actor, _ = battle
    dice(d20=[15], damage=[4])
    hit = await attack(client, battle)
    url = f'/game/combat/{session.id}'
    request = {'pending_attack_id': hit['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert damage.status_code == 200, damage.text
    result = damage.json()
    assert result['pending_after_damage'] and result['pending_save']
    assert not result['pending_concentration'] and not result['pending_retaliation']
    assert result['reaction_prompt']['resolution_stage'] == 'after_damage'
    assert result['reaction_prompt']['reactor_character_id'] == ward.id
    assert result['reaction_prompt']['target_hp_before_damage'] == 30
    assert result['reaction_prompt']['target_hp_after_damage'] == result['target_state']['hp_current']
    assert 'pending_active_aftermath' not in str(result)
    assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id]['pending_attack']['pending_after_damage']
    return url, request, result, choice(ward, combat, result['reaction_prompt'], 'hellish_rebuke')


@pytest.mark.parametrize('mode', ['failed_save', 'successful_save', 'decline', 'immune', 'temporary_hp', 'slot_lost', 'reaction_lost', 'omitted_target'])
async def test_damage_and_rebuke_are_paid_once_with_saved_original_rolls(client, db_session, after_battle, combat_server_dice, mode):
    _, _, combat, headers, ward, actor, _ = after_battle
    if mode == 'immune': actor.derived = {**actor.derived, 'immunities': ['fire']}
    if mode == 'temporary_hp': actor.class_resources = {**actor.class_resources, 'temporary_hp': 3}
    await db_session.commit()
    url, damage_request, first, reaction = await begin(client, after_battle, combat_server_dice)
    await db_session.refresh(ward)
    paid_hp = ward.hp_current
    if mode in {'slot_lost', 'reaction_lost'}:
        await db_session.refresh(combat)
        if mode == 'slot_lost': ward.spell_slots = {'1st': 0}
        else: combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=headers, json=reaction)).status_code == 409
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert prompt['can_react'] and prompt['options'] == []
    if mode in {'decline', 'slot_lost', 'reaction_lost'}: reaction['reaction_type'] = 'decline'
    if mode == 'omitted_target': reaction.pop('target_id')
    combat_server_dice(d20=[20 if mode == 'successful_save' else 1], damage=[4])
    done = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_save'] and not done.json()['pending_after_damage']
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == done.json()
    root = (await client.post(url + '/damage-roll', headers=headers, json=damage_request)).json()
    assert not root['pending_save'] and root['damage_rolls'] == first['damage_rolls']
    assert root['total_damage'] == first['total_damage']
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    expected = 0 if mode in {'decline', 'slot_lost', 'reaction_lost', 'immune'} else 4 if mode == 'successful_save' else 8
    assert actor.hp_current == 30 - max(0, expected - (3 if mode == 'temporary_hp' else 0))
    if mode == 'temporary_hp': assert root['actor_state']['temporary_hp'] == 0
    assert ward.hp_current == paid_hp
    assert ward.spell_slots['1st'] == (0 if mode == 'slot_lost' else 2 if mode in {'decline', 'reaction_lost'} else 1)
    assert 'pending_active_aftermath' not in combat.turn_states[actor.id] and 'pending_attack' not in combat.turn_states[actor.id]


async def prompt_for(client, url, headers, actor, key='pending_attack_reaction'):
    return (await client.get(url, headers=headers)).json()['turn_states'][actor.id][key]


@pytest.mark.parametrize('mode', ['absorb', 'decline', 'cutting', 'slot_lost'])
async def test_rebuke_damage_defense_after_save_uses_original_fire_roll(client, db_session, after_battle,
        combat_server_dice, mode):
    _, _, combat, headers, ward, actor, _ = after_battle
    actor.known_spells = ['Absorb Elements', 'Shield']
    if mode == 'cutting':
        from services.dnd_rules import calc_derived
        actor.char_class, actor.subclass, actor.level = 'Bard', 'Lore', 6
        actor.derived = {**calc_derived('Bard', 6, actor.ability_scores, 'Lore'), 'hp_max': 30, 'resistances': ['fire']}
        actor.class_resources = {'bardic_inspiration_remaining': 3}
    await db_session.commit()
    url, root_request, first, rebuke = await begin(client, after_battle, combat_server_dice)
    combat_server_dice(d20=[20], damage=[4])
    started = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert started.status_code == 200, started.text
    assert started.json()['pending_after_damage'] and started.json()['reaction_effect']['awaiting_damage']
    await db_session.refresh(actor)
    assert actor.hp_current == 30
    prompt = await prompt_for(client, url, headers, actor)
    options = {o['type'] for o in prompt['options']}
    assert options == ({'absorb_elements', 'cutting_words_damage'} if mode == 'cutting' else {'absorb_elements'})
    if mode == 'slot_lost':
        actor.spell_slots = {'1st': 0}
        await db_session.commit()
        denied = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'absorb_elements'))
        assert denied.status_code == 409
    answer = choice(actor, combat, prompt, 'cutting_words_damage' if mode == 'cutting' else 'decline' if mode in {'decline', 'slot_lost'} else 'absorb_elements')
    combat_server_dice(damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    assert not done.json()['pending_save']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()
    await db_session.refresh(actor)
    expected = 1 if mode == 'cutting' else 2 if mode == 'absorb' else 4
    assert actor.hp_current == 30 - expected
    saved = (await client.post(url + '/reaction', headers=headers, json=rebuke)).json()
    assert not saved['pending_save'] and not saved['reaction_effect']['awaiting_damage']
    assert saved['reaction_effect']['damage_dealt'] == expected
    assert saved['reaction_effect']['damage_roll']['total'] == 8
    assert saved['dice_result'] == saved['reaction_effect']
    root = (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()
    assert root['damage_rolls'] == first['damage_rolls'] and root['actor_state']['hp_current'] == actor.hp_current


@pytest.mark.parametrize('mode', ['decline', 'bardic', 'indomitable', 'concentration'])
async def test_rebuke_save_choices_then_concentration_keep_the_attack_open(client, db_session, after_battle,
        combat_server_dice, mode):
    _, _, combat, headers, ward, actor, _ = after_battle
    actor.class_resources = {'indomitable_remaining': 1,
        'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    if mode == 'concentration': actor.concentration = 'Bless'
    await db_session.commit()
    url, root_request, first, rebuke = await begin(client, after_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[4])
    started = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert started.status_code == 200, started.text
    assert started.json()['pending_after_damage']
    await db_session.refresh(actor)
    assert actor.hp_current == 30
    answers = []
    prompt = await prompt_for(client, url, headers, actor, 'pending_reaction_save')
    answers.append(decision(actor, combat, prompt, 'decline' if mode == 'decline' else 'bardic_reaction_save'))
    combat_server_dice(damage=[1])
    result = await client.post(url + '/reaction', headers=headers, json=answers[-1])
    assert result.status_code == 200, result.text
    prompt = await prompt_for(client, url, headers, actor, 'pending_indomitable')
    assert 'continuation' not in prompt
    await db_session.refresh(combat)
    assert combat.turn_states[actor.id]['pending_indomitable']['continuation']['kind'] == 'reaction_spell_save'
    answers.append(decision(actor, combat, prompt, 'indomitable' if mode == 'indomitable' else 'decline'))
    combat_server_dice(d20=[20 if mode == 'indomitable' else 1])
    result = await client.post(url + '/reaction', headers=headers, json=answers[-1])
    assert result.status_code == 200, result.text
    if mode == 'concentration':
        assert result.json()['pending_after_damage'] and result.json()['pending_concentration']
        prompt = await prompt_for(client, url, headers, actor, 'pending_indomitable')
        assert 'continuation' not in prompt
        await db_session.refresh(combat)
        assert combat.turn_states[actor.id]['pending_indomitable']['continuation']['kind'] == 'concentration'
        answers.append(decision(actor, combat, prompt))
        combat_server_dice(d20=[20])
        result = await client.post(url + '/reaction', headers=headers, json=answers[-1])
        assert result.status_code == 200, result.text
    assert not result.json()['pending_save']
    await db_session.refresh(actor)
    assert actor.hp_current == (26 if mode == 'indomitable' else 22)
    assert actor.class_resources['bardic_inspiration']['uses_remaining'] == int(mode == 'decline')
    assert actor.class_resources['indomitable_remaining'] == int(mode not in {'indomitable', 'concentration'})
    if mode == 'concentration': assert actor.concentration == 'Bless'
    for answer in [rebuke, *answers]:
        replay = await client.post(url + '/reaction', headers=headers, json=answer)
        assert replay.status_code == 200 and not replay.json()['pending_save'], replay.text
    caster_receipt = (await client.post(url + '/reaction', headers=headers, json=rebuke)).json()
    assert caster_receipt['reaction_effect']['damage_dealt'] == (4 if mode == 'indomitable' else 8)
    if mode == 'concentration': assert caster_receipt['reaction_effect']['concentration_check']['indomitable']
    assert (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()['damage_rolls'] == first['damage_rolls']


@pytest.mark.parametrize('mode', ['counter_rebuke', 'armor_source', 'both_initial_saves'])
async def test_chained_damage_has_separate_prompts_and_preserves_each_original_check(client, db_session, after_battle,
        combat_server_dice, mode):
    session, _, combat, headers, ward, actor, _ = after_battle
    actor.known_spells = ['Hellish Rebuke']
    if mode != 'counter_rebuke': apply_armor_of_agathys_to_character(ward, spell_level=2)
    if mode == 'armor_source': ward.known_spells = []
    if mode == 'both_initial_saves':
        from services.dnd_rules import calc_derived
        ward.level, ward.subclass = 10, 'Champion'
        ward.derived = {**calc_derived('Fighter', 10, ward.ability_scores, ward.subclass), 'hp_max': 30}
        actor.concentration, ward.concentration = 'Bless', 'Web'
        actor.class_resources = {**actor.class_resources, 'indomitable_remaining': 2}
        ward.class_resources = {**ward.class_resources, 'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[4])
    hit = await attack(client, after_battle)
    url, root_request = f'/game/combat/{session.id}', {'pending_attack_id': hit['pending_attack_id']}
    started = await client.post(url + '/damage-roll', headers=headers, json=root_request)
    assert started.status_code == 200, started.text
    first = started.json()
    if mode == 'both_initial_saves':
        assert first['pending_concentration'] and not first['pending_after_damage']
        for current in [actor, ward]:
            prompt = await prompt_for(client, url, headers, current, 'pending_indomitable')
            combat_server_dice(d20=[20])
            result = await client.post(url + '/reaction', headers=headers, json=decision(current, combat, prompt))
            assert result.status_code == 200, result.text
        assert result.json()['pending_after_damage']
    chain = [actor] if mode == 'armor_source' else [ward, actor]
    original_reactions = []
    for current in chain:
        prompt = await prompt_for(client, url, headers, current)
        assert prompt['resolution_stage'] == 'after_damage'
        answer = choice(current, combat, prompt, 'hellish_rebuke')
        original_reactions.append(answer)
        # Succeed at any current concentration check, while retaining the
        # separate original weapon/armor Indomitable records.
        combat_server_dice(d20=[20], damage=[4])
        result = await client.post(url + '/reaction', headers=headers, json=answer)
        assert result.status_code == 200, result.text
    assert not result.json()['pending_save']
    root = (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()
    await db_session.refresh(actor)
    await db_session.refresh(ward)
    assert root['target_new_hp'] == root['target_state']['hp_current'] == ward.hp_current
    assert root['actor_state']['hp_current'] == actor.hp_current
    assert root['target_state']['temporary_hp'] == ward.class_resources.get('temporary_hp', 0)
    assert root['damage_rolls'] == first['damage_rolls'] and root['total_damage'] == first['total_damage']
    assert actor.spell_slots['1st'] == 1
    assert ward.spell_slots['1st'] == (2 if mode == 'armor_source' else 1)
    if mode == 'both_initial_saves':
        assert root['concentration_check']['indomitable']
        assert root['target_state']['retaliation']['concentration_check']['indomitable']
        assert actor.concentration == 'Bless' and ward.concentration == 'Web'
    for answer in original_reactions:
        saved = (await client.post(url + '/reaction', headers=headers, json=answer)).json()
        assert not saved['pending_save'] and saved['reaction_effect']['damage_dealt'] == 4
        assert saved['reaction_effect']['damage_roll']['total'] == 8
        latest_target = actor if answer['character_id'] == ward.id else ward
        assert saved['target_state']['temporary_hp'] == latest_target.class_resources.get('temporary_hp', 0)


@pytest.mark.parametrize('mode', ['unknown', 'no_slot', 'used_reaction', 'downed', 'immune', 'too_far', 'invisible'])
async def test_ineligible_main_rebuke_does_not_hold_the_attack(client, db_session, after_battle,
        combat_server_dice, mode):
    session, _, combat, headers, ward, actor, body = after_battle
    if mode == 'unknown': ward.known_spells = []
    if mode == 'no_slot': ward.spell_slots = {'1st': 0}
    if mode == 'used_reaction': combat.turn_states = {**combat.turn_states, ward.id: {'reaction_used': True}}
    if mode == 'downed': ward.hp_current = 1
    if mode == 'immune': ward.derived = {**ward.derived, 'immunities': ['slashing']}
    if mode == 'too_far':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 20, 'y': 5}}
        body['action_type'] = 'ranged'
    if mode == 'invisible': actor.conditions = ['invisible']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[4])
    hit = await attack(client, after_battle)
    result = await client.post(f'/game/combat/{session.id}/damage-roll', headers=headers,
        json={'pending_attack_id': hit['pending_attack_id']})
    assert result.status_code == 200, result.text
    assert not result.json()['pending_save'] and not result.json()['pending_after_damage']
    await db_session.refresh(ward)
    assert ward.spell_slots['1st'] == (0 if mode == 'no_slot' else 2)


@pytest.mark.parametrize('phase,stage', [('damage', 'before'), ('damage', 'after'), ('spell', 'before'), ('spell', 'after'), ('defense', 'before'), ('defense', 'after')])
async def test_after_damage_commit_fault_restores_one_parent_and_child_result(client, db_session, after_battle,
        combat_server_dice, monkeypatch, phase, stage):
    import api.combat.attack_rolls as damage_module
    import services.combat_active_after_damage_service as after_module
    session, _, combat, headers, ward, actor, _ = after_battle
    if phase == 'defense':
        actor.known_spells = ['Absorb Elements']
        await db_session.commit()
    if phase == 'damage':
        combat_server_dice(d20=[15], damage=[4])
        hit = await attack(client, after_battle)
        url = f'/game/combat/{session.id}'
        root_request = request = {'pending_attack_id': hit['pending_attack_id']}
        suffix, module = '/damage-roll', damage_module
    else:
        url, root_request, _, request = await begin(client, after_battle, combat_server_dice)
        suffix, module = '/reaction', after_module
        if phase == 'defense':
            combat_server_dice(d20=[1], damage=[4])
            result = await client.post(url + '/reaction', headers=headers, json=request)
            assert result.status_code == 200, result.text
            request = choice(actor, combat, await prompt_for(client, url, headers, actor), 'absorb_elements')
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after': await original(db, session, **kwargs)
        raise RuntimeError('active after damage commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='active after damage commit fault'):
        await client.post(url + suffix, headers=headers, json=request)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert actor.hp_current == (30 if phase == 'damage' or stage == 'before' else 26 if phase == 'defense' else 22)
    assert ward.spell_slots['1st'] == (2 if phase == 'damage' or phase == 'spell' and stage == 'before' else 1)
    done = await client.post(url + suffix, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + suffix, headers=headers, json=request)).json() == done.json()
    if phase == 'damage':
        request = choice(ward, combat, done.json()['reaction_prompt'], 'decline')
        done = await client.post(url + '/reaction', headers=headers, json=request)
        assert done.status_code == 200, done.text
    assert not done.json()['pending_save']
    assert not (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()['pending_save']


async def test_concurrent_after_damage_choice_only_pays_and_rolls_once(client, db_session, after_battle,
        combat_server_dice, monkeypatch):
    import asyncio
    from unittest.mock import Mock
    import services.combat_reaction_spell_save_service as spells
    _, _, _, headers, ward, actor, _ = after_battle
    url, _, first, answer = await begin(client, after_battle, combat_server_dice)
    rolled = Mock(wraps=spells.roll_dice)
    monkeypatch.setattr(spells, 'roll_dice', rolled)
    combat_server_dice(d20=[1], damage=[4])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    assert results[0].json()['combat_revision'] == first['combat_revision'] + 1
    assert rolled.call_count == 1
    await db_session.refresh(ward)
    await db_session.refresh(actor)
    assert ward.spell_slots['1st'] == 1 and actor.hp_current == 22


async def test_private_choices_and_saved_results_follow_current_controllers(client, db_session, after_battle,
        sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, guard, combat, host, ward, actor, body = after_battle
    guest = User(id=str(uuid4()), username='active-after-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    actor.is_player, actor.user_id = True, guest.id
    actor.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=guard.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[4])
    hit = await client.post(url + '/attack-roll', headers=guest_headers, json=body)
    assert hit.status_code == 200, hit.text
    root_request = {'pending_attack_id': hit.json()['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=guest_headers, json=root_request)
    assert damage.status_code == 200 and damage.json()['pending_after_damage']
    assert damage.json()['reaction_prompt'] is None
    prompt = await prompt_for(client, url, host, ward)
    rebuke = choice(ward, combat, prompt, 'hellish_rebuke')
    assert (await client.post(url + '/reaction', headers=guest_headers, json=rebuke)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    started = await client.post(url + '/reaction', headers=host, json=rebuke)
    assert started.status_code == 200 and started.json()['pending_after_damage'], started.text
    assert started.json()['reaction_prompt'] is None
    assert 'pending_indomitable' not in (await client.get(url, headers=host)).json()['turn_states'][actor.id]
    answer = decision(actor, combat, await prompt_for(client, url, guest_headers, actor, 'pending_indomitable'))
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    by_user = {str(call.args[1]): call.args[2] for call in sent.await_args_list}
    assert by_user[sample_user.id]['reaction_prompt'] is None
    assert by_user[guest.id]['reaction_prompt']['trigger'] == 'failed_saving_throw'
    assert 'pending_active_aftermath' not in str(by_user)
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    combat_server_dice(d20=[20])
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert (await client.post(url + '/damage-roll', headers=guest_headers, json=root_request)).status_code == 403
    root = (await client.post(url + '/damage-roll', headers=host, json=root_request)).json()
    assert root['actor_state']['hp_current'] == 26 and not root['pending_save']
    assert (await client.post(url + '/reaction', headers=host, json=rebuke)).json()['reaction_effect']['damage_dealt'] == 4


async def test_fire_defense_receipt_refreshes_its_own_later_concentration(client, db_session, after_battle,
        combat_server_dice):
    _, _, combat, headers, ward, actor, _ = after_battle
    actor.known_spells, actor.concentration = ['Absorb Elements'], 'Bless'
    actor.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    url, root_request, _, rebuke = await begin(client, after_battle, combat_server_dice)
    combat_server_dice(d20=[20], damage=[4])
    start = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert start.status_code == 200, start.text
    defend = choice(actor, combat, await prompt_for(client, url, headers, actor), 'absorb_elements')
    combat_server_dice(d20=[1])
    result = await client.post(url + '/reaction', headers=headers, json=defend)
    assert result.status_code == 200 and result.json()['pending_concentration'], result.text
    prompt = await prompt_for(client, url, headers, actor, 'pending_indomitable')
    combat_server_dice(d20=[20])
    done = await client.post(url + '/reaction', headers=headers, json=decision(actor, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    replay = (await client.post(url + '/reaction', headers=headers, json=defend)).json()
    check = done.json()['concentration_check']
    assert check['indomitable'] and not check['broke']
    for key in ('reaction_effect', 'dice_result', 'special_action'):
        assert replay[key]['incoming_attack']['concentration_check'] == check
        assert replay[key]['incoming_attack']['damage'] == 2
    original = (await client.post(url + '/reaction', headers=headers, json=rebuke)).json()
    assert original['reaction_effect']['concentration_check'] == check
    assert original['reaction_effect']['damage_roll']['total'] == 8
    assert not (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()['pending_save']


@pytest.mark.parametrize('mode', ['surge', 'outcome', 'maneuver', 'source_down'])
async def test_attack_followups_wait_for_all_after_damage_choices(client, db_session, after_battle,
        combat_server_dice, mode):
    from sqlalchemy import select
    from models import CombatState
    session, guard, combat, headers, ward, actor, _ = after_battle
    combat_id = combat.id
    if mode == 'surge':
        combat.turn_states = {**combat.turn_states, actor.id: {'attacks_made': 1, 'attacks_max': 2,
            'action_used': False, 'additional_actions_remaining': 1}}
    if mode == 'outcome':
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 0} for e in session.game_state['enemies']]}
    if mode == 'source_down': actor.hp_current = 1
    if mode == 'maneuver':
        actor.subclass = 'Battle Master'
        actor.class_resources = {'superiority_dice_remaining': 4, 'maneuvers_known': ['maneuvering'], 'indomitable_remaining': 0}
    await db_session.commit()
    if mode == 'maneuver':
        combat_server_dice(d20=[15], damage=[3])
        hit = await attack(client, after_battle)
        url = f'/game/combat/{session.id}'
        selected = await client.post(url + '/reaction', headers=headers, json={
            'character_id': actor.id, 'combat_id': combat.id, 'target_id': guard.id,
            'reaction_type': 'maneuvering_attack', 'pending_reaction_id': hit['reaction_prompt']['pending_reaction_id']})
        assert selected.status_code == 200, selected.text
        root_request = {'pending_attack_id': hit['pending_attack_id']}
        damage = await client.post(url + '/damage-roll', headers=headers, json=root_request)
        assert damage.status_code == 200 and damage.json()['pending_after_damage'], damage.text
        first = damage.json()
        rebuke = choice(ward, combat, first['reaction_prompt'], 'hellish_rebuke')
    else:
        url, root_request, first, rebuke = await begin(client, after_battle, combat_server_dice)
    assert not first['combat_over'] and not first['pending_movement']
    await db_session.refresh(combat)
    assert not any(s.get('pending_maneuver_move') for s in combat.turn_states.values())
    if mode == 'surge': assert combat.turn_states[actor.id]['additional_actions_remaining'] == 1
    combat_server_dice(d20=[1], damage=[4])
    done = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert done.status_code == 200, done.text
    root = (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()
    assert not root['pending_after_damage'] and root['damage_rolls'] == first['damage_rolls']
    if mode == 'surge':
        assert root['turn_state']['additional_actions_remaining'] == root['turn_state']['attacks_made'] == 0
        assert root['turn_state']['attacks_previous_actions'] == 2 and not root['turn_state']['action_used']
    elif mode == 'outcome':
        assert done.json()['combat_over'] and root['combat_over']
        assert await db_session.scalar(select(CombatState).where(CombatState.id == combat_id)) is None
        assert (await client.post(url + '/reaction', headers=headers, json=rebuke)).json() == done.json()
    elif mode == 'source_down':
        assert root['actor_state']['hp_current'] == 0 and not root['pending_save']
    else:
        assert root['pending_movement'] and done.json()['pending_movement']
        await db_session.refresh(combat)
        prompt = combat.turn_states[guard.id]['pending_maneuver_move']
        move = {'character_id': guard.id, 'combat_id': combat_id, 'target_id': ward.id,
            'reaction_type': 'decline', 'pending_reaction_id': prompt['pending_reaction_id']}
        result = await client.post(url + '/reaction', headers=headers, json=move)
        assert result.status_code == 200, result.text
        root = (await client.post(url + '/damage-roll', headers=headers, json=root_request)).json()
        assert not root['pending_save'] and not root['pending_movement']


@pytest.mark.parametrize('defense', ['absorb_elements', 'decline'])
async def test_deferred_armor_damage_enters_after_damage_queue_only_once(client, db_session, after_battle,
        combat_server_dice, defense):
    session, _, combat, headers, ward, actor, _ = after_battle
    apply_armor_of_agathys_to_character(ward, spell_level=2)
    actor.known_spells = ['Absorb Elements', 'Hellish Rebuke']
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[4])
    hit = await attack(client, after_battle)
    url, request = f'/game/combat/{session.id}', {'pending_attack_id': hit['pending_attack_id']}
    first = await client.post(url + '/damage-roll', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_retaliation'], first.text
    armor = choice(actor, combat, first.json()['reaction_prompt'], defense)
    result = await client.post(url + '/reaction', headers=headers, json=armor)
    assert result.status_code == 200 and result.json()['pending_after_damage'], result.text
    assert not result.json()['pending_retaliation']
    result = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await prompt_for(client, url, headers, ward), 'decline'))
    assert result.status_code == 200, result.text
    if defense == 'decline':
        prompt = await prompt_for(client, url, headers, actor)
        assert prompt['damage_source'] == 'armor_of_agathys' and prompt['incoming_damage'] == 10
        assert prompt['target_hp_before_damage'] == 30 and prompt['target_hp_after_damage'] == 20
        combat_server_dice(d20=[1], damage=[4])
        result = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'hellish_rebuke'))
        assert result.status_code == 200 and result.json()['pending_after_damage'], result.text
        prompt = await prompt_for(client, url, headers, ward)
        assert prompt['damage_source'] == 'hellish_rebuke'
        result = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt, 'decline'))
        assert result.status_code == 200, result.text
    assert not result.json()['pending_after_damage'] and not result.json()['pending_save']
    root = (await client.post(url + '/damage-roll', headers=headers, json=request)).json()
    assert root['damage_rolls'] == first.json()['damage_rolls']
    assert root['target_state']['retaliation']['damage'] == (5 if defense == 'absorb_elements' else 10)
    assert not root['target_state']['retaliation']['awaiting_damage']
    await db_session.refresh(actor)
    assert actor.hp_current == (25 if defense == 'absorb_elements' else 20)
    assert actor.spell_slots['1st'] == 1
    saved = (await client.post(url + '/reaction', headers=headers, json=armor)).json()
    assert not saved['pending_save'] and not saved['pending_after_damage']
