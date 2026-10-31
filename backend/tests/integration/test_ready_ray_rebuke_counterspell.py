"""Ready damage, its new Rebuke, and the original move share one resumption."""
import asyncio
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ray_rebuke_counterspell import begin
from tests.integration.test_ray_concentration import rays_from_result
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


async def begin_single(client, db, battle, dice, intent, *, kind='character', missile=True, cast_now=True):
    from tests.integration.test_ready_damage_aftermath import start
    from tests.integration.test_movement_defense_counterspell import arm_counters
    from tests.integration.test_spell_hit_shield import choice as damage_choice
    s, caster, combat, headers, _, ward = battle
    caster.hp_current = 100
    await db.commit()
    url, root, source, incoming = await start(client, db, battle, intent, dice, kind=kind, missile=missile)
    peer = await arm_counters(db, s, combat, ward)
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.derived = {**ward.derived, 'spell_save_dc': 17}
    await db.commit()
    cast = {**damage_choice(ward, combat, incoming, 'hellish_rebuke'), 'spell_slot_level': 4}
    if cast_now:
        waiting = await react(client, s, headers, cast)
        assert waiting['pending_counterspell'] and waiting['pending_movement']
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    return url, root, source, cast, peer


@pytest.mark.parametrize('kind', ['ready_character', 'ready_enemy'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_ready_ray_counter_returns_to_move_once(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, reply):
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    for obj in (s, caster, combat, ward): await db_session.refresh(obj)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['movement_owner_id'] == ward.id
    assert window.cast_state['ray_origin']['family'] == 'ready'
    assert caster.hp_current == 100 and ward.hp_current == 90
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    old = await client.post(url+'/move', headers=headers, json=root)
    assert old.status_code == 200 and old.json()['pending_movement'], old.text
    assert old.json()['reaction_prompt']['trigger'] == 'spell_cast'
    combat_server_dice(d20=[1 if reply == 'counterspell' else 20, 15, 15], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    results = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=counter) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    done = results[0].json()
    assert not done.get('pending_movement') and not done.get('pending_after_damage') and not done['pending_counterspell']
    assert [r['damage'] for r in rays_from_result(kind, done)] == [10, 8, 8]
    for obj in (s, caster, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 74 and ward.spell_slots == {'1st': 2, '4th': 0}
    assert (caster.hp_current if source == caster.id else s.game_state['enemies'][0]['hp_current']) == (80 if reply == 'counterspell' else 100)
    assert combat.turn_states[ward.id]['movement_used'] == 1
    assert combat.turn_states[source]['reaction_used'] and not combat.turn_states[source].get('pending_ready_spell_hit')
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert (await client.post(url+'/move', headers=headers, json=root)).json() == done['movement_result']
    for body in (cast, counter):
        saved = await react(client, s, headers, body)
        assert not saved.get('pending_after_damage') and not saved.get('pending_movement')


@pytest.mark.parametrize('never', [False, True])
@pytest.mark.parametrize('single', [False, True])
async def test_control_takeover_continues_paid_ready_move(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, single, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent)
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_enemy')
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1, 15, 15], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == (88 if single else 74) and peer.spell_slots['4th'] == int(never)
    assert (caster.hp_current if single else s.game_state['enemies'][0]['hp_current']) == (100 if never else 80)
    assert not (await client.post(url+'/move', headers=headers, json=root)).json()['pending_movement']
    assert not (await react(client, s, headers, cast))['pending_movement']


@pytest.mark.parametrize('single', [False, True])
async def test_guest_can_recover_prompt_and_move_but_old_owner_cannot(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, single):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent)
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_enemy')
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat, peer, ward): await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ready-counter-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    for actor in (peer, ward): set_character_control(s, actor, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    counter = choice(peer, combat, pending, 'counterspell', spell_slot_level=4)
    assert pending['pending_reaction_id'] not in (await client.get(url, headers=headers)).text
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    done = await react(client, s, guest_headers, counter)
    assert not done.get('pending_movement') and done['reaction_effect']['damage_dealt'] == 20
    for endpoint, body in [('/reaction', cast), ('/reaction', counter), ('/move', root)]:
        assert (await client.post(url+endpoint, headers=headers, json=body)).status_code == 403
        saved = await client.post(url+endpoint, headers=guest_headers, json=body)
        assert saved.status_code == 200 and not saved.json().get('pending_movement'), saved.text


@pytest.mark.parametrize('single', [False, True])
@pytest.mark.parametrize('save_kind', ['indomitable', 'decline'])
async def test_ready_rebuke_save_and_concentration_finish_outer_move(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, single, save_kind):
    from tests.integration.test_ray_concentration import configure_ward, save_choice
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent)
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_character')
    await db_session.refresh(caster)
    await configure_ward(db_session, caster)
    caster.subclass = 'Eldritch Knight'
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    pending = await react(client, s, headers, counter)
    assert pending['pending_movement'] and pending['pending_after_damage'] and not pending['pending_counterspell']
    state = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]
    dex = save_choice(caster, combat, state['pending_indomitable'], save_kind)
    combat_server_dice(d20=[20, 1] if save_kind == 'indomitable' else [1], damage=[4])
    pending = await react(client, s, headers, dex)
    assert pending['pending_movement'] and pending['pending_after_damage']
    state = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]
    con = save_choice(caster, combat, state['pending_indomitable'])
    combat_server_dice(d20=[20, 15, 15], damage=[4])
    done = await react(client, s, headers, con)
    assert not done['pending_movement'] and not done['pending_after_damage']
    for obj in (caster, ward): await db_session.refresh(obj)
    assert caster.hp_current == (90 if save_kind == 'indomitable' else 80)
    assert caster.concentration == 'Bless' and ward.hp_current == (88 if single else 74)
    for body in (cast, counter, dex, con):
        saved = await react(client, s, headers, body)
        assert not saved.get('pending_movement') and not saved.get('pending_after_damage')
    assert not (await client.post(url+'/move', headers=headers, json=root)).json()['pending_movement']


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_single_ready_damage_is_not_reapplied(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, kind, missile, reply):
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, kind=kind, missile=missile)
    await db_session.refresh(s)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['ray_origin']['family'] == 'ready_damage'
    assert window.cast_state['movement_owner_id'] == ward.id
    combat_server_dice(d20=[1 if reply == 'counterspell' else 20], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=counter) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    done = responses[0].json()
    assert not done.get('pending_movement') and not done.get('pending_after_damage')
    for obj in (s, caster, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 100 - (12 if missile else 6)
    assert (caster.hp_current if kind == 'character' else s.game_state['enemies'][0]['hp_current']) == (80 if reply == 'counterspell' else 100)
    assert ward.spell_slots == {'1st': 2, '4th': 0} and peer.spell_slots['4th'] == int(reply == 'decline')
    assert combat.turn_states[ward.id]['movement_used'] == 1
    assert not combat.turn_states[source].get('pending_ready_spell_hit')
    moved = (await client.post(url+'/move', headers=headers, json=root)).json()
    assert moved == done['movement_result'] and len(moved['ready_action_results']) == 1
    assert moved['ready_action_results'][0]['damage'] == 100 - ward.hp_current
    for body in (cast, counter):
        saved = await react(client, s, headers, body)
        assert not saved.get('pending_counterspell') and not saved.get('pending_movement')


@pytest.mark.parametrize('single', [False, True])
@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_ready_move_payment_and_damage_commit_together(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, single, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, cast_now=phase != 'cast')
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_enemy', cast_now=phase != 'cast')
    body = cast if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_cast'
    original, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError('Ready counter fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('Ready counter fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else original)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    with pytest.raises(RuntimeError, match='Ready counter fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, original)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    committed = fault == 'after_commit'
    assert ward.hp_current == (88 if single else 74 if committed and phase == 'counter' else 90)
    assert ward.spell_slots['4th'] == int(phase == 'cast' and not committed)
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == 20
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == (88 if single else 74)
    assert ward.spell_slots['4th'] == peer.spell_slots['4th'] == 0
    assert (caster.hp_current if single else s.game_state['enemies'][0]['hp_current']) == 80
    assert not (await client.post(url+'/move', headers=headers, json=root)).json()['pending_movement']


@pytest.mark.parametrize('single', [False, True])
@pytest.mark.parametrize('change', ['ready', 'move', 'position', 'absent_ready'])
async def test_replaced_ready_or_outer_move_is_not_resumed(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, single, change):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent)
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_enemy')
    p = await prompt(client, s, peer, headers)
    await db_session.refresh(combat)
    if change in {'ready', 'absent_ready'}:
        state = get_turn_state(combat, source)
        state['pending_ready_spell_hit']['pending_id'] = 'replacement'
        save_turn_state(combat, source, state)
    elif change == 'move':
        state = get_turn_state(combat, ward.id)
        state['pending_movement_continuation']['target_x'] = 19
        save_turn_state(combat, ward.id, state)
    else:
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 6}}
    await db_session.commit()
    if change == 'absent_ready':
        from tests.integration.test_banishment_defense_recovery import mark_absent
        from tests.integration.test_banishment_hit_protection_recovery import remove_position
        await mark_absent(db_session, s, combat, ward)
        await remove_position(db_session, combat, ward.id)
        await db_session.refresh(combat)
    replacement = deepcopy(combat.turn_states[source]['pending_ready_spell_hit'])
    move = deepcopy(combat.turn_states[ward.id]['pending_movement_continuation'])
    position = deepcopy(combat.entity_positions)
    rejected = await client.post(url+'/reaction', headers=headers,
        json=choice(peer, combat, p, 'counterspell', spell_slot_level=4))
    assert rejected.status_code == 409, rejected.text
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled'] and not done['pending_counterspell']
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == (88 if single else 90) and peer.spell_slots['4th'] == 1
    assert combat.turn_states[source]['pending_ready_spell_hit'] == replacement
    assert combat.turn_states[ward.id]['pending_movement_continuation'] == move
    assert combat.entity_positions == position
    assert not read_gameplay_state(s).adjudication.instant_counter_windows


@pytest.mark.parametrize('who', ['source', 'target'])
@pytest.mark.parametrize('single', [False, True])
async def test_absence_during_ready_counter_preserves_paid_damage(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, single, who):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
    s, caster, combat, headers, _, ward = shield_battle
    if single:
        url, root, source, cast, peer = await begin_single(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent)
    else:
        url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
            combat_server_dice, combat_turn_intent, monkeypatch, kind='ready_character')
    pending = await prompt(client, s, peer, headers)
    await mark_absent(db_session, s, combat, ward if who == 'target' else caster)
    await remove_position(db_session, combat, ward.id if who == 'target' else source)
    if who == 'target': monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    else: combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat, pending, 'decline'))
    assert not done.get('pending_counterspell') and not done.get('pending_movement'), done
    for obj in (s, caster, ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == (88 if single else 90) and caster.hp_current == 100
    assert ward.spell_slots['4th'] == 0
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not (await client.post(url+'/move', headers=headers, json=root)).json().get('pending_movement')
