"""After-damage reactions finish before the next paid ray and survive retries."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start, KINDS
from tests.integration.test_ray_concentration import rays_from_result
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def after_prompt(client, url, headers, ward):
    state = (await client.get(url, headers=headers)).json()
    assert 'ray_after_origin' not in str(state) and 'ray_rebuke_event' not in str(state)
    return state['turn_states'][ward.id]['pending_attack_reaction']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('decline_first', [False, True])
async def test_rebuke_finishes_then_remaining_rays_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind, decline_first):
    session, caster, combat, headers, _, ward = shield_battle
    caster_hp = caster.hp_current
    combat_server_dice(d20=[15], damage=[5])
    url, root, source, _, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    p = await after_prompt(client, url, headers, ward)
    assert p['resolution_stage'] == 'after_damage' and p['ray_progress'] == {'current': 1, 'total': 3}
    await db_session.refresh(ward)
    assert ward.hp_current == 90
    old = None
    if decline_first:
        old = choice(ward, combat, p, 'decline')
        wait = await client.post(url + '/reaction', headers=headers, json=old)
        assert wait.status_code == 200, wait.text
        p = await after_prompt(client, url, headers, ward)
        assert p['ray_progress']['current'] == 2
    answer = choice(ward, combat, p, 'hellish_rebuke')
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    done = a.json()
    assert done['actor_id'] == ward.id and done['target_id'] == source
    assert not done.get('pending_after_damage') and not done.get('pending_defense') and not done.get('pending_movement')
    assert len(rays_from_result(kind, done)) == 3
    for obj in (ward, caster, session, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 70 and ward.spell_slots['1st'] == 2
    assert combat.turn_states[ward.id]['reaction_used']
    if source == caster.id:
        assert caster.hp_current == caster_hp - 5 and caster.spell_slots['2nd'] == 1
    else:
        enemy = session.game_state['enemies'][0]
        assert enemy['hp_current'] == 95 and enemy['spell_slots']['2nd'] == 1
    if old:
        replay = (await client.post(url + '/reaction', headers=headers, json=old)).json()
        assert not replay.get('pending_after_damage') and not replay.get('pending_movement')
    if kind == 'character':
        replay = (await client.post(url + '/spell-confirm', headers=headers, json=root)).json()
        assert replay['target_results'] == done['target_results']
    elif kind.startswith('ready_'):
        replay = (await client.post(url + '/move', headers=headers, json=root)).json()
        assert not replay['pending_movement'] and replay == done['movement_result']
    if decision:
        assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_rebuke_downs_source_and_stops_unreleased_rays(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, source, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    await db_session.refresh(caster)
    await db_session.refresh(session)
    if source == caster.id:
        caster.hp_current = 1
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['hp_current'] = 1
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    answer = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200, done.text
    assert not done.json().get('pending_after_damage') and not done.json().get('pending_movement')
    assert len(rays_from_result(kind, done.json())) == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 90
    if source == caster.id:
        await db_session.refresh(caster)
        assert caster.hp_current == 0 and caster.spell_slots['2nd'] == 1
    else:
        assert done.json()['combat_over'] and done.json()['outcome'] == 'victory'
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'ready_character'])
async def test_rebuke_save_and_concentration_choices_belong_to_source(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    from tests.integration.test_ray_concentration import configure_ward, save_choice
    session, caster, combat, headers, _, ward = shield_battle
    await configure_ward(db_session, caster)
    caster.subclass = 'Eldritch Knight'
    caster.hp_current = 100
    caster.concentration = None
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, root, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    await db_session.refresh(caster)
    if kind == 'character':
        caster.concentration = 'Bless'
        await db_session.commit()
    combat_server_dice(d20=[1], damage=[5])
    rebuke = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    pending = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert pending.status_code == 200 and pending.json()['pending_after_damage'], pending.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_after_origin' not in str(snapshot)
    save = snapshot['turn_states'][caster.id]['pending_indomitable']
    assert '地狱斥责敏捷' in save['context'] and 'continuation' not in save
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == 100 and ward.hp_current == 90
    dex_choice = save_choice(caster, combat, save)
    combat_server_dice(d20=[20, 1] if kind == 'character' else [20, 15], damage=[5])
    answered = await client.post(url + '/reaction', headers=headers, json=dex_choice)
    assert answered.status_code == 200, answered.text
    if kind == 'character':
        assert answered.json()['pending_after_damage']
        snapshot = (await client.get(url, headers=headers)).json()
        con = snapshot['turn_states'][caster.id]['pending_indomitable']
        assert 'continuation' not in con
        await db_session.refresh(caster)
        await db_session.refresh(ward)
        assert caster.hp_current == 95 and caster.concentration == 'Bless' and ward.hp_current == 90
        combat_server_dice(d20=[20, 15, 15], damage=[5])
        answered = await client.post(url + '/reaction', headers=headers, json=save_choice(caster, combat, con))
        assert answered.status_code == 200, answered.text
    assert not answered.json().get('pending_after_damage') and not answered.json().get('pending_movement')
    assert answered.json()['actor_id'] == caster.id
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == 95 and ward.hp_current == 70
    assert caster.class_resources['indomitable_remaining'] == (1 if kind == 'character' else 2)
    for request in (rebuke, dex_choice):
        old = (await client.post(url + '/reaction', headers=headers, json=request)).json()
        assert not old.get('pending_after_damage') and not old.get('pending_defense') and not old.get('pending_movement')


@pytest.mark.parametrize('defense', ['absorb_elements', 'cutting_words_damage', 'decline'])
async def test_ray_source_can_defend_against_rebuke_without_repeating_either_spell(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, defense):
    session, caster, combat, headers, _, ward = shield_battle
    caster_hp = caster.hp_current
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, kind='character', mode='after_damage')
    await db_session.refresh(caster)
    caster.known_spells = ['Scorching Ray', 'Absorb Elements']
    caster.spell_slots = {**caster.spell_slots, '1st': 1}
    if defense == 'cutting_words_damage':
        caster.char_class, caster.subclass, caster.level = 'Bard', 'Lore', 10
        caster.class_resources = {'bardic_inspiration_remaining': 1}
    await db_session.commit()
    rebuke = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    wait = await client.post(url + '/reaction', headers=headers, json=rebuke)
    assert wait.status_code == 200 and wait.json()['pending_after_damage'], wait.text
    p = await after_prompt(client, url, headers, caster)
    assert p['resolution_stage'] == 'before_damage' and p['incoming_damage'] == 5
    await db_session.refresh(caster)
    assert caster.hp_current == caster_hp
    done = await client.post(url + '/reaction', headers=headers, json=choice(caster, combat, p, defense))
    assert done.status_code == 200 and not done.json().get('pending_after_damage'), done.text
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == caster_hp - (5 if defense == 'decline' else 2)
    assert caster.spell_slots == {'2nd': 1, '1st': 0 if defense == 'absorb_elements' else 1}
    assert ward.hp_current == 70 and ward.spell_slots['1st'] == 2
    old = (await client.post(url + '/reaction', headers=headers, json=rebuke)).json()
    assert not old.get('pending_after_damage') and old['target_state']['hp_current'] == caster.hp_current


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('after_commit', [False, True])
async def test_rebuke_commit_fault_retries_only_uncommitted_work(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, after_commit):
    session, caster, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, source, _, decision = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    answer = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    if kind.startswith('ready_'):
        import services.state_revision_service as revisions
    else:
        import services.combat_ray_aftermath_service as revisions
    commit = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('ray aftermath commit failed')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='ray aftermath commit failed'):
        await client.post(url + '/reaction', headers=headers, json=answer)
    monkeypatch.setattr(revisions, 'commit_revisioned', commit)
    await db_session.refresh(ward)
    assert ward.hp_current == (70 if after_commit else 90)
    assert ward.spell_slots['1st'] == (2 if after_commit else 3)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert a.status_code == b.status_code == 200 and a.json() == b.json(), (a.text, b.text)
    for obj in (ward, caster, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 70 and ward.spell_slots['1st'] == 2
    assert (caster.spell_slots if source == caster.id else session.game_state['enemies'][0]['spell_slots'])['2nd'] == 1
    if decision:
        assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_unavailable_rebuke_can_decline_without_reapplying_ray(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind):
    _, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    p = await after_prompt(client, url, headers, ward)
    await db_session.refresh(ward)
    ward.spell_slots = {'1st': 0}
    await db_session.commit()
    denied = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, p, 'hellish_rebuke'))
    assert denied.status_code == 409, denied.text
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, p, 'decline'))
    assert done.status_code == 200 and not done.json().get('pending_after_damage'), done.text
    await db_session.refresh(ward)
    assert ward.hp_current == 70 and ward.spell_slots['1st'] == 0


async def test_child_save_follows_new_operator_and_ws_hides_parent(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    from tests.integration.test_ray_concentration import configure_ward, save_choice
    session, caster, combat, host, _, ward = shield_battle
    await configure_ward(db_session, caster)
    caster.hp_current, caster.concentration, caster.subclass = 100, None, 'Eldritch Knight'
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind='character', mode='after_damage')
    for obj in (session, caster, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-rebuke-guest', password_hash='not-a-login')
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
    combat_server_dice(d20=[1], damage=[5])
    rebuke = choice(ward, combat, await after_prompt(client, url, guest_headers, ward), 'hellish_rebuke')
    wait = await client.post(url + '/reaction', headers=guest_headers, json=rebuke)
    assert wait.status_code == 200 and wait.json()['pending_after_damage'], wait.text
    own = (await client.get(url, headers=host)).json()['turn_states'][caster.id]['pending_indomitable']
    answer = save_choice(caster, combat, own)
    assert 'pending_indomitable' not in str((await client.get(url, headers=guest_headers)).json())
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, caster, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    combat_server_dice(d20=[20, 15], damage=[5])
    done = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_after_damage'), done.text
    assert sent.await_count > 0
    for call in sent.await_args_list:
        assert all(private not in str(call.args[2]) for private in ('ray_after_origin', 'ray_rebuke_event', 'ray_damage'))
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == 95 and ward.hp_current == 70


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('root_kind,reenter', [('normal', False), ('normal', True), ('maneuver', False)])
async def test_rebuke_resumes_nested_ready_movement(client, db_session, maneuver_battle,
        combat_server_dice, kind, root_kind, reenter):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.combat_move_continuation_service import PENDING_MOVE
    session, combat, _, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, source, _, _, _ = await setup_chain(client, db_session, maneuver_battle,
        root_kind=root_kind, caster_kind=kind, missile=True, reenter=reenter)
    ward.known_spells, ward.spell_slots = ['Hellish Rebuke'], {'1st': 1}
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
    combat_server_dice(d20=[15], damage=[3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    first = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    done = await client.post(url + '/reaction', headers=headers, json=first)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not root['pending_movement'] and not old['pending_movement'] and not old.get('pending_after_damage')
    assert root['entity_positions'] == done.json()['entity_positions']
    assert all(private not in str(done.json()) for private in ('ray_after_origin', 'ray_sequence', 'outer_frames', PENDING_MOVE))
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 82 and ward.spell_slots['1st'] == 0
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())


@pytest.mark.parametrize('kind', ['ai', 'ready_enemy'])
async def test_rebuke_enemy_uses_resistance_temporary_hp_and_concentration(client, db_session,
        shield_battle, combat_server_dice, combat_turn_intent, monkeypatch, kind):
    session, _, combat, headers, _, ward = shield_battle
    combat_server_dice(d20=[15], damage=[5])
    url, _, source, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    actor = next(e for e in enemies if e['id'] == source)
    if kind == 'ready_enemy':
        assert actor.get('concentration') is None
    actor.update(concentration='Web', class_resources={'temporary_hp': 1}, resistances=['fire'])
    actor['derived'] = {**actor['derived'], 'saving_throws': {'dex': 0, 'con': 0}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 15], damage=[5])
    answer = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    done = await client.post(url + '/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json().get('pending_after_damage'), done.text
    await db_session.refresh(session)
    await db_session.refresh(ward)
    actor = next(e for e in session.game_state['enemies'] if e['id'] == source)
    assert actor['hp_current'] == 99 and actor['class_resources'].get('temporary_hp', 0) == 0
    assert actor['concentration'] is None and ward.hp_current == 70


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('mode', ['immune', 'downed'])
async def test_invalid_damage_trigger_never_stalls_remaining_rays(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, mode):
    _, _, combat, _, _, ward = shield_battle
    if mode == 'immune':
        ward.derived = {**ward.derived, 'immunities': ['fire']}
    else:
        ward.hp_current = 10
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    _, _, _, done, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind=kind, mode='after_damage')
    assert not done.get('pending_after_damage') and not done.get('pending_movement')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == (100 if mode == 'immune' else 0) and ward.spell_slots['1st'] == 3
    assert not combat.turn_states.get(ward.id, {}).get('pending_attack_reaction')


async def test_rebuke_can_provoke_source_rebuke_before_ray_resumes(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch):
    _, caster, combat, headers, _, ward = shield_battle
    caster.hp_current = 100
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[5])
    url, _, _, _, _ = await start(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, kind='character', mode='after_damage')
    await db_session.refresh(caster)
    caster.known_spells = ['Scorching Ray', 'Hellish Rebuke']
    caster.spell_slots = {**caster.spell_slots, '1st': 1}
    await db_session.commit()
    first = choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke')
    wait = await client.post(url + '/reaction', headers=headers, json=first)
    assert wait.status_code == 200 and wait.json()['pending_after_damage'], wait.text
    p = await after_prompt(client, url, headers, caster)
    assert p['resolution_stage'] == 'after_damage' and p['damage_source'] == 'hellish_rebuke'
    second = choice(caster, combat, p, 'hellish_rebuke')
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json().get('pending_after_damage'), done.text
    for obj in (ward, caster):
        await db_session.refresh(obj)
    assert caster.hp_current == 95 and caster.spell_slots == {'1st': 0, '2nd': 1}
    assert ward.hp_current == 65 and ward.spell_slots['1st'] == 2
    old = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not old['pending_after_damage'] and old['target_state']['hp_current'] == 95
    assert (await client.post(url + '/reaction', headers=headers, json=second)).json() == done.json()
