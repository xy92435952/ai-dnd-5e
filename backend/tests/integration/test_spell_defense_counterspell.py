"""A paid player spell pauses for a paid defense and nested Counterspell."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, start, choice as defense_choice  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


@pytest.fixture
async def spell_defense_battle(db_session, shield_battle):
    s, caster, combat, headers, body, ward = shield_battle
    body.update(spell_name='火焰射线', spell_level=0)
    ward.known_spells = ward.prepared_spells = ['Shield', 'Absorb Elements']
    set_character_control(s, ward, user_id=caster.user_id)
    peer = Character(id=str(uuid4()), session_id=s.id, user_id=caster.user_id, is_player=False,
        name='Counter ally', race='Human', char_class='Wizard', level=7, hp_current=100,
        ability_scores=deepcopy(caster.ability_scores), derived={'hp_max': 100, 'ac': 15, 'speed': 30},
        known_spells=[], prepared_spells=[], spell_slots={'3rd': 1, '4th': 1},
        class_resources={}, conditions=[], condition_durations={}, equipment={})
    db_session.add(peer)
    s.game_state = {**s.game_state, 'companion_ids': [ward.id, peer.id]}
    set_character_control(s, peer, user_id=caster.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': peer.id, 'name': peer.name}]
    combat.entity_positions = {**combat.entity_positions, peer.id: {'x': 7, 'y': 6}}
    await db_session.commit()
    return (*shield_battle, peer)


async def begin(client, db, battle, *, kind='shield', spell='bolt'):
    s, caster, combat, headers, body, ward, peer = battle
    if spell in {'rays', 'rays_fixed'}:
        caster.known_spells = ['Scorching Ray']
        caster.spell_slots = {'2nd': 2}
        body.update(spell_name='灼热射线', spell_level=2, ray_targeting='sequential' if spell == 'rays' else 'planned')
    elif spell == 'missile':
        caster.known_spells = ['Magic Missile']
        body.update(spell_name='魔法飞弹', spell_level=1)
    if kind == 'absorb_elements':
        ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    await db.commit()
    url, root, _ = await start(client, battle[:6])
    p = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    for obj in (s, caster, combat, ward, peer): await db.refresh(obj)
    # Counter candidates enter after the original attack spell has already paid.
    # This isolates the nested defensive cast from the root spell's own window.
    peer.known_spells = peer.prepared_spells = ['Counterspell']
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0].update(known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, char_class='Wizard', level=7, equipment={}, class_resources={})
    s.game_state = {**s.game_state, 'enemies': enemies}
    await db.commit()
    request = defense_choice(ward, combat, p, kind)
    waiting = await react(client, s, headers, request)
    return url, root, request, waiting


@pytest.mark.parametrize('kind,spell', [('shield', 'bolt'), ('shield', 'missile'), ('absorb_elements', 'rays_fixed')])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_nested_defense_cost_damage_and_replay(client, db_session, spell_defense_battle,
        combat_server_dice, kind, spell, reply):
    s, caster, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    url, root, defense, waiting = await begin(client, db_session, spell_defense_battle, kind=kind, spell=spell)
    assert waiting['pending_counterspell'] and waiting['pending_save']
    for obj in (s, caster, combat, ward): await db_session.refresh(obj)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    attack = deepcopy(window.cast_state['parent_pending'].get('attack_roll'))
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2
    assert 'shield_spell' not in ward.conditions and 'absorb_elements' not in ward.class_resources
    assert get_turn_state(combat, ward.id)['reaction_used']
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 0
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'parent_pending' not in str(snapshot) and 'pending_defense_cast' not in str(snapshot)
    assert (await client.post(url + '/spell-confirm', headers=headers, json=root)).json()['pending_counterspell']
    replay = await react(client, s, headers, defense)
    assert replay['pending_counterspell'] and not replay['reaction_resolved']
    request = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    done = a.json()
    raw = 12 if spell == 'missile' else 18 if spell == 'rays_fixed' else 6
    expected = raw if reply == 'decline' else 0 if kind == 'shield' else raw // 2
    reported = raw if spell == 'rays_fixed' else expected  # Ray aggregate retains raw rolls; target results hold mitigation.
    assert done['damage'] == reported and not done.get('pending_save')
    assert done['reaction_effect']['counterspelled'] == (reply == 'decline')
    for obj in (s, caster, combat, ward, peer): await db_session.refresh(obj)
    assert ward.hp_current == 100 - expected and ward.spell_slots['1st'] == 2
    assert caster.spell_slots == ({'2nd': 1} if spell == 'rays_fixed' else {'1st': 2 if spell == 'missile' else 3})
    assert peer.spell_slots == {'3rd': 1, '4th': int(reply != 'counterspell')}
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert not get_turn_state(combat, caster.id).get('pending_spell')
    if attack and spell != 'rays_fixed':
        assert done['dice_result']['attack']['d20'] == attack['d20']
    for request in (defense, request):
        replay = await react(client, s, headers, request)
        assert replay['damage'] == reported and not replay.get('pending_save')
        assert replay['reaction_effect']['counterspelled'] == (reply == 'decline')


@pytest.mark.parametrize('kind', ['shield', 'absorb_elements'])
async def test_counter_receipts_follow_next_ray_and_stop(client, db_session, spell_defense_battle,
        combat_server_dice, kind):
    s, caster, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[5])
    url, root, defense, _ = await begin(client, db_session, spell_defense_battle, kind=kind, spell='rays')
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    done = await react(client, s, headers, counter)
    assert done['pending_save']
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][caster.id]['pending_attack_reaction']
    assert p['trigger'] == 'ray_target_choice' and p['ray_progress']['current'] == 2
    stop = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': p['pending_reaction_id']}
    final = await react(client, s, headers, stop)
    assert not final.get('pending_save')
    for request in (defense, counter):
        replay = await react(client, s, headers, request)
        assert not replay.get('pending_save') and not replay.get('pending_counterspell')
        assert replay['target_results'] == final['target_results']
    for obj in (caster, ward): await db_session.refresh(obj)
    assert caster.spell_slots == {'2nd': 1} and ward.spell_slots['1st'] == 2
    assert ward.hp_current == (100 if kind == 'shield' else 95)


@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_atomic_child_resolution_retry(client, db_session, spell_defense_battle,
        combat_server_dice, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import combat_spell_hit_reaction_service as leaf
    s, _, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, spell_defense_battle)
    request = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    real, commit = leaf.resolve_spell_hit, AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError('spell defense fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('spell defense fault')
    monkeypatch.setattr(leaf, 'resolve_spell_hit', fail_effect if fault == 'effect' else real)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    with pytest.raises(RuntimeError, match='spell defense fault'):
        await react(client, s, headers, request)
    monkeypatch.setattr(leaf, 'resolve_spell_hit', real)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    if fault != 'after_commit':
        for obj in (s, ward, peer): await db_session.refresh(obj)
        assert ward.hp_current == 100 and 'shield_spell' not in ward.conditions
        assert peer.spell_slots['4th'] == 1 and read_gameplay_state(s).adjudication.instant_counter_windows
    result = await react(client, s, headers, request)
    assert result['damage'] == 0 and not result.get('pending_save')
    assert (await react(client, s, headers, defense))['damage'] == 0
    for obj in (ward, peer): await db_session.refresh(obj)
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0


@pytest.mark.parametrize('change', ['parent', 'trigger', 'force_end'])
async def test_invalid_parent_never_applies_old_hit(client, db_session, spell_defense_battle,
        combat_server_dice, change):
    s, caster, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, spell_defense_battle)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat): await db_session.refresh(obj)
    if change == 'force_end':
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
    else:
        identity = caster.id if change == 'parent' else ward.id
        state = get_turn_state(combat, identity)
        if change == 'parent':
            state['pending_spell'] = {**state['pending_spell'], 'pending_spell_id': 'replacement-spell'}
        else:
            state['pending_attack_reaction'] = {'trigger': 'incoming_attack', 'pending_reaction_id': 'replacement-hit'}
        save_turn_state(combat, identity, state)
    await db_session.commit()
    if change != 'force_end':
        assert not (await prompt(client, s, peer, headers))['options']
        await react(client, s, headers, choice(peer, combat, p, 'decline'))
    done = await react(client, s, headers, defense)
    assert done['reaction_effect']['cancelled'] and not done.get('pending_save')
    for obj in (ward, combat): await db_session.refresh(obj)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2 and 'shield_spell' not in ward.conditions
    if change == 'parent':
        assert get_turn_state(combat, caster.id)['pending_spell']['pending_spell_id'] == 'replacement-spell'
    elif change == 'trigger':
        assert get_turn_state(combat, ward.id)['pending_attack_reaction']['pending_reaction_id'] == 'replacement-hit'


async def test_self_target_keeps_cast_and_defense_state(client, db_session, spell_defense_battle, combat_server_dice):
    s, caster, combat, headers, body, _, peer = spell_defense_battle
    caster.hp_current = 100
    caster.derived = {**caster.derived, 'hp_max': 100, 'ac': 15}
    caster.known_spells = ['Shield']
    body['target_ids'] = [caster.id]
    battle = (s, caster, combat, headers, body, caster, peer)
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, battle)
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4))
    for obj in (caster, combat): await db_session.refresh(obj)
    state = get_turn_state(combat, caster.id)
    assert caster.hp_current == 100 and caster.spell_slots['1st'] == 2
    assert state['action_used'] and state['reaction_used'] and not state.get('pending_spell')
    assert not (await react(client, s, headers, defense)).get('pending_save')


async def test_defender_incapacitated_while_countering_cancels_only_defense(client, db_session,
        spell_defense_battle, combat_server_dice):
    s, _, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, spell_defense_battle)
    p = await prompt(client, s, peer, headers)
    await db_session.refresh(ward)
    ward.conditions = ['incapacitated']
    await db_session.commit()
    done = await react(client, s, headers, choice(peer, combat, p, 'decline'))
    assert done['reaction_effect']['cancelled'] and not done['reaction_effect']['counterspelled']
    assert done['damage'] == 6 and not done.get('pending_save')
    assert (await react(client, s, headers, defense))['reaction_effect']['cancelled']
    await db_session.refresh(ward)
    assert ward.hp_current == 94 and ward.spell_slots['1st'] == 2 and 'shield_spell' not in ward.conditions


@pytest.mark.parametrize('never', [False, True])
async def test_counter_handoff_to_ai_resolves_existing_hit(client, db_session, spell_defense_battle,
        combat_server_dice, never):
    from services.character_control_service import reconcile_control_change
    s, _, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    _, _, defense, _ = await begin(client, db_session, spell_defense_battle)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert ward.hp_current == (94 if never else 100)
    assert ward.spell_slots['1st'] == 2 and peer.spell_slots['3rd'] == int(never)
    assert not (await react(client, s, headers, defense)).get('pending_save')


async def test_current_controller_before_initial_and_nested_receipt_replay(client, db_session,
        spell_defense_battle, combat_server_dice, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    s, caster, combat, headers, _, ward, peer = spell_defense_battle
    guest = User(id=str(uuid4()), username='spell-defense-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=caster.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    url, _, defense, _ = await begin(client, db_session, spell_defense_battle)
    p = await prompt(client, s, peer, headers)
    for obj in (s, combat, ward, peer): await db_session.refresh(obj)
    set_character_control(s, ward, user_id=guest.id)
    set_character_control(s, peer, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert p['pending_reaction_id'] not in str((await client.get(url, headers=headers)).json())
    counter = choice(peer, combat, p, spell_slot_level=4)
    for request in (defense, counter):
        denied = await client.post(url + '/reaction', headers=headers, json=request)
        assert denied.status_code == 403, denied.text
    assert (await react(client, s, guest_headers, counter))['damage'] == 0
    for request in (defense, counter):
        assert (await react(client, s, guest_headers, request))['damage'] == 0
        assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403


@pytest.mark.parametrize('corruption', ['cycle', 'evicted', 'other_combat'])
async def test_receipt_chain_never_reexecutes_invalid_parent(client, db_session, spell_defense_battle,
        combat_server_dice, corruption):
    from services.gameplay_domain import write_gameplay_state
    s, _, combat, headers, _, ward, peer = spell_defense_battle
    combat_server_dice(d20=[10], damage=[3])
    url, root, defense, _ = await begin(client, db_session, spell_defense_battle)
    counter = choice(peer, combat, await prompt(client, s, peer, headers), spell_slot_level=4)
    await react(client, s, headers, counter)
    for obj in (s, ward, peer): await db_session.refresh(obj)
    saved = read_gameplay_state(s)
    child = saved.adjudication.combat_commands[f"reaction:{defense['pending_reaction_id']}"]
    parent = saved.adjudication.combat_commands[child.follow_spell_receipt]
    if corruption == 'cycle': parent.follow_spell_receipt = f"reaction:{counter['pending_reaction_id']}"
    elif corruption == 'evicted': parent.response = None
    else: parent.combat_id = 'another-battle'
    write_gameplay_state(s, saved)
    await db_session.commit()
    rejected = await client.post(url + '/reaction', headers=headers, json=counter)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(ward)
    await db_session.refresh(peer)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2 and peer.spell_slots['4th'] == 0
