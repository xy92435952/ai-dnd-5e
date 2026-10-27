"""Paid Rebuke damage waits end without paying defenses after absence."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_active_protection import active_battle, protection_battle, incoming_battle, choice  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_after_damage import after_battle, begin  # noqa: F401
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll

pytestmark = pytest.mark.integration


async def stage(client, db, battle, dice, *, who='target', status='active', removed=True,
        kind='absorb_elements', save_history=False):
    session, _, combat, headers, caster, target, _ = battle
    target.known_spells = ['Absorb Elements']
    if kind == 'cutting_words_damage':
        target.char_class, target.subclass, target.level = 'Bard', 'Lore', 6
        target.derived = {**calc_derived('Bard', 6, target.ability_scores, 'Lore'), 'hp_max': 30}
        target.class_resources = {'bardic_inspiration_remaining': 3}
    if save_history:
        target.class_resources = {'indomitable_remaining': 1,
            'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
    await db.commit()
    url, root_request, first, rebuke = await begin(client, battle, dice)
    dice(d20=[1 if save_history else 20], damage=[6, 4])
    started = await client.post(url+'/reaction', headers=headers, json=rebuke)
    saves = []
    if save_history:
        from tests.integration.test_active_concentration import decision
        assert started.status_code == 200, started.text
        saves.append(decision(target, combat, started.json()['reaction_prompt'], 'bardic_reaction_save'))
        dice(damage=[1])
        used = await client.post(url+'/reaction', headers=headers, json=saves[-1])
        assert used.status_code == 200, used.text
        saves.append(decision(target, combat, used.json()['reaction_prompt'], 'indomitable'))
        dice(d20=[20])
        started = await client.post(url+'/reaction', headers=headers, json=saves[-1])
    assert started.status_code == 200 and started.json()['reaction_effect']['awaiting_damage'], started.text
    for obj in (combat, caster, target):
        await db.refresh(obj)
    prompt = deepcopy(combat.turn_states[target.id]['pending_attack_reaction'])
    answer = choice(target, combat, prompt, kind)
    hp = (caster.hp_current, target.hp_current)
    resources, slots = deepcopy(target.class_resources), dict(target.spell_slots)
    participant = caster if who == 'caster' else target
    await mark_absent(db, session, combat, participant, status)
    if removed:
        await remove_position(db, combat, participant.id)
    return dict(session=session, combat=combat, headers=headers, caster=caster, target=target,
        url=url, root_request=root_request, first=first, rebuke=rebuke, started=started.json(),
        answer=answer, hp=hp, resources=resources, slots=slots, event=prompt['active_rebuke_event'], saves=saves)


async def verify(client, db, case, response):
    assert response.status_code == 200, response.text
    done = response.json()
    assert not done['pending_save'] and not done['pending_after_damage'] and not done.get('reaction_prompt')
    incoming = done['reaction_effect']['incoming_attack']
    assert incoming['cancelled'] and incoming['damage'] == 0
    assert incoming['damage_before_reaction'] == case['event']['save_damage']['damage']
    assert not done.get('dice_roll')
    old = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['rebuke'])
    assert old.status_code == 200, old.text
    effect = old.json()['reaction_effect']
    assert effect['cancelled'] and effect['damage_dealt'] == 0
    assert not old.json()['pending_save'] and not effect['awaiting_damage']
    assert effect['save'] == case['event']['save'] and effect['damage_roll'] == case['event']['damage_roll']
    root = await client.post(case['url']+'/damage-roll', headers=case['headers'], json=case['root_request'])
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['damage_rolls'] == case['first']['damage_rolls']
    assert root.json()['total_damage'] == case['first']['total_damage']
    for obj in (case['caster'], case['target'], case['combat']):
        await db.refresh(obj)
    assert (case['caster'].hp_current, case['target'].hp_current) == case['hp']
    assert case['caster'].spell_slots['1st'] == 1
    assert case['target'].spell_slots == case['slots']
    assert {k: v for k, v in case['target'].class_resources.items() if k != 'banishment'} == {
        k: v for k, v in case['resources'].items() if k != 'banishment'}
    states = case['combat'].turn_states
    assert states[case['caster'].id]['reaction_used'] and not states[case['target'].id]['reaction_used']
    assert not states[case['target'].id].get('pending_attack_reaction')
    assert not states[case['target'].id].get('pending_active_aftermath')
    return done


@pytest.mark.parametrize('kind', ['absorb_elements', 'cutting_words_damage', 'decline'])
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('removed', [False, True])
async def test_absent_paid_damage_cancels_without_new_costs_or_rolls(client, db_session, after_battle,
        combat_server_dice, monkeypatch, kind, who, status, removed):
    case = await stage(client, db_session, after_battle, combat_server_dice,
        kind=kind, who=who, status=status, removed=removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['headers'])).json()
    prompt = snapshot['turn_states'][case['target'].id]['pending_attack_reaction']
    assert prompt['options'] == [] and prompt['can_react']
    assert prompt['cancelled_action'] == 'reaction_spell'
    results = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['headers'],
        json=case['answer']) for _ in range(2)))
    done = await verify(client, db_session, case, results[0])
    assert results[1].status_code == 200 and results[1].json() == done


@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_damage_cancel_and_parent_finish_share_one_commit(client, db_session, after_battle,
        combat_server_dice, monkeypatch, who, fault):
    from services import combat_active_after_damage_service as parent
    case = await stage(client, db_session, after_battle, combat_server_dice, who=who)
    original = parent.commit_revisioned
    async def fail(db, session, **kwargs):
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('rebuke damage cancel commit fault')
    monkeypatch.setattr(parent, 'commit_revisioned', fail)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with pytest.raises(RuntimeError, match='rebuke damage cancel commit fault'):
        await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    monkeypatch.setattr(parent, 'commit_revisioned', original)
    await db_session.refresh(case['combat'])
    assert bool(case['combat'].turn_states[case['target'].id].get('pending_attack_reaction')) == (fault == 'before')
    result = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id',
    'event_key', 'event_target', 'event_payload', 'event_turn', 'reaction_type'])
async def test_damage_cancel_requires_original_paid_event(client, db_session, after_battle,
        combat_server_dice, monkeypatch, field):
    case = await stage(client, db_session, after_battle, combat_server_dice)
    combat, target = case['combat'], case['target']
    await db_session.refresh(combat)
    before = deepcopy(combat.turn_states)
    wrong = deepcopy(case['answer'])
    if field.startswith('event_'):
        states = deepcopy(before)
        event = states[target.id]['pending_attack_reaction']['active_rebuke_event']
        if field == 'event_payload': event['payload']['target_id'] = str(uuid4())
        else: event[{'event_key': 'key', 'event_target': 'target_id', 'event_turn': 'turn_token'}[field]] = str(uuid4())
        combat.turn_states = states
    else:
        wrong[field] = 'shield' if field == 'reaction_type' else str(uuid4())
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    refused = await client.post(case['url']+'/reaction', headers=case['headers'], json=wrong)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(combat)
    assert combat.turn_states[target.id]['pending_attack_reaction']['pending_reaction_id'] == case['answer']['pending_reaction_id']
    combat.turn_states = before
    await db_session.commit()
    result = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('kind', ['absorb_elements', 'cutting_words_damage'])
@pytest.mark.parametrize('changed_form', [False, True])
async def test_disappeared_defense_resources_do_not_block_cancel(client, db_session, after_battle,
        combat_server_dice, monkeypatch, kind, changed_form):
    case = await stage(client, db_session, after_battle, combat_server_dice, kind=kind)
    target = case['target']
    await db_session.refresh(target)
    target.spell_slots = {'1st': 0}
    target.class_resources = {**target.class_resources, 'bardic_inspiration_remaining': 0}
    if changed_form:
        target.class_resources['wild_shape_active'] = True
    case['slots'], case['resources'] = dict(target.spell_slots), deepcopy(target.class_resources)
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('who', ['caster', 'target'])
async def test_paid_save_choices_keep_their_costs_and_receive_final_cancel(client, db_session, after_battle,
        combat_server_dice, monkeypatch, who):
    case = await stage(client, db_session, after_battle, combat_server_dice, who=who, save_history=True)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await verify(client, db_session, case, result)
    for answer in case['saves']:
        old = await client.post(case['url']+'/reaction', headers=case['headers'], json=answer)
        assert old.status_code == 200 and not old.json()['pending_save'], old.text
        assert old.json()['reaction_effect']['cancelled'] and not old.json()['reaction_effect']['awaiting_damage']
        assert old.json()['reaction_effect']['save'] == case['event']['save']
    await db_session.refresh(case['target'])
    assert case['target'].class_resources['indomitable_remaining'] == 0
    assert case['target'].class_resources['bardic_inspiration']['uses_remaining'] == 0


async def test_damage_cancel_and_replays_follow_current_controller_in_http_and_ws(client, db_session,
        after_battle, sample_user, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from api.combat._shared import _broadcast_combat
    from models import User, SessionMember
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case = await stage(client, db_session, after_battle, combat_server_dice)
    session, target, combat = (case[key] for key in ('session', 'target', 'combat'))
    guest = User(id=str(uuid4()), username='absent-rebuke-defense', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    await db_session.refresh(session)
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, target, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=case['caster'].id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=target.id,
            role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    host = (await client.get(case['url'], headers=case['headers'])).json()
    own = (await client.get(case['url'], headers=guest_headers)).json()
    assert 'pending_attack_reaction' not in host['turn_states'][target.id]
    assert own['turn_states'][target.id]['pending_attack_reaction']['cancelled_action'] == 'reaction_spell'
    assert 'active_rebuke_event' not in str(own)
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    views = {call.args[1]: call.args[2] for call in sent.await_args_list}
    assert 'pending_attack_reaction' not in str(views[sample_user.id])
    assert 'reaction_spell' in str(views[guest.id])
    assert 'active_rebuke_event' not in str(views) and 'pending_active_aftermath' not in str(views)
    await db_session.refresh(session)
    set_character_control(session, target, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=guest_headers, json=case['answer'])).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])
    await verify(client, db_session, case, result)
    assert (await client.post(case['url']+'/reaction', headers=guest_headers, json=case['answer'])).status_code == 403
    assert (await client.post(case['url']+'/reaction', headers=case['headers'], json=case['answer'])).json() == result.json()
