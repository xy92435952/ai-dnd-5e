"""A ray's paid damage and remaining rays survive a nested Rebuke counter."""
import asyncio
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice as hit_choice  # noqa: F401
from tests.integration.test_ray_damage_reactions import start
from tests.integration.test_ray_aftermath import after_prompt
from tests.integration.test_ray_concentration import rays_from_result
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration
KINDS = ['character', 'ai']


async def begin(client, db, battle, dice, turn_intent, monkeypatch, *, kind, cast_now=True):
    s, caster, combat, headers, _, ward = battle
    caster.hp_current = 100
    caster.class_resources = {**caster.class_resources, 'indomitable_remaining': 0}
    await db.commit()
    dice(d20=[15], damage=[5])
    url, root, source, first, decision = await start(client, db, battle, turn_intent,
        monkeypatch, kind=kind, mode='after_damage')
    peer = await arm_counters(db, s, combat, ward)
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.derived = {**ward.derived, 'spell_save_dc': 17}
    await db.commit()
    cast = {**hit_choice(ward, combat, await after_prompt(client, url, headers, ward), 'hellish_rebuke'),
        'spell_slot_level': 4}
    if cast_now:
        waiting = await react(client, s, headers, cast)
        assert waiting['pending_counterspell'] and waiting['pending_after_damage'], waiting
        assert waiting['dice_roll'] is None
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    return url, root, source, cast, peer, decision


async def replay_root(client, url, headers, kind, root):
    r = await client.post(url + ('/ai-turn' if kind == 'ai' else '/spell-confirm'), headers=headers, json=root)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_wait_then_resume_original_three_rays_once(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, reply):
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, decision = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    for obj in (s, caster, combat, ward): await db_session.refresh(obj)
    assert ward.hp_current == 90 and ward.spell_slots == {'1st': 2, '4th': 0}
    assert caster.hp_current == 100
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['parent_kind'] == 'ray_rebuke'
    assert window.cast_state['ray_parent']['pending']['ray_sequence']['index'] == 0
    waiting = await replay_root(client, url, headers, kind, root)
    assert waiting['pending_counterspell'] and waiting['pending_after_damage']
    assert waiting['reaction_prompt']['trigger'] == 'spell_cast'
    combat_server_dice(d20=[1 if reply == 'counterspell' else 20, 15, 15], damage=[4])
    answer = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    done = responses[0].json()
    assert not done.get('pending_counterspell') and not done.get('pending_after_damage')
    assert [r['damage'] for r in rays_from_result(kind, done)] == [10, 8, 8]
    damage = 20 if reply == 'counterspell' else 0
    assert done['reaction_effect']['damage_dealt'] == damage
    for obj in (s, caster, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 74 and ward.spell_slots == {'1st': 2, '4th': 0}
    target = caster if kind == 'character' else s.game_state['enemies'][0]
    assert (target.hp_current if kind == 'character' else target['hp_current']) == 100 - damage
    assert (target.spell_slots if kind == 'character' else target['spell_slots'])['2nd'] == 1
    assert peer.spell_slots['4th'] == int(reply == 'decline')
    assert s.game_state['enemies'][-1]['spell_slots']['3rd'] == 1
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not (await react(client, s, headers, cast)).get('pending_after_damage')
    saved = await replay_root(client, url, headers, kind, root)
    assert not saved.get('pending_counterspell') and not saved.get('pending_after_damage')
    assert len(rays_from_result(kind, saved)) == 3
    if decision: assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_payment_damage_and_rays_are_atomic(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, decision = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind, cast_now=phase != 'cast')
    body = cast if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_cast'
    original, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await original(*args, **kwargs)
        raise RuntimeError('ray rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('ray rebuke fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else original)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    with pytest.raises(RuntimeError, match='ray rebuke fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, original)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    committed = fault == 'after_commit'
    assert ward.hp_current == (74 if committed and phase == 'counter' else 90)
    assert ward.spell_slots['4th'] == int(phase == 'cast' and not committed)
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert done['reaction_effect']['damage_dealt'] == 20 and not done['pending_after_damage']
    assert [r['damage'] for r in rays_from_result(kind, done)] == [10, 8, 8]
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 74 and ward.spell_slots['4th'] == peer.spell_slots['4th'] == 0
    assert (caster.hp_current if kind == 'character' else s.game_state['enemies'][0]['hp_current']) == 80
    assert not (await replay_root(client, url, headers, kind, root)).get('pending_counterspell')
    if decision: assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('change', ['index', 'damage', 'frame', 'marker'])
async def test_changed_parent_is_rejected_without_overwrite(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, change):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat): await db_session.refresh(obj)
    state = get_turn_state(combat, source)
    frame = state['pending_spell_hit' if kind == 'character' else 'ai_spell_continuation']
    pending = state['pending_spell'] if kind == 'character' else frame['hit_resolution']
    if change == 'index': pending['ray_sequence']['index'] += 1
    if change == 'damage': pending['ray_damage']['application']['target_state']['damage'] += 1
    if change == 'frame': frame['turn_token'] = 'replacement'
    save_turn_state(combat, source, state)
    if change == 'marker':
        state = get_turn_state(combat, ward.id)
        state['pending_defense_cast'] = {'counterspell_id': 'replacement'}
        save_turn_state(combat, ward.id, state)
    await db_session.commit()
    replacement = deepcopy(combat.turn_states[source])
    result = await client.post(url+'/reaction', headers=headers,
        json=choice(peer, combat, p, 'counterspell', spell_slot_level=4))
    assert result.status_code == 409, result.text
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled'] and not done['pending_counterspell']
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 90 and ward.spell_slots['4th'] == 0 and peer.spell_slots['4th'] == 1
    assert caster.hp_current == 100 and s.game_state['enemies'][0]['hp_current'] == 100
    assert combat.turn_states[source] == replacement
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert (await react(client, s, headers, cast))['reaction_effect']['cancelled']


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('never', [False, True])
async def test_ai_takeover_finishes_same_paid_ray(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, decision = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1, 15, 15], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 74 and peer.spell_slots['4th'] == int(never)
    assert (caster.hp_current if kind == 'character' else s.game_state['enemies'][0]['hp_current']) == (100 if never else 80)
    assert not (await react(client, s, headers, cast))['pending_after_damage']
    assert len(rays_from_result(kind, await replay_root(client, url, headers, kind, root))) == 3
    if decision: assert decision.await_count == 1


@pytest.mark.parametrize('kind', KINDS)
async def test_rebuke_downs_caster_and_cancels_remaining_rays(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind):
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, decision = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    for obj in (s, caster): await db_session.refresh(obj)
    if kind == 'character': caster.hp_current = 1
    else:
        enemies = deepcopy(s.game_state['enemies'])
        enemies[0]['hp_current'] = 1
        s.game_state = {**s.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    done = await react(client, s, headers, choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['pending_after_damage'] and len(rays_from_result(kind, done)) == 1
    await db_session.refresh(ward)
    assert ward.hp_current == 90
    assert len(rays_from_result(kind, await replay_root(client, url, headers, kind, root))) == 1


@pytest.mark.parametrize('save_kind', ['indomitable', 'decline'])
async def test_rebuke_dexterity_then_concentration_retains_all_receipts(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, save_kind):
    from tests.integration.test_ray_concentration import configure_ward, save_choice
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind='character')
    await db_session.refresh(caster)
    await configure_ward(db_session, caster)
    caster.subclass = 'Eldritch Knight'
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    pending = await react(client, s, headers, counter)
    assert pending['pending_after_damage'] and not pending['pending_counterspell']
    state = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]
    dex = save_choice(caster, combat, state['pending_indomitable'], save_kind)
    combat_server_dice(d20=[20, 1] if save_kind == 'indomitable' else [1], damage=[4])
    waiting = await react(client, s, headers, dex)
    assert waiting['pending_after_damage']
    state = (await client.get(url, headers=headers)).json()['turn_states'][caster.id]
    con = save_choice(caster, combat, state['pending_indomitable'])
    combat_server_dice(d20=[20, 15, 15], damage=[4])
    done = await react(client, s, headers, con)
    assert not done['pending_after_damage']
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == (90 if save_kind == 'indomitable' else 80)
    assert caster.concentration == 'Bless' and ward.hp_current == 74
    for body in (cast, counter, dex, con):
        saved = await react(client, s, headers, body)
        assert not saved.get('pending_counterspell') and not saved.get('pending_after_damage'), saved
    assert not (await replay_root(client, url, headers, 'character', root))['pending_after_damage']


@pytest.mark.parametrize('kind', KINDS)
async def test_new_guest_controller_owns_prompt_and_original_receipts(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, sample_user, kind):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat, peer, ward): await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ray-counter-guest', password_hash='unused')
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
    for body in (cast, counter):
        assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    combat_server_dice(d20=[1, 15, 15], damage=[4])
    done = await react(client, s, guest_headers, counter)
    assert not done['pending_after_damage'] and done['reaction_effect']['damage_dealt'] == 20
    for body in (cast, counter):
        assert not (await react(client, s, guest_headers, body))['pending_after_damage']
        assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    saved = await replay_root(client, url, headers, kind, root)
    assert not saved.get('pending_after_damage') and len(rays_from_result(kind, saved)) == 3, saved


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('who', ['caster', 'defender'])
async def test_banished_participant_during_counter_retains_paid_first_ray(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind, who):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
    s, caster, combat, headers, _, ward = shield_battle
    url, root, source, cast, peer, _ = await begin(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, kind=kind)
    p = await prompt(client, s, peer, headers)
    await mark_absent(db_session, s, combat, ward if who == 'defender' else caster if kind == 'character' else 'enemy')
    await remove_position(db_session, combat, ward.id if who == 'defender' else source)
    if who == 'defender':
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    else:
        # The already-cast enemy Counterspell still resolves against the
        # present Rebuke caster. Only its now-absent damage target is cancelled.
        combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert not done.get('pending_counterspell') and not done.get('pending_after_damage'), done
    assert sum(r['damage'] for r in rays_from_result(kind, done)) == 10
    for obj in (s, combat, caster, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 90 and ward.spell_slots['4th'] == 0 and peer.spell_slots['4th'] == 1
    assert caster.hp_current == 100 and s.game_state['enemies'][0]['hp_current'] == 100
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    saved = await replay_root(client, url, headers, kind, root)
    assert not saved.get('pending_counterspell') and not saved.get('pending_after_damage')

