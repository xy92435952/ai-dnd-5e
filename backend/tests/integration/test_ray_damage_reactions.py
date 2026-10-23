"""Each paid ray pauses with its original damage and resumes through its parent."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ready_scorching_ray import prepare as prepare_ready
from tests.integration.test_scorching_ray import rays, ward as add_ward, prepare as prepare_rays, react  # noqa: F401
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration
KINDS = ['character', 'ai', 'ready_character', 'ready_enemy']


async def test_two_defenders_absorb_separately_and_old_receipts_follow_all_rays(client, db_session,
        rays, combat_server_dice):
    _, _, combat, headers, body = rays
    first = await add_ward(db_session, rays, 'First defender')
    second = await add_ward(db_session, rays, 'Second defender')
    first.known_spells = second.known_spells = ['Absorb Elements']
    body['target_ids'] = [first.id, second.id, first.id]
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, request = await prepare_rays(client, rays)
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    one, waiting = await react(client, url, headers, combat, first, 'absorb_elements')
    assert waiting['pending_defense'] and waiting['reaction_prompt'] is None
    _, done = await react(client, url, headers, combat, second, 'absorb_elements')
    assert not done['pending_defense']
    assert [ray['damage'] for ray in done['dice_detail']['rays']] == [5, 5, 5]
    targets = {state['target_id']: state for state in done['target_results']}
    assert targets[first.id]['new_hp'] == 90 and targets[second.id]['new_hp'] == 95
    old = (await client.post(url + '/reaction', headers=headers, json=one)).json()
    assert not old['pending_defense'] and old['target_results'] == done['target_results']
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert first.spell_slots['1st'] == second.spell_slots['1st'] == 2


async def test_self_target_damage_reaction_preserves_cast_and_reaction_costs(client, db_session,
        rays, combat_server_dice):
    _, caster, combat, headers, body = rays
    caster.known_spells = ['Scorching Ray', 'Absorb Elements']
    caster.spell_slots = {**caster.spell_slots, '1st': 2}
    caster.hp_current = 100
    body['target_ids'] = [caster.id]
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, request = await prepare_rays(client, rays)
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['reaction_prompt'], waiting.text
    _, done = await react(client, url, headers, combat, caster, 'absorb_elements')
    assert not done['pending_defense']
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.hp_current == 85 and caster.spell_slots['1st'] == caster.spell_slots['2nd'] == 1
    state = combat.turn_states[caster.id]
    assert state['action_used'] and state['reaction_used'] and 'pending_spell' not in state


async def start(client, db, battle, turn_intent, monkeypatch, *, kind, mode='absorb_elements'):
    session, caster, combat, headers, body, ward = battle
    ward.known_spells = ['Absorb Elements']
    if mode == 'concentration':
        ward.known_spells = []
    if mode == 'after_damage':
        ward.known_spells = ['Hellish Rebuke']
    if mode == 'shield_then_absorb':
        ward.known_spells.append('Shield')
    elif mode in {'uncanny_dodge', 'cutting_words_damage'}:
        ward.known_spells = []
        ward.char_class, ward.subclass = ('Rogue', 'Thief') if mode == 'uncanny_dodge' else ('Bard', 'Lore')
        ward.level = 10
        ward.derived = {**calc_derived(ward.char_class, 10, ward.ability_scores, ward.subclass),
            'ac': 15, 'hp_max': 100, 'resistances': ['fire']}
        ward.class_resources = {'bardic_inspiration_remaining': 4}
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    await db.commit()
    decision = None
    url = f'/game/combat/{session.id}'
    if kind.startswith('ready_'):
        _, request, source = await prepare_ready(client, db, battle, turn_intent,
            kind='character' if kind == 'ready_character' else 'enemy')
        response = await post_with_ready_release(client, url, '/move', headers=headers, json=request)
    elif kind == 'ai':
        from services import ai_combat_agent
        enemy = {'id': 'target', 'name': 'Enemy mage', 'hp_current': 100,
            'known_spells': ['灼热射线'], 'spell_slots': {'2nd': 2}, 'conditions': [],
            'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14, 'spell_attack_bonus': 6}}
        session.game_state = {**session.game_state, 'enemies': [enemy]}
        combat.turn_order = [combat.turn_order[-1], combat.turn_order[0], combat.turn_order[1]]
        decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '灼热射线',
            'spell_level': 2, 'target_id': ward.id, 'reason': 'fixed test', '_planned': True})
        monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
        monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
        monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
        await db.commit()
        request, source = {'expected_turn_token': '1:0:target'}, 'target'
        response = await client.post(url + '/ai-turn', headers=headers, json=request)
    else:
        body.update(spell_name='灼热射线', spell_level=2, target_ids=[ward.id])
        prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
        assert prepared.status_code == 200, prepared.text
        request, source = {'pending_spell_id': prepared.json()['pending_spell_id']}, caster.id
        response = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert response.status_code == 200, response.text
    return url, request, source, response.json(), decision


async def prompt(client, url, headers, ward):
    snapshot = (await client.get(url, headers=headers)).json()
    for private in ('ray_damage', 'ray_sequence', 'hit_resolution'):
        assert private not in str(snapshot)
    return snapshot['turn_states'][ward.id]['pending_attack_reaction']


@pytest.mark.parametrize('kind', KINDS)
async def test_critical_absorption_checks_concentration_after_resistance_and_temp_hp(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    from services import combat_ray_concentration_service as effects
    _, _, combat, headers, _, ward = shield_battle
    ward.concentration = 'Bless'
    ward.class_resources = {'temporary_hp': 5}
    await db_session.commit()
    check = AsyncMock(wraps=effects.do_concentration_check)
    monkeypatch.setattr(effects, 'do_concentration_check', check)
    combat_server_dice(d20=[20], damage=[6])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent, monkeypatch, kind=kind)
    assert check.await_count == 0
    p = await prompt(client, url, headers, ward)
    assert p['incoming_damage'] == 24
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, p, 'absorb_elements'))
    assert done.status_code == 200, done.text
    assert check.await_count == 3 and [call.args[1] for call in check.await_args_list] == [12, 12, 12]
    await db_session.refresh(ward)
    assert ward.hp_current == 69 and ward.concentration == 'Bless'
    targets = done.json()['target_results']
    assert targets[0]['temporary_hp'] == 0 and targets[0]['spell_slots']['1st'] == 2


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('mode', ['absorb_elements', 'shield_then_absorb', 'decline_then_absorb',
    'uncanny_dodge', 'cutting_words_damage'])
async def test_ray_damage_reaction_preserves_rolls_and_parent(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    import services.spell_service as damage_service
    rolled = Mock(wraps=damage_service.roll_dice)
    monkeypatch.setattr(damage_service, 'roll_dice', rolled)
    url, root_request, source, waiting, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode=mode)
    first = None
    if mode == 'shield_then_absorb':
        assert rolled.call_count == 0
        first = choice(ward, combat, await prompt(client, url, headers, ward), 'decline')
        response = await client.post(url + '/reaction', headers=headers, json=first)
        assert response.status_code == 200, response.text
        waiting = response.json()
    assert rolled.call_count == 1
    p = await prompt(client, url, headers, ward)
    assert p['resolution_stage'] == 'before_damage'
    assert p['spell_name'] == '灼热射线' and p['ray_progress'] == {'current': 1, 'total': 3}
    assert '伤害减免' in (waiting['ready_action_results'][-1]['narration']
        if kind.startswith('ready_') and mode != 'shield_then_absorb' else waiting['narration'])
    assert not {'shield', 'cutting_words', 'parry'} & {o['type'] for o in p['options']}
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    wrong_stage = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, p, 'shield'))
    assert wrong_stage.status_code == 409, wrong_stage.text
    if mode == 'decline_then_absorb':
        first = choice(ward, combat, p, 'decline')
        response = await client.post(url + '/reaction', headers=headers, json=first)
        assert response.status_code == 200, response.text
        assert rolled.call_count == 2
        p = await prompt(client, url, headers, ward)
    reaction = mode if mode in {'uncanny_dodge', 'cutting_words_damage'} else 'absorb_elements'
    answer = choice(ward, combat, p, reaction)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    result = a.json()
    assert not result.get('pending_defense') and not result.get('pending_movement')
    assert rolled.call_count == 3
    expected = 12 if reaction in {'uncanny_dodge', 'cutting_words_damage'} else 20 if mode == 'decline_then_absorb' else 15
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert ward.hp_current == 100 - expected
    assert ward.spell_slots['1st'] == (2 if reaction == 'absorb_elements' else 3)
    assert combat.turn_states[ward.id]['reaction_used']
    if reaction == 'absorb_elements':
        assert 'fire_resistance' in ward.conditions
    if first:
        replay = (await client.post(url + '/reaction', headers=headers, json=first)).json()
        assert not replay['pending_defense']
    if kind.startswith('ready_'):
        moved = (await client.post(url + '/move', headers=headers, json=root_request)).json()
        assert not moved['pending_movement'] and moved['movement_used'] == 1
        rays = moved['ready_action_results'][0]['dice_detail']['rays']
        assert not combat.turn_states[source].get('pending_spell')
    elif kind == 'character':
        cast = (await client.post(url + '/spell-confirm', headers=headers, json=root_request)).json()
        assert not cast.get('pending_defense')
        rays = cast['dice_detail']['rays']
    else:
        assert decision.await_count == 1
        rays = result['dice_result']['dice']['rays']
    assert len(rays) == 3 and sum(r['damage'] for r in rays) == expected
    assert rays[1 if mode == 'decline_then_absorb' else 0]['dice_detail']['damage_reaction']['type'] == reaction
    assert (caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('after_commit', [False, True])
async def test_damage_choice_commit_fault_and_concurrent_retry(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, source, _, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind)
    first = choice(ward, combat, await prompt(client, url, headers, ward), 'decline')
    waiting = await client.post(url + '/reaction', headers=headers, json=first)
    assert waiting.status_code == 200, waiting.text
    answer = choice(ward, combat, await prompt(client, url, headers, ward), 'absorb_elements')
    if kind == 'ai':
        import services.combat_ai_spell_save_decision_service as revisions
    else:
        import services.state_revision_service as revisions
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray damage commit failed')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray damage commit failed'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', commit)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert ward.hp_current == 80 and ward.spell_slots['1st'] == 2
    assert (caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    replay = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not replay['pending_defense']
    if decision:
        assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_missing_slot_rejects_choice_without_losing_original_damage(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind)
    p = await prompt(client, url, headers, ward)
    await db_session.refresh(ward)
    ward.spell_slots = {'1st': 0}
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, p, 'absorb_elements'))
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    assert ward.hp_current == 100
    p = await prompt(client, url, headers, ward)
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and ward.spell_slots['1st'] == 0


@pytest.mark.parametrize('kind', KINDS)
async def test_private_damage_prompt_transfers_to_new_operator(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, decision = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind)
    for obj in (session, caster, combat, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-damage-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    answer = choice(ward, combat, await prompt(client, url, guest_headers, ward), 'decline')
    host_state = (await client.get(url, headers=host)).json()
    assert 'ray_damage' not in str(host_state) and 'pending_attack_reaction' not in str(host_state)
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    waiting = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert waiting.status_code == 200, waiting.text
    next_choice = choice(ward, combat, await prompt(client, url, guest_headers, ward), 'absorb_elements')
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=next_choice)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=next_choice)
    assert done.status_code == 200 and not done.json().get('pending_defense'), done.text
    assert sent.await_count > 0 and all('ray_damage' not in str(call.args[2]) for call in sent.await_args_list)
    await db_session.refresh(ward)
    assert ward.hp_current == 80 and ward.spell_slots['1st'] == 2
    if decision:
        assert decision.await_count == 1
