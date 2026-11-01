"""Saved post-damage concentration choices never reapply the injury."""
import asyncio
import json
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.langgraph_client import langgraph_client
from services.gameplay_domain import read_gameplay_state
from services.dnd_character_rules import set_temporary_hp
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_exploration_concentration_exit import web
from tests.integration.test_exploration_receipt_projection import choice

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, monkeypatch, dice, *, damage=3, temporary=0, following=None,
                configure=None, delta_factory=None, rolls=None, damage_rolls=None):
    actor, session, auth = fixture
    actor.char_class, actor.level = 'Fighter', 13
    actor.class_resources = {'indomitable_remaining': 2}
    actor.hp_current = 50
    peer, identity = await web(db, fixture)
    if temporary:
        set_temporary_hp(actor, temporary)
    if configure:
        configure(actor, session, peer)
    await db.commit()
    delta = {'characters': [{'id': actor.id, 'hp_change': -damage}]}
    if following:
        delta['characters'].append({'id': actor.id, **following})
    if delta_factory:
        delta = delta_factory(actor)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '碎石落下，伤害已经结算。', 'state_delta': delta,
        'needs_check': {'required': False}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    dice(d20=[1] if rolls is None else rolls, damage=damage_rolls or [])
    body = {'session_id': session.id, 'character_id': actor.id, 'action_text': '调查碎石。', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=auth, json=body)
    assert response.status_code == 200, response.text
    return body, response.json(), dm, peer, identity


@pytest.mark.parametrize('accept', [False, True])
async def test_damage_paid_once_before_optional_concentration_reroll(client, db_session, observer, monkeypatch, combat_server_dice, accept):
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    prompt = first['exploration_reaction_prompt']
    assert prompt and prompt['save_kind'] == 'concentration'
    assert prompt['damage_applied'] == 3 and prompt['save_result']['d20'] == 1
    assert '_concentration_check' not in prompt
    await db_session.refresh(actor)
    assert actor.hp_current == 47 and actor.concentration == 'Web'
    combat_server_dice(d20=[20], damage=[])
    payload = {**choice(prompt), 'reaction_type': 'indomitable' if accept else 'decline'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    responses = await asyncio.gather(*(client.post(url, headers=auth, json=payload) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    for entity in (actor, peer, session): await db_session.refresh(entity)
    assert actor.hp_current == 47
    assert actor.concentration == ('Web' if accept else None)
    assert ('restrained' in peer.conditions) is accept
    assert actor.class_resources['indomitable_remaining'] == (1 if accept else 2)
    assert read_gameplay_state(session).adjudication.exploration_consequences is None
    saved = deepcopy(session.game_state)
    replay = await client.post('/game/action', headers=auth, json=body)
    assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None
    await db_session.refresh(session)
    assert session.game_state == saved
    dm.assert_awaited_once()


async def test_old_choice_cancels_without_spending_or_ending_new_same_named_spell(client, db_session, observer, monkeypatch, combat_server_dice):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
    from services.concentration_identity_service import INSTANCE_KEY
    actor, session, auth = observer
    body, first, dm, peer, original_id = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    await db_session.refresh(actor); await db_session.refresh(peer); await db_session.refresh(session)
    await set_concentration_with_cleanup(db_session, session, actor, 'Web')
    peer.conditions = ['restrained']
    track_concentration_condition(peer, 'restrained', caster_id=actor.id, spell_name='Web', condition_preexisting=False)
    await db_session.commit()
    newer_id = actor.class_resources[INSTANCE_KEY]['id']
    assert newer_id != original_id
    payload = {**choice(first['exploration_reaction_prompt']), 'reaction_type': 'indomitable'}
    done = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=auth, json=payload)
    assert done.status_code == 200, done.text
    assert done.json()['dice_display'][0]['cancelled'] is True
    for entity in (actor, peer): await db_session.refresh(entity)
    assert actor.hp_current == 47 and actor.concentration == 'Web' and peer.conditions == ['restrained']
    assert actor.class_resources[INSTANCE_KEY]['id'] == newer_id and actor.class_resources['indomitable_remaining'] == 2
    dm.assert_awaited_once()


@pytest.mark.parametrize('advantage', [False, True])
async def test_choose_one_original_die_and_keep_the_other(client, db_session, observer, monkeypatch, combat_server_dice, advantage):
    def configure(actor, session, peer):
        if advantage:
            from services.dnd_rules import calc_derived
            actor.subclass, actor.feats, actor.known_spells = 'Eldritch Knight', [{'name': 'War Caster'}], ['Shield']
            actor.derived = calc_derived('Fighter', 13, actor.ability_scores, actor.subclass, feats=actor.feats)
        else:
            actor.condition_durations = {'exhaustion_level': 3}
    actor, session, auth = observer
    body, first, dm, _, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        configure=configure, rolls=[2, 1])
    prompt = first['exploration_reaction_prompt']
    assert prompt['save_kind'] == 'concentration'
    save = prompt['save_result']
    assert {save['d20'], save['other_roll']} == {1, 2}
    selected = 'other' if advantage else 'used'  # Replace original 1, retain 2.
    combat_server_dice(d20=[20], damage=[])
    payload = {**choice(prompt), 'reaction_type': 'indomitable', 'indomitable_die': selected}
    done = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=auth, json=payload)
    assert done.status_code == 200, done.text
    roll = done.json()['dice_display'][0]
    assert roll['d20'] == (20 if advantage else 2)
    assert roll['indomitable']['retained_roll'] == 2 and roll['indomitable']['rolls'] == [20]
    await db_session.refresh(actor)
    assert actor.hp_current == 47 and actor.class_resources['indomitable_remaining'] == 1
    assert (actor.concentration == 'Web') is advantage


@pytest.mark.parametrize('after', [False, True])
async def test_actual_commit_fault_replays_saved_check_and_cleanup_once(client, db_session, observer, monkeypatch, combat_server_dice, after):
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        following={'hp_change': -4})
    payload = choice(first['exploration_reaction_prompt'])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    original = AsyncSession.commit
    async def fail(db):
        if after: await original(db)
        raise RuntimeError('concentration commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='concentration commit fault'):
            await client.post(url, headers=auth, json=payload)
    for entity in (actor, peer, session): await db_session.refresh(entity)
    assert actor.hp_current == (43 if after else 47)
    assert (actor.concentration is None) is after
    assert ('restrained' not in peer.conditions) is after
    replay = await client.post('/game/action', headers=auth, json=body)
    assert replay.status_code == 200
    if not after: assert replay.json()['exploration_reaction_prompt']['save_result']['d20'] == 1
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200, done.text
    for entity in (actor, peer): await db_session.refresh(entity)
    assert actor.hp_current == 43 and actor.concentration is None and peer.conditions == []
    dm.assert_awaited_once()


@pytest.mark.parametrize('damage', [0, 3, 100])
async def test_zero_damage_failed_save_without_uses_and_incapacity(client, db_session, observer, monkeypatch, combat_server_dice, damage):
    def configure(actor, session, peer):
        actor.class_resources = {**actor.class_resources, 'indomitable_remaining': 0}
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        damage=damage, configure=configure)
    assert first['exploration_reaction_prompt'] is None
    checks = [row for row in first['dice_display'] if row.get('type') == 'concentration']
    assert len(checks) == (1 if damage == 3 else 0)
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert (actor.concentration == 'Web') is (damage == 0)
    assert ('restrained' in peer.conditions) is (damage == 0)
    assert actor.hp_current == max(0, 50 - damage)


async def test_ai_concentration_uses_indomitable_once_without_human_prompt(client, db_session, observer, monkeypatch, combat_server_dice):
    from services.character_control_service import set_character_control
    def configure(actor, session, peer):
        set_character_control(session, actor, user_id=None)
    actor, session, auth = observer
    body, first, dm, _, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        configure=configure, rolls=[1, 20])
    assert first['exploration_reaction_prompt'] is None
    check = next(row for row in first['dice_display'] if row.get('type') == 'concentration')
    assert check['d20'] == 20 and check['indomitable']['original_d20'] == 1
    assert (await client.post('/game/action', headers=auth, json=body)).status_code == 200
    await db_session.refresh(actor)
    assert actor.hp_current == 47 and actor.concentration == 'Web' and actor.class_resources['indomitable_remaining'] == 1


async def test_concentration_choice_follows_current_controller_and_hides_private_check(client, db_session, observer, monkeypatch, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    guest = User(id=str(uuid4()), username='concentration-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush(); await db_session.refresh(session)
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player')])
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    assert (await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))).status_code == 403
    for headers in (auth, guest_auth):
        snapshot = (await client.get(f'/game/sessions/{session.id}', headers=headers)).json()
        serialized = json.dumps(snapshot)
        assert '_concentration_check' not in serialized and 'exploration_consequences' not in serialized
    done = await client.post(url, headers=guest_auth, json=choice(first['exploration_reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor)
    assert actor.hp_current == 47 and actor.concentration is None


@pytest.mark.parametrize('kind', ['long_cast', 'ready'])
async def test_failed_damage_save_closes_long_cast_or_retained_ready_hold(client, db_session, observer, combat_server_dice, kind):
    from models import CombatState
    from services.state_applicator import StateApplicator
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from tests.integration.test_long_casting_actions import start, saved
    actor, session, auth = observer
    actor.level, actor.class_resources = 13, {'indomitable_remaining': 2}
    if kind == 'long_cast':
        casting = await start(db_session, session, actor)  # Explicit kernel probe, not Identify feature acceptance.
    else:
        combat = CombatState(id=str(uuid4()), session_id=session.id, turn_order=[], round_number=1,
            current_turn_index=0, entity_positions={}, turn_states={}, grid_data={})
        db_session.add(combat)
        name = '准备法术: Fire Bolt'
        await set_concentration_with_cleanup(db_session, session, actor, name)
        save_turn_state(combat, actor.id, {'ready_action': {'action_type': 'spell', 'spell_name': 'Fire Bolt',
            'concentration_spell_name': name, 'slot_already_consumed': True}})
        await db_session.commit()
    combat_server_dice(d20=[1], damage=[])
    applied = await StateApplicator(db_session).apply(session, json.dumps({'action_type': 'exploration',
        'state_delta': {'characters': [{'id': actor.id, 'hp_change': -3}]}}), [actor], actor_user_id=session.user_id)
    await db_session.commit()
    prompt = applied.exploration_reaction_prompt
    assert prompt['save_kind'] == 'concentration'
    done = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=auth, json=choice(prompt))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 27 and actor.concentration is None
    if kind == 'long_cast':
        assert saved(session, casting).phase == 'interrupted' and actor.spell_slots == {'1st': 2}
    else:
        await db_session.refresh(combat)
        state = get_turn_state(combat, actor.id)
        assert 'ready_action' not in state and state['ready_action_failed']['reason'] == 'concentration_lost'


async def test_each_injury_has_its_own_saved_concentration_choice(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm, _, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        following={'hp_change': -4})
    combat_server_dice(d20=[20, 1], damage=[])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    second = await client.post(url, headers=auth, json={**choice(first['exploration_reaction_prompt']), 'reaction_type': 'indomitable'})
    assert second.status_code == 200, second.text
    prompt = second.json()['exploration_reaction_prompt']
    assert prompt['save_kind'] == 'concentration' and prompt['damage_applied'] == 4
    assert prompt['save_result']['d20'] == 1
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] == prompt
    await db_session.refresh(actor)
    assert actor.hp_current == 43 and actor.class_resources['indomitable_remaining'] == 1
    done = await client.post(url, headers=auth, json=choice(prompt))
    assert done.status_code == 200
    await db_session.refresh(actor)
    assert actor.hp_current == 43 and actor.concentration is None
    dm.assert_awaited_once()


@pytest.mark.parametrize('damage', [6, 25])
async def test_wild_shape_damage_and_overflow_count_without_using_normal_hp_loss(client, db_session, observer, monkeypatch, combat_server_dice, damage):
    from services.dnd_rules import calc_derived
    def configure(actor, session, peer):
        actor.char_class, actor.level = 'Druid', 8
        actor.derived = calc_derived('Druid', 8, actor.ability_scores)
        actor.proficient_saves = ['int', 'wis']
        actor.class_resources = {**actor.class_resources, 'wild_shape_active': 'Wolf', 'wild_shape_hp': 10}
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        damage=damage, configure=configure)
    assert first['exploration_reaction_prompt'] is None
    check = next(row for row in first['dice_display'] if row.get('type') == 'concentration')
    assert check['damage_applied'] == damage and check['dc'] == max(10, damage // 2)
    await db_session.refresh(actor)
    assert actor.hp_current == (50 if damage == 6 else 35) and actor.concentration is None
    assert actor.class_resources.get('wild_shape_hp', 0) == (4 if damage == 6 else 0)


@pytest.mark.parametrize('kind', ['save', 'attack', 'disarm', 'fall'])
async def test_trap_and_pre_damage_choices_continue_into_post_damage_concentration(client, db_session, observer, monkeypatch, combat_server_dice, kind):
    from services.character_control_service import set_character_control
    def configure(actor, session, peer):
        if kind == 'fall':
            peer.known_spells = peer.prepared_spells = ['Feather Fall']
            peer.spell_slots, peer.equipment = {'1st': 2}, {'gear': ['Small Feather']}
            set_character_control(session, peer, user_id=session.user_id)
    def delta(actor):
        trap = {'id': 'con-trap', 'name': '专注机关', 'save_ability': 'con', 'save_dc': 30,
            'disarm_dc': 30, 'attack_bonus': 100, 'damage_dice': '1d4', 'half_on_save': False,
            'damage_type': 'fall' if kind == 'fall' else 'piercing'}
        key = {'attack': 'trap_attacks', 'disarm': 'trap_disarms'}.get(kind, 'trap_triggers')
        return {key: [{'actor_id': actor.id, 'target_id': actor.id, 'trap': trap}]}
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        configure=configure, delta_factory=delta, rolls=[15, 1] if kind == 'attack' else [1, 1, 1], damage_rolls=[3])
    prompt = first['exploration_reaction_prompt']
    url = f'/game/sessions/{session.id}/exploration-reaction'
    stages = []
    while prompt and prompt.get('save_kind') != 'concentration':
        stages.append(prompt['type'])
        assert len(stages) <= 2
        await db_session.refresh(actor)
        assert actor.hp_current == 50
        response = await client.post(url, headers=auth, json=choice(prompt))
        assert response.status_code == 200, response.text
        prompt = response.json()['exploration_reaction_prompt']
    assert prompt and prompt['damage_applied'] == 3
    assert stages == ([] if kind == 'attack' else ['indomitable', 'feather_fall'] if kind == 'fall' else ['indomitable'])
    await db_session.refresh(actor)
    assert actor.hp_current == 47
    done = await client.post(url, headers=auth, json=choice(prompt))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert actor.hp_current == 47 and actor.concentration is None and 'restrained' not in peer.conditions
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] is None
    dm.assert_awaited_once()


async def test_ai_takeover_of_saved_human_concentration_uses_original_save(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    assert first['exploration_reaction_prompt']['save_result']['d20'] == 1
    changed = await client.post(f'/game/sessions/{session.id}/characters/{actor.id}/controller',
        headers=auth, json={'kind': 'ai'})
    assert changed.status_code == 200, changed.text
    combat_server_dice(d20=[20], damage=[])
    payload = {'character_id': actor.id, 'request_id': str(uuid4())}
    url = f'/game/sessions/{session.id}/ai-takeover'
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200, done.text
    roll = done.json()['dice_display'][0]
    assert roll['indomitable']['original_d20'] == 1 and roll['d20'] == 20
    for entity in (actor, peer, session): await db_session.refresh(entity)
    assert actor.hp_current == 47 and actor.concentration == 'Web' and peer.conditions == ['restrained']
    assert actor.class_resources['indomitable_remaining'] == 1
    saved = deepcopy(session.game_state)
    for _ in range(2):
        replay = await client.post(url, headers=auth, json=payload)
        assert replay.status_code == 200 and replay.json() == done.json()
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 47 and actor.class_resources['indomitable_remaining'] == 1 and session.game_state == saved
    dm.assert_awaited_once()


async def test_saved_v1_queue_only_upgrades_unpaid_damage(client, db_session, observer, monkeypatch, combat_server_dice):
    from services.gameplay_domain import write_gameplay_state
    actor, session, auth = observer
    body, first, dm, _, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        following={'hp_change': -4})
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    queue = state.adjudication.exploration_consequences
    assert queue.version == 1 and queue.cursor == 1
    # Persist the previous version's combined character steps, including one
    # already paid before its saved cursor. Only the remaining step may run.
    for step in queue.steps:
        if step['kind'] == 'character_damage':
            step['kind'] = 'character'
            step['payload'] = {'id': step['payload']['id'], 'hp_change': -step['payload']['damage']}
    write_gameplay_state(session, state)
    await db_session.commit()
    combat_server_dice(d20=[20, 1], damage=[])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    next_response = await client.post(url, headers=auth,
        json={**choice(first['exploration_reaction_prompt']), 'reaction_type': 'indomitable'})
    assert next_response.status_code == 200, next_response.text
    prompt = next_response.json()['exploration_reaction_prompt']
    assert prompt['damage_applied'] == 4 and prompt['save_result']['d20'] == 1
    await db_session.refresh(actor)
    assert actor.hp_current == 43 and actor.class_resources['indomitable_remaining'] == 1
    assert (await client.post(url, headers=auth, json=choice(prompt))).status_code == 200
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] is None
    await db_session.refresh(actor)
    assert actor.hp_current == 43
    dm.assert_awaited_once()


async def test_feather_fall_prevents_damage_and_concentration_check(client, db_session, observer, monkeypatch, combat_server_dice):
    from services.character_control_service import set_character_control
    def configure(actor, session, peer):
        peer.known_spells = peer.prepared_spells = ['Feather Fall']
        peer.spell_slots, peer.equipment = {'1st': 2}, {'gear': ['Small Feather']}
        set_character_control(session, peer, user_id=session.user_id)
    def delta(actor):
        return {'trap_triggers': [{'target_id': actor.id, 'trap': {'id': 'fall-zero', 'name': '坠落',
            'save_ability': 'con', 'save_dc': 30, 'damage_dice': '1d4', 'half_on_save': False,
            'damage_type': 'fall'}}]}
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        configure=configure, delta_factory=delta, rolls=[1], damage_rolls=[3])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    fall = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert fall.status_code == 200, fall.text
    prompt = fall.json()['exploration_reaction_prompt']
    assert prompt['type'] == 'feather_fall'
    done = await client.post(url, headers=auth, json={**choice(prompt), 'reaction_type': 'feather_fall'})
    assert done.status_code == 200, done.text
    assert done.json()['exploration_reaction_prompt'] is None
    assert not any(row.get('type') == 'concentration' for row in done.json()['dice_display'])
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert actor.hp_current == 50 and actor.concentration == 'Web'
    assert actor.class_resources['indomitable_remaining'] == 2 and peer.spell_slots['1st'] == 1
    replay = await client.post('/game/action', headers=auth, json=body)
    assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None
    dm.assert_awaited_once()


async def test_temporary_hp_still_checks_full_damage_and_pauses_next_delta(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm, peer, _ = await begin(client, db_session, observer, monkeypatch, combat_server_dice,
        damage=25, temporary=30, following={'conditions_add': ['prone']})
    prompt = first['exploration_reaction_prompt']
    assert prompt and prompt['save_result']['dc'] == 12 and prompt['damage_applied'] == 25
    await db_session.refresh(actor)
    assert actor.hp_current == 50 and 'prone' not in actor.conditions
    done = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=auth, json=choice(prompt))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor)
    assert actor.hp_current == 50 and 'prone' in actor.conditions and actor.concentration is None
    dm.assert_awaited_once()
