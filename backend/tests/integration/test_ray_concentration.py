"""A failed concentration save pauses the already-damaged ray, not the cast."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, KINDS
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def configure(db, battle, *, automatic=False, war_caster=False):
    _, _, _, _, _, ward = battle
    await configure_ward(db, ward, automatic=automatic, war_caster=war_caster)


async def configure_ward(db, ward, *, automatic=False, war_caster=False):
    ward.char_class, ward.subclass, ward.level = 'Fighter', 'Champion', 17
    if war_caster:
        ward.feats = [{'name': 'War Caster'}]
        ward.ability_scores = {**ward.ability_scores, 'con': 10}
    ward.derived = {**calc_derived('Fighter', 17, ward.ability_scores, 'Champion', feats=ward.feats), 'hp_max': 100, 'ac': 15}
    ward.class_resources = {'indomitable_remaining': 3}
    ward.proficient_saves = []
    ward.is_player = not automatic
    ward.concentration = 'Bless'
    await db.commit()


async def save_prompt(client, url, headers, ward):
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_damage' not in str(snapshot) and "'source': 'ray_spell'" not in str(snapshot)
    p = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert 'continuation' not in p
    assert p['damage_applied'] and p['ray_progress']['total'] == 3
    return p


def save_choice(ward, combat, p, kind='indomitable', die=None):
    return {'character_id': ward.id, 'combat_id': combat.id, 'pending_reaction_id': p['pending_reaction_id'],
        'reaction_type': kind, 'target_id': ward.id, **({'indomitable_die': die} if die else {})}


def rays_from_result(kind, data):
    if kind.startswith('ready_'):
        return data['movement_result']['ready_action_results'][-1]['dice_detail']['rays']
    return data['dice_result']['dice']['rays'] if kind == 'ai' else data['dice_detail']['rays']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('mode', ['success', 'decline', 'reroll_fails', 'absorb_first'])
async def test_concentration_preserves_first_damage_and_continues_remaining_rays(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle)
    import services.spell_service as dice_service
    damage = Mock(wraps=dice_service.roll_dice)
    monkeypatch.setattr(dice_service, 'roll_dice', damage)
    combat_server_dice(d20=[15, 1], damage=[5])
    url, root_request, source, waiting, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='absorb_elements' if mode == 'absorb_first' else 'concentration')
    first_defense = None
    if mode == 'absorb_first':
        snapshot = (await client.get(url, headers=headers)).json()
        first_defense = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'], 'absorb_elements')
        answer = await client.post(url + '/reaction', headers=headers, json=first_defense)
        assert answer.status_code == 200, answer.text
        waiting = answer.json()
    p = await save_prompt(client, url, headers, ward)
    await db_session.refresh(ward)
    assert ward.hp_current == (95 if mode == 'absorb_first' else 90) and ward.concentration == 'Bless'
    assert damage.call_count == 1
    if kind.startswith('ready_') and mode != 'absorb_first':
        assert waiting['ready_action_results'][-1]['damage'] == 10
    else:
        assert waiting['target_results'][0]['damage'] == (5 if mode == 'absorb_first' else 10)
    if mode == 'decline':
        combat_server_dice(d20=[15], damage=[5])
    elif mode == 'reroll_fails':
        combat_server_dice(d20=[1, 15, 15], damage=[5])
    else:
        combat_server_dice(d20=[20, 15, 20, 15, 20], damage=[5])
    answer = save_choice(ward, combat, p, 'decline' if mode == 'decline' else 'indomitable')
    one, two = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert one.status_code == two.status_code == 200 and one.json() == two.json(), (one.text, two.text)
    done = one.json()
    assert not done.get('pending_concentration') and not done.get('pending_movement')
    rays = rays_from_result(kind, done)
    assert len(rays) == 3 and [ray['damage'] for ray in rays] == ([5] * 3 if mode == 'absorb_first' else [10] * 3)
    assert rays[0]['dice_detail']['concentration_check']['broke'] == (mode in {'decline', 'reroll_fails'})
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert ward.hp_current == (85 if mode == 'absorb_first' else 70)
    assert ward.concentration == (None if mode in {'decline', 'reroll_fails'} else 'Bless')
    assert ward.class_resources['indomitable_remaining'] == (3 if mode == 'decline' else 2)
    assert bool(combat.turn_states[ward.id]['reaction_used']) == (mode == 'absorb_first')
    assert 'pending_indomitable' not in combat.turn_states.get(ward.id, {})
    assert (caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    if mode != 'decline':
        assert done['dice_roll']['label'] == '不屈：专注豁免'
    if first_defense:
        old = (await client.post(url + '/reaction', headers=headers, json=first_defense)).json()
        assert not old.get('pending_concentration') and not old['pending_defense']
        assert not old.get('concentration_check')
        assert (old.get('dice_roll') or {}).get('label') != '不屈：专注豁免'
    if kind == 'character':
        root = (await client.post(url + '/spell-confirm', headers=headers, json=root_request)).json()
        assert root['target_results'] == done['target_results'] and not root.get('pending_concentration')
    elif kind.startswith('ready_'):
        root = (await client.post(url + '/move', headers=headers, json=root_request)).json()
        assert root == done['movement_result']
    if decision:
        assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_three_separate_failed_saves_keep_each_damage_and_old_receipts(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, kind):
    _, _, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle)
    combat_server_dice(d20=[15, 1], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind, mode='concentration')
    requests = []
    for index in range(3):
        p = await save_prompt(client, url, headers, ward)
        assert p['ray_progress']['current'] == index + 1
        await db_session.refresh(ward)
        assert ward.hp_current == 90 - index * 10
        combat_server_dice(d20=[20, 15, 1], damage=[5])
        requests.append(save_choice(ward, combat, p))
        response = await client.post(url + '/reaction', headers=headers, json=requests[-1])
        assert response.status_code == 200, response.text
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and ward.concentration == 'Bless'
    assert ward.class_resources['indomitable_remaining'] == 0
    for request in requests:
        old = await client.post(url + '/reaction', headers=headers, json=request)
        assert old.status_code == 200 and not old.json().get('pending_concentration'), old.text
        assert len(rays_from_result(kind, old.json())) == 3
        assert old.json()['class_resources']['indomitable_remaining'] == 0


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('after_commit', [False, True])
async def test_concentration_commit_fault_does_not_repeat_paid_injury(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle)
    combat_server_dice(d20=[15, 1], damage=[5])
    url, _, source, _, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='concentration')
    answer = save_choice(ward, combat, await save_prompt(client, url, headers, ward))
    if kind == 'ai':
        import services.combat_ai_spell_save_decision_service as revisions
    else:
        import services.state_revision_service as revisions
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray concentration commit failed')
    combat_server_dice(d20=[20, 15, 20, 15, 20], damage=[5])
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray concentration commit failed'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', commit)
    for obj in (ward, caster, combat, session):
        await db_session.refresh(obj)
    assert ward.hp_current == (70 if after_commit else 90)
    assert ward.class_resources['indomitable_remaining'] == (2 if after_commit else 3)
    combat_server_dice(d20=[20, 15, 20, 15, 20], damage=[5])
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    for obj in (ward, caster, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 70 and ward.class_resources['indomitable_remaining'] == 2
    assert (caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    if decision:
        assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_concentration_choice_follows_operator_and_ws_hides_continuation(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    await configure(db_session, shield_battle)
    combat_server_dice(d20=[15, 1], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind, mode='concentration')
    for obj in (session, caster, combat, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-concentration-guest', password_hash='not-a-login')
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
    answer = save_choice(ward, combat, await save_prompt(client, url, guest_headers, ward))
    host_state = (await client.get(url, headers=host)).json()
    assert 'pending_indomitable' not in str(host_state) and 'ray_damage' not in str(host_state)
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20, 15, 1], damage=[5])
    waiting = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert waiting.status_code == 200, waiting.text
    next_choice = save_choice(ward, combat, await save_prompt(client, url, guest_headers, ward))
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=next_choice)).status_code == 403
    combat_server_dice(d20=[20, 15, 20], damage=[5])
    done = await client.post(url + '/reaction', headers=host, json=next_choice)
    assert done.status_code == 200 and not done.json().get('pending_concentration'), done.text
    assert sent.await_count > 0
    for call in sent.await_args_list:
        event = str(call.args[2])
        assert 'ray_damage' not in event and "'source': 'ray_spell'" not in event
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and ward.class_resources['indomitable_remaining'] == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_war_caster_selects_only_one_die_and_retains_other(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, war_caster=True)
    combat_server_dice(d20=[15, 1, 2], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='concentration')
    p = await save_prompt(client, url, headers, ward)
    assert p['save_result']['d20'] == 2 and p['save_result']['other_roll'] == 1
    assert len(p['options']) == 2
    combat_server_dice(d20=[20, 15, 20, 20, 15, 20, 20], damage=[5])
    done = await client.post(url + '/reaction', headers=headers, json=save_choice(ward, combat, p, die='other'))
    assert done.status_code == 200, done.text
    result = done.json()['concentration_check']
    assert result['indomitable']['retained_roll'] == 2 and result['indomitable']['rolls'] == [20]
    assert done.json()['dice_roll']['count'] == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and ward.concentration == 'Bless'


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('root_kind,reenter', [('normal', False), ('normal', True), ('maneuver', False)])
async def test_concentration_returns_to_nested_movement_without_repeating_damage(client, db_session,
        maneuver_battle, combat_server_dice, kind, root_kind, reenter):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.combat_move_continuation_service import PENDING_MOVE
    session, combat, _, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, source, _, _, _ = await setup_chain(client, db_session, maneuver_battle,
        root_kind=root_kind, caster_kind=kind, missile=True, reenter=reenter)
    ward.known_spells = []
    await configure_ward(db_session, ward)
    state = deepcopy(combat.turn_states[source])
    state['ready_action'].update(spell_name='灼热射线', spell_level=2, slot_key='2nd', slots_remaining=1,
        concentration_spell_name='准备法术: 灼热射线')
    from services.combat_spell_reference_service import execution_identity_fields
    state['ready_action'].update(execution_identity_fields('灼热射线'))
    combat.turn_states = {**combat.turn_states, source: state}
    if kind == 'character':
        actor = await db_session.get(Character, source)
        actor.known_spells, actor.spell_slots, actor.concentration = ['Scorching Ray'], {'2nd': 1}, '准备法术: 灼热射线'
    else:
        enemies = deepcopy(session.game_state['enemies'])
        actor = next(e for e in enemies if e['id'] == source)
        actor.update(known_spells=['灼热射线'], spell_slots={'2nd': 1}, concentration='准备法术: 灼热射线')
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    first = save_choice(ward, combat, await save_prompt(client, url, headers, ward))
    combat_server_dice(d20=[20, 15, 1], damage=[3])
    pending = await client.post(url + '/reaction', headers=headers, json=first)
    assert pending.status_code == 200 and pending.json()['pending_movement'], pending.text
    second = save_choice(ward, combat, await save_prompt(client, url, headers, ward), 'decline')
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not root['pending_movement'] and not old['pending_movement'] and not old.get('pending_concentration')
    assert root['entity_positions'] == done.json()['entity_positions']
    assert all(private not in str(done.json()) for private in ('ray_sequence', 'outer_frames', 'pending_ready_spell_hit', PENDING_MOVE))
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 82 and ward.concentration is None
    assert ward.class_resources['indomitable_remaining'] == 2
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('mode', ['automatic', 'empty_resource', 'downed'])
async def test_noninteractive_concentration_never_leaves_a_pending_ray(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, mode):
    session, _, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle, automatic=mode == 'automatic')
    if mode == 'empty_resource':
        ward.class_resources = {'indomitable_remaining': 0}
    elif mode == 'downed':
        ward.hp_current = 10
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 20, 15, 20, 15, 20] if mode == 'automatic' else [15, 1, 15, 15], damage=[5])
    url, _, _, result, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind=kind, mode='concentration')
    assert not result.get('pending_concentration') and not result.get('pending_movement') and not result.get('pending_save')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert 'pending_indomitable' not in combat.turn_states.get(ward.id, {})
    assert ward.hp_current == (0 if mode == 'downed' else 70)
    assert ward.concentration == ('Bless' if mode == 'automatic' else None)
    assert ward.class_resources['indomitable_remaining'] == {'automatic': 2, 'empty_resource': 0, 'downed': 3}[mode]
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_damage' not in str(snapshot)


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('held_spell', [False, True])
async def test_failed_save_clears_linked_effects_or_held_spell_before_next_ray(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind, held_spell):
    from services.combat_concentration_effect_service import track_concentration_condition
    from services.combat_ready_action_service import build_ready_spell_payload
    session, caster, combat, headers, _, ward = shield_battle
    await configure(db_session, shield_battle)
    if held_spell:
        ward.concentration = '准备法术: 魔法飞弹'
        ready = build_ready_spell_payload(actor_id=ward.id, actor_name=ward.name,
            target_id=caster.id, target_name=caster.name, spell_name='魔法飞弹', spell_level=1,
            slot_already_consumed=True, slot_key='1st', slots_remaining=0,
            concentration_spell_name=ward.concentration)
        from services.combat_turn_state_service import DEFAULT_TURN_STATE
        combat.turn_states = {**combat.turn_states, ward.id: {**DEFAULT_TURN_STATE, 'ready_action': ready}}
    else:
        ward.concentration = 'Web'
        caster.conditions = ['restrained']
        caster.condition_durations = {'restrained': 10}
        track_concentration_condition(caster, 'restrained', caster_id=ward.id, spell_name='Web', condition_preexisting=False)
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 1] if kind in {'character', 'ready_character'} and not held_spell else [15, 1], damage=[5])
    if held_spell and kind.startswith('ready_'):
        from tests.integration.test_ready_scorching_ray import prepare
        from tests.ready_trigger_helpers import post_with_ready_release
        url, move, _ = await prepare(client, db_session, shield_battle, combat_turn_intent,
            kind='character' if kind == 'ready_character' else 'enemy')
        # A Ready left over from a previous turn expires at this turn's start.
        # Restore a held spell at the tested movement, after that lifecycle step.
        ward.concentration, ward.known_spells = '准备法术: 魔法飞弹', []
        combat.turn_states = {**combat.turn_states,
            ward.id: {**DEFAULT_TURN_STATE, **combat.turn_states.get(ward.id, {}), 'ready_action': ready}}
        await db_session.commit()
        waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
        assert waiting.status_code == 200, waiting.text
    else:
        url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
            monkeypatch, kind=kind, mode='concentration')
    p = await save_prompt(client, url, headers, ward)
    combat_server_dice(d20=[15], damage=[5])
    done = await client.post(url + '/reaction', headers=headers, json=save_choice(ward, combat, p, 'decline'))
    assert done.status_code == 200, done.text
    for obj in (ward, caster, combat):
        await db_session.refresh(obj)
    assert ward.concentration is None and ward.class_resources['indomitable_remaining'] == 3
    assert not combat.turn_states[ward.id].get('ready_action')
    if not held_spell:
        assert 'restrained' not in caster.conditions
        if kind in {'character', 'ready_character'}:
            rays = rays_from_result(kind, done.json())
            assert rays[0]['attack_roll']['disadvantage'] and not rays[1]['attack_roll']['disadvantage']


async def test_self_target_preserves_cast_and_indomitable_states(client, db_session,
        shield_battle, combat_server_dice):
    session, caster, combat, headers, body, _ = shield_battle
    await configure_ward(db_session, caster)
    caster.hp_current = 100
    caster.known_spells, caster.spell_slots = ['Scorching Ray'], {'2nd': 2}
    body.update(spell_name='灼热射线', spell_level=2, target_ids=[caster.id])
    await db_session.commit()
    combat_server_dice(d20=[15, 1], damage=[5])
    url = f'/game/combat/{session.id}'
    rolled = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert rolled.status_code == 200, rolled.text
    root = {'pending_spell_id': rolled.json()['pending_spell_id']}
    waiting = await client.post(url + '/spell-confirm', headers=headers, json=root)
    assert waiting.status_code == 200, waiting.text
    choice = save_choice(caster, combat, await save_prompt(client, url, headers, caster))
    combat_server_dice(d20=[20, 15, 20, 15, 20], damage=[5])
    done = await client.post(url + '/reaction', headers=headers, json=choice)
    assert done.status_code == 200 and not done.json().get('pending_concentration'), done.text
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.hp_current == 70 and caster.spell_slots['2nd'] == 1 and caster.concentration == 'Bless'
    assert caster.class_resources['indomitable_remaining'] == 2
    state = combat.turn_states[caster.id]
    assert state['action_used'] and not state['reaction_used']
    assert 'pending_indomitable' not in state and 'pending_spell' not in state
    replay = (await client.post(url + '/spell-confirm', headers=headers, json=root)).json()
    assert replay['target_results'] == done.json()['target_results']
