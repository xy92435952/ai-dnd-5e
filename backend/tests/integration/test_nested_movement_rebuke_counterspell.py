"""Nested Ready, maneuvering and paid pushing preserve every parent of Rebuke."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_movement_frame_service import PENDING_MOVE, movement_frame, save_movement_frame
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_reaction_move_defenses import prepare, arm_passenger_ready_weapon, answer
from tests.integration.test_ready_move_defenses import setup_chain
from tests.integration.test_pushing_ready_defenses import prepare_hit, arm_ready, nested_setup
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.ready_trigger_helpers import post_with_ready_release

pytestmark = pytest.mark.integration


@pytest.fixture
def rebuke_battle(request):
    return request.getfixturevalue(request.param)


async def start(client, db, fixture, dice, monkeypatch, *, kind, reenter=False, cast_now=True):
    s, combat, hero, carrier, headers, _, _ = fixture
    if kind == 'pushing':
        root = await prepare_hit(client, fixture, dice)
        ward, source, endpoint = carrier, 'archer', '/damage-roll'
        url = f'/game/combat/{s.id}'
        if reenter:
            _, ward, _ = await nested_setup(db, fixture, monkeypatch, reenter=True)
        await arm_ready(db, fixture, target=ward)
        if reenter:
            s.game_state = {**s.game_state, 'enemies': list({e['id']: e for e in s.game_state['enemies']}.values())}
        damage = root
    elif kind == 'reaction':
        url, damage, root, ward, source = await prepare(client, db, fixture)
        endpoint = '/reaction'
        await arm_passenger_ready_weapon(db, fixture, ward, source)
    else:
        url, root, endpoint, ward, source, _, _, damage = await setup_chain(client, db, fixture,
            root_kind=kind, reenter=reenter)
        await arm_passenger_ready_weapon(db, fixture, ward, source)
        combat.entity_positions = {**combat.entity_positions, source:
            {'x': 8 if kind == 'maneuver' else 7 if reenter else 4, 'y': 3 if reenter else 8}}
    ward.known_spells, ward.prepared_spells = ['Hellish Rebuke'], []
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.equipment = {}
    await db.commit()
    dice(d20=[19], damage=[3])
    first = await post_with_ready_release(client, url, endpoint, headers=headers, json=root)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    peer = await arm_counters(db, s, combat, ward)
    incoming = combat.turn_states[ward.id]['pending_attack_reaction']
    assert incoming['resolution_stage'] == 'after_damage', incoming
    cast = {**answer(combat, ward, incoming, 'hellish_rebuke'), 'spell_slot_level': 4}
    before_hp = ward.hp_current
    if not cast_now:
        return dict(url=url, root=root, endpoint=endpoint, ward=ward, source=source, damage=damage,
            cast=cast, peer=peer, first=first.json(), before_hp=before_hp)
    started = await react(client, s, headers, cast)
    assert started['pending_counterspell'] and started['pending_movement'], started
    if started['reaction_prompt']['caster_id'] == ward.id:
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    await db.refresh(s)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    return dict(url=url, root=root, endpoint=endpoint, ward=ward, source=source, damage=damage,
        cast=cast, peer=peer, first=first.json(), before_hp=before_hp, window=window)


@pytest.mark.parametrize('rebuke_battle,kind,reenter', [
    ('maneuver_battle', 'reaction', False), ('maneuver_battle', 'normal', False),
    ('maneuver_battle', 'maneuver', False), ('maneuver_battle', 'normal', True),
    ('pushing_battle', 'pushing', False), ('pushing_battle', 'pushing', True)], indirect=['rebuke_battle'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_nested_rebuke_returns_to_original_root_once(client, db_session, rebuke_battle,
        combat_server_dice, monkeypatch, kind, reenter, reply):
    fixture = rebuke_battle
    s, combat, hero, carrier, headers, _, _ = fixture
    case = await start(client, db_session, fixture, combat_server_dice, monkeypatch, kind=kind, reenter=reenter)
    ward, peer = case['ward'], case['peer']
    frames = case['window'].cast_state['movement_chain']['frames']
    assert len(frames) == (3 if reenter else 2 if kind in {'normal', 'maneuver'} else 1)
    combat_server_dice(d20=[1] if reply == 'counterspell' else [20], damage=[4])
    body = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    responses = await asyncio.gather(*(client.post(case['url'] + '/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    done = responses[0].json()
    assert not done['pending_movement'] and not done['pending_counterspell'], done
    assert done['reaction_effect']['damage_dealt'] == (20 if reply == 'counterspell' else 0)
    for obj in (s, combat, hero, ward, peer, carrier): await db_session.refresh(obj)
    assert ward.hp_current == case['before_hp'] and ward.spell_slots == {'1st': 2, '4th': 0}
    assert peer.spell_slots['4th'] == int(reply == 'decline')
    enemy = next(e for e in s.game_state['enemies'] if e['id'] == case['source'])
    assert enemy['hp_current'] == (80 if reply == 'counterspell' else 100)
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    final = (await client.post(case['url'] + case['endpoint'], headers=headers, json=case['root'])).json()
    assert not final['pending_movement']
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    if kind == 'pushing':
        assert not final['pending_pushing']
        assert final['damage_roll'] == case['first']['damage_roll']
        assert final['total_damage'] == case['first']['total_damage']
        assert final['maneuver_effect']['distance_ft'] == (5 if reenter else 15)
        assert hero.class_resources['superiority_dice_remaining'] == 2
    else:
        assert combat.turn_states[carrier.id]['movement_used'] == 25
        if reenter:
            assert combat.entity_positions[hero.id] == {'x': 5, 'y': 2}
            assert final['movement']['movement_stop']['reason'] == 'displaced'
        if kind != 'normal':
            assert not (await client.post(case['url'] + '/damage-roll', headers=headers, json=case['damage'])).json()['pending_movement']
    for request in (case['cast'], body):
        saved = await react(client, s, headers, request)
        assert not saved['pending_movement'] and not saved['pending_counterspell']
        assert saved['reaction_effect']['damage_dealt'] == (20 if reply == 'counterspell' else 0)


@pytest.mark.parametrize('change', ['outer_route', 'inner_roll', 'inner_plan', 'outer_position', 'parent_depth'])
async def test_every_nested_identity_is_bound_before_resumption(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, change):
    s, combat, hero, carrier, headers, _, _ = maneuver_battle
    case = await start(client, db_session, maneuver_battle, combat_server_dice, monkeypatch, kind='normal')
    peer, ward = case['peer'], case['ward']
    answer_prompt = await prompt(client, s, peer, headers)
    await db_session.refresh(combat)
    owner = hero.id if change.startswith('outer') else carrier.id
    frame = movement_frame(combat, owner)
    if change == 'outer_route': frame['request']['to_y'] += 1
    if change == 'inner_roll': frame['ready_actions'][-1]['raw_damage'] += 1
    if change == 'inner_plan': frame['plan']['path'][-1]['x'] += 1
    if change == 'parent_depth': frame['source']['parent_depth'] = frame['depth']
    if change == 'outer_position':
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 0, 'y': 0}}
    save_movement_frame(combat, owner, frame)
    await db_session.commit()
    before = deepcopy(combat.entity_positions)
    done = await react(client, s, headers, choice(peer, combat, answer_prompt, 'decline'))
    assert done['reaction_effect']['cancelled']
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    assert combat.entity_positions == before
    assert ward.hp_current == case['before_hp'] and ward.spell_slots['4th'] == 0 and peer.spell_slots['4th'] == 1
    assert next(e for e in s.game_state['enemies'] if e['id'] == case['source'])['hp_current'] == 100
    assert movement_frame(combat, owner) == frame


async def test_changed_paid_pushing_attack_never_resumes_original_child(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch):
    from services.combat_active_aftermath_service import FRAME
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    s, combat, hero, _, headers, _, _ = pushing_battle
    case = await start(client, db_session, pushing_battle, combat_server_dice, monkeypatch, kind='pushing', reenter=True)
    peer = case['peer']
    p = await prompt(client, s, peer, headers)
    await db_session.refresh(combat)
    state = get_turn_state(combat, hero.id)
    state[FRAME]['pending']['pending_attack_id'] = 'replacement'
    save_turn_state(combat, hero.id, state)
    await db_session.commit()
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled']
    await db_session.refresh(combat)
    assert get_turn_state(combat, hero.id)[FRAME]['pending']['pending_attack_id'] == 'replacement'


@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_nested_pushing_faults_keep_paid_attack_and_single_rebuke(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, combat, hero, carrier, headers, _, _ = pushing_battle
    case = await start(client, db_session, pushing_battle, combat_server_dice, monkeypatch,
        kind='pushing', reenter=True, cast_now=phase != 'cast')
    peer, ward = case['peer'], case['ward']
    body = case['cast'] if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_paid_enemy_rebuke'
    real, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError('nested rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('nested rebuke fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else real)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='nested rebuke fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, real)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (s, combat, hero, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == case['before_hp']
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert ward.spell_slots['4th'] == int(phase == 'cast' and fault != 'after_commit')
    enemy = next(e for e in s.game_state['enemies'] if e['id'] == case['source'])
    assert enemy['hp_current'] == (80 if phase == 'counter' and fault == 'after_commit' else 100)
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == 20
    root = (await client.post(case['url'] + '/damage-roll', headers=headers, json=case['root'])).json()
    assert root['damage_roll'] == case['first']['damage_roll']
    assert not root['pending_pushing'] and root['maneuver_effect']['distance_ft'] == 5


async def test_ready_hit_pushes_then_second_ready_hit_rebuke_returns_to_move(client, db_session,
        incoming_battle, combat_server_dice):
    from tests.integration.test_ready_postroll_precision import postroll_sentry, prepare as prepare_ready, trigger
    from tests.integration.test_reaction_pushing import select
    from tests.integration.test_ready_trigger_choice import choice as ready_choice
    s, hero, combat, _, _ = incoming_battle
    actor, root, url, headers = await prepare_ready(client, db_session, incoming_battle)
    actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['pushing']}
    hero.class_resources = {'indomitable_remaining': 0}
    hero.known_spells, hero.prepared_spells, hero.spell_slots = [], [], {}
    sentry = await postroll_sentry(db_session, s, combat, hero, hero)
    sentry.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    sentry.class_resources = {'maneuvers_known': [], 'superiority_dice_remaining': 0, 'indomitable_remaining': 0}
    states = deepcopy(combat.turn_states)
    states[sentry.id]['ready_action'].update(is_ranged=False, trigger_match='enters_reach')
    combat.turn_states = states
    combat.entity_positions = {**combat.entity_positions, sentry.id: {'x': 8, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[17], damage=[3])
    first, release = await trigger(client, url, headers, actor, combat, root)
    push = select(actor, combat, first['reaction_prompt'])
    combat_server_dice(d20=[1], damage=[5])
    first = await react(client, s, headers, push)
    await db_session.refresh(hero)
    hero.known_spells = ['Hellish Rebuke']
    hero.spell_slots, hero.equipment = {'4th': 1}, {}
    await db_session.commit()
    ready = ready_choice(sentry, combat, first['reaction_prompt'])
    combat_server_dice(d20=[17], damage=[3])
    first = await react(client, s, headers, ready)
    peer = await arm_counters(db_session, s, combat, hero)
    await db_session.refresh(sentry)
    target_hp, own_hp = sentry.hp_current, hero.hp_current
    cast = {**answer(combat, hero, combat.turn_states[hero.id]['pending_attack_reaction'], 'hellish_rebuke'),
        'spell_slot_level': 4}
    first = await react(client, s, headers, cast)
    assert first['pending_counterspell'] and first['pending_movement']
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    done = await react(client, s, headers, counter)
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == 20
    for obj in (hero, sentry, combat): await db_session.refresh(obj)
    assert hero.hp_current == own_hp == 33 and sentry.hp_current == target_hp - 20
    assert combat.entity_positions[hero.id] == {'x': 9, 'y': 8}
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    for path, body in [('/move', root), *[('/reaction', c) for c in (release, push, ready, cast, counter)]]:
        replay = await client.post(url + path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text


@pytest.mark.parametrize('never', [False, True])
async def test_ai_takes_over_nested_pushing_counter(client, db_session, pushing_battle,
        combat_server_dice, monkeypatch, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, combat, _, _, headers, _, _ = pushing_battle
    case = await start(client, db_session, pushing_battle, combat_server_dice, monkeypatch, kind='pushing', reenter=True)
    peer = case['peer']
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    done = await react(client, s, headers, case['cast'])
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == (0 if never else 20)
    await db_session.refresh(peer)
    assert peer.spell_slots['4th'] == int(never)


async def test_old_ordinary_window_without_chain_keeps_compatibility(client, db_session,
        incoming_battle, combat_server_dice):
    from tests.integration.test_movement_rebuke_counterspell import begin
    from services.instant_counterspell_service import windows, save
    s, hero, combat, headers, _ = incoming_battle
    _, _, cast, peer, _, hp = await begin(client, db_session, incoming_battle, combat_server_dice)
    await db_session.refresh(s)
    window = next(iter(windows(s).values()))
    window.cast_state.pop('movement_chain')
    save(s, window)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == 20
    await db_session.refresh(hero)
    assert hero.hp_current == hp


async def test_current_guest_owns_nested_counter_and_receipts(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, combat, hero, _, headers, _, _ = maneuver_battle
    case = await start(client, db_session, maneuver_battle, combat_server_dice, monkeypatch, kind='normal')
    peer, ward = case['peer'], case['ward']
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat, peer, ward): await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='nested-rebuke-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    for actor in (peer, ward): set_character_control(s, actor, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    counter = choice(peer, combat, p, 'counterspell', spell_slot_level=4)
    assert p['pending_reaction_id'] not in str((await client.get(case['url'], headers=headers)).json())
    for body in (case['cast'], counter):
        assert (await client.post(case['url'] + '/reaction', headers=headers, json=body)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, guest_headers, counter)
    assert not done['pending_movement'] and done['reaction_effect']['damage_dealt'] == 20
    for body in (case['cast'], counter):
        assert not (await react(client, s, guest_headers, body))['pending_movement']
        assert (await client.post(case['url'] + '/reaction', headers=headers, json=body)).status_code == 403
    root = (await client.post(case['url'] + case['endpoint'], headers=headers, json=case['root'])).json()
    assert not root['pending_movement']
