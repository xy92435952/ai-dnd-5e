"""A paid Rebuke save can end when a participant leaves, without new costs."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from tests.integration.test_cross_character_ready import cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_character_rebuke import pause_rebuke
from tests.integration.test_banishment_defense_recovery import mark_absent, STATUSES
from tests.integration.test_banishment_hit_protection_recovery import remove_position, forbid_roll
from tests.integration.test_active_after_damage import after_battle, begin as active_begin  # noqa: F401
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, protection_battle  # noqa: F401
from tests.integration.test_active_concentration import decision as save_choice
from tests.integration.test_commanders_strike import begin as command_begin

pytestmark = pytest.mark.integration


async def stage(client, db, battle, dice, *, bardic=False, who='target', status='active', removed=True):
    session, caster, target, combat, move, host, guest = battle
    url, original, answer = await pause_rebuke(client, db, battle, dice, bardic=bardic)
    await db.refresh(caster)
    await db.refresh(target)
    await db.refresh(combat)
    key = 'pending_reaction_save' if bardic else 'pending_indomitable'
    event = deepcopy(combat.turn_states[target.id][key]['continuation'])
    hp = (caster.hp_current, target.hp_current)
    resources = deepcopy(target.class_resources)
    participant = caster if who == 'caster' else target
    await mark_absent(db, session, combat, participant, status)
    if removed:
        await remove_position(db, combat, participant.id)
    return {'session': session, 'caster': caster, 'target': target, 'combat': combat, 'move': move,
        'host': host, 'guest': guest, 'url': url, 'original': original, 'answer': answer,
        'key': key, 'event': event, 'hp': hp, 'resources': resources}


async def verify(client, db, case, response):
    assert response.status_code == 200, response.text
    done = response.json()
    assert not done['pending_save'] and not done['pending_movement'] and done['reaction_prompt'] is None
    effect = done['reaction_effect']
    assert effect['cancelled'] and effect['cancellation_reason'] == 'participant_absent'
    assert effect['damage_dealt'] == 0 and effect['save'] == case['event']['save']
    assert effect['damage_roll'] == case['event']['damage_roll']
    assert not done.get('dice_roll')
    await db.refresh(case['caster'])
    await db.refresh(case['target'])
    await db.refresh(case['combat'])
    assert (case['caster'].hp_current, case['target'].hp_current) == case['hp']
    assert case['caster'].spell_slots['1st'] == 1
    for name in ('bardic_inspiration', 'indomitable_remaining'):
        assert case['target'].class_resources.get(name) == case['resources'].get(name)
    states = case['combat'].turn_states
    assert states[case['caster'].id]['reaction_used'] and states[case['target'].id]['reaction_used']
    assert not states[case['target'].id].get(case['key'])
    root = await client.post(case['url']+'/reaction', headers=case['host'], json=case['original'])
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['reaction_effect']['cancelled'] and root.json()['reaction_effect']['damage_dealt'] == 0
    assert root.json()['dice_result']['cancelled']
    parent = await client.post(case['url']+'/move', headers=case['host'], json=case['move'])
    assert parent.status_code == 200 and not parent.json()['pending_movement'], parent.text
    # The paid Ready attack caused the trigger and must not be erased by cancellation of its retaliation.
    assert parent.json()['ready_action_results'][0]['damage'] > 0
    return done


@pytest.mark.parametrize('bardic', [False, True])
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('status', STATUSES)
@pytest.mark.parametrize('decline', [False, True])
@pytest.mark.parametrize('removed', [False, True])
async def test_absent_paid_rebuke_closes_its_save_and_parent_move(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, bardic, who, status, decline, removed):
    case = await stage(client, db_session, cross_ready, combat_server_dice,
        bardic=bardic, who=who, status=status, removed=removed)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(case['url'], headers=case['guest'])).json()
    prompt = snapshot['turn_states'][case['target'].id][case['key']]
    assert prompt['options'] == [] and prompt['can_react']
    assert prompt['cancelled_action'] == 'reaction_spell'
    answer = {**case['answer'], **({'reaction_type': 'decline'} if decline else {})}
    results = await asyncio.gather(*(client.post(case['url']+'/reaction', headers=case['guest'], json=answer) for _ in range(2)))
    done = await verify(client, db_session, case, results[0])
    assert results[1].status_code == 200 and results[1].json() == done


@pytest.mark.parametrize('bardic', [False, True])
@pytest.mark.parametrize('who', ['caster', 'target'])
@pytest.mark.parametrize('fault', ['before', 'after'])
async def test_cancellation_and_move_commit_together(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, bardic, who, fault):
    from services import state_revision_service as revisions
    case = await stage(client, db_session, cross_ready, combat_server_dice, bardic=bardic, who=who)
    original = revisions.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(revisions.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if fault == 'after':
            await original(db, session, **kwargs)
        raise RuntimeError('paid rebuke cancellation commit fault')
    monkeypatch.setattr(revisions, 'commit_revisioned', fail)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    with pytest.raises(RuntimeError, match='paid rebuke cancellation commit fault'):
        await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])
    monkeypatch.setattr(revisions, 'commit_revisioned', original)
    await db_session.refresh(case['combat'])
    await db_session.refresh(case['target'])
    assert bool(case['combat'].turn_states[case['target'].id].get(case['key'])) == (fault == 'before')
    assert case['target'].hp_current == case['hp'][1]
    result = await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('bardic', [False, True])
@pytest.mark.parametrize('field', ['target_id', 'combat_id', 'pending_reaction_id', 'pending_spell_id', 'event', 'turn'])
async def test_original_event_binding_survives_absence(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, bardic, field):
    case = await stage(client, db_session, cross_ready, combat_server_dice, bardic=bardic)
    combat, target = case['combat'], case['target']
    before = deepcopy(combat.turn_states)
    round_before = combat.round_number
    wrong = deepcopy(case['answer'])
    if field == 'event':
        states = deepcopy(before)
        states[target.id][case['key']]['continuation']['key'] = f'reaction:{uuid4()}'
        combat.turn_states = states
    elif field == 'turn':
        combat.round_number += 1
    else:
        wrong[field] = str(uuid4())
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    refused = await client.post(case['url']+'/reaction', headers=case['guest'], json=wrong)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(combat)
    assert combat.turn_states[target.id][case['key']]['pending_reaction_id'] == case['answer']['pending_reaction_id']
    combat.turn_states, combat.round_number = before, round_before
    await db_session.commit()
    result = await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('bardic', [False, True])
async def test_lost_optional_resource_does_not_block_cancel(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, bardic):
    case = await stage(client, db_session, cross_ready, combat_server_dice, bardic=bardic)
    target = case['target']
    resources = deepcopy(target.class_resources)
    resources['indomitable_remaining'] = 0
    if bardic:
        resources['bardic_inspiration']['uses_remaining'] = 0
    target.class_resources = resources
    case['resources'] = deepcopy(resources)
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])
    await verify(client, db_session, case, result)


@pytest.mark.parametrize('bardic', [False, True])
async def test_current_controller_owns_cancel_and_replay_in_http_and_ws(client, db_session,
        cross_ready, combat_server_dice, monkeypatch, bardic):
    from unittest.mock import AsyncMock
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case = await stage(client, db_session, cross_ready, combat_server_dice, bardic=bardic)
    session, target, caster, combat = (case[k] for k in ('session', 'target', 'caster', 'combat'))
    assert case['key'] not in str((await client.get(case['url'], headers=case['host'])).json())
    assert (await client.post(case['url']+'/reaction', headers=case['host'], json=case['answer'])).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, target.user_id]))
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction'), db=db_session)
    views = {call.args[1]: call.args[2] for call in sent.await_args_list}
    assert case['key'] not in str(views[caster.user_id])
    assert 'reaction_spell' in str(views[target.user_id])
    assert 'pending_movement_continuation' not in str(views)
    await db_session.refresh(session)
    set_character_control(session, target, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])).status_code == 403
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(case['url']+'/reaction', headers=case['host'], json=case['answer'])
    await verify(client, db_session, case, result)
    assert (await client.post(case['url']+'/reaction', headers=case['guest'], json=case['answer'])).status_code == 403
    assert (await client.post(case['url']+'/reaction', headers=case['host'], json=case['answer'])).json() == result.json()


@pytest.mark.parametrize('bardic', [False, True])
@pytest.mark.parametrize('who', ['caster', 'target'])
async def test_paid_rebuke_cancel_finishes_active_attack_parent(client, db_session, after_battle,
        combat_server_dice, monkeypatch, bardic, who):
    session, _, combat, headers, caster, target, _ = after_battle
    target.class_resources = {'indomitable_remaining': 1,
        **({'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}} if bardic else {})}
    await db_session.commit()
    url, original, hit, rebuke = await active_begin(client, after_battle, combat_server_dice)
    combat_server_dice(d20=[1], damage=[6, 4])
    started = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert started.status_code == 200 and started.json()['pending_save'], started.text
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    hp = caster.hp_current
    key = 'pending_reaction_save' if bardic else 'pending_indomitable'
    prompt = deepcopy(combat.turn_states[target.id][key])
    participant = caster if who == 'caster' else target
    await mark_absent(db_session, session, combat, participant)
    await remove_position(db_session, combat, participant.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    answer = save_choice(target, combat, prompt, 'bardic_reaction_save' if bardic else 'indomitable')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    assert done.json()['reaction_effect']['cancelled'] and not done.json().get('dice_roll')
    root = await client.post(url+'/damage-roll', headers=headers, json=original)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['total_damage'] == hit['total_damage'] and root.json()['damage_rolls'] == hit['damage_rolls']
    old = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert old.status_code == 200 and old.json()['reaction_effect']['cancelled'], old.text
    assert not old.json()['pending_save']
    await db_session.refresh(target)
    await db_session.refresh(caster)
    assert target.hp_current == 30 and target.class_resources['indomitable_remaining'] == 1
    assert caster.hp_current == hp and caster.spell_slots['1st'] == 1


@pytest.mark.parametrize('who', ['caster', 'target'])
async def test_paid_rebuke_cancel_finishes_commanded_attack_parent(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, who):
    session, caster, target, combat, _, host, guest = cross_ready
    url, command, attack, _ = await command_begin(client, db_session, cross_ready, mode='rebuke')
    combat_server_dice(d20=[15], damage=[4, 3])
    hit = await client.post(url+'/reaction', headers=guest, json=attack)
    assert hit.status_code == 200, hit.text
    view = (await client.get(url, headers=host)).json()
    prompt = view['turn_states'][caster.id]['pending_attack_reaction']
    from tests.integration.test_movement_incoming_reactions import choice
    rebuke = choice(caster, combat, prompt, 'hellish_rebuke')
    combat_server_dice(d20=[1], damage=[6, 4])
    paid = await client.post(url+'/reaction', headers=host, json=rebuke)
    assert paid.status_code == 200 and paid.json()['pending_save'], paid.text
    await db_session.refresh(combat)
    prompt = deepcopy(combat.turn_states[target.id]['pending_indomitable'])
    participant = caster if who == 'caster' else target
    await mark_absent(db_session, session, combat, participant)
    await remove_position(db_session, combat, participant.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=guest, json=save_choice(target, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    old = await client.post(url+'/reaction', headers=host, json=rebuke)
    assert old.status_code == 200 and old.json()['reaction_effect']['cancelled'], old.text
    parent = await client.post(url+'/maneuver', headers=host, json=command)
    assert parent.status_code == 200 and not parent.json()['pending_save'], parent.text
    root = await client.post(url+'/reaction', headers=guest, json=attack)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    assert root.json()['reaction_effect']['damage'] == hit.json()['reaction_effect']['damage']
    await db_session.refresh(target)
    await db_session.refresh(caster)
    assert target.hp_current == 30 and target.class_resources['indomitable_remaining'] == 1
    assert caster.class_resources['superiority_dice_remaining'] == 3 and caster.spell_slots['1st'] == 0


@pytest.mark.parametrize('who', ['caster', 'target'])
async def test_bardic_already_spent_is_kept_and_its_child_receipt_finishes(client, db_session, cross_ready,
        combat_server_dice, monkeypatch, who):
    from tests.integration.test_movement_incoming_reactions import choice
    session, caster, target, combat, move, host, guest = cross_ready
    url, original, bardic = await pause_rebuke(client, db_session, cross_ready, combat_server_dice, bardic=True)
    combat_server_dice(damage=[1])
    used = await client.post(url+'/reaction', headers=guest, json=bardic)
    assert used.status_code == 200 and used.json()['pending_save'], used.text
    await db_session.refresh(target)
    await db_session.refresh(combat)
    assert target.class_resources['bardic_inspiration']['uses_remaining'] == 0
    prompt = deepcopy(combat.turn_states[target.id]['pending_indomitable'])
    from services.combat_command_service import combat_receipt
    await db_session.refresh(session)
    stored = combat_receipt(session, f"reaction:{bardic['pending_reaction_id']}").response
    assert ((stored.get('reaction_prompt') or {}).get('continuation') or {}).get('key') == prompt['continuation']['key']
    participant = caster if who == 'caster' else target
    await mark_absent(db_session, session, combat, participant)
    await remove_position(db_session, combat, participant.id)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    done = await client.post(url+'/reaction', headers=guest, json=choice(target, combat, prompt, 'indomitable'))
    assert done.status_code == 200 and not done.json()['pending_save'], done.text
    previous = await client.post(url+'/reaction', headers=guest, json=bardic)
    assert previous.status_code == 200 and not previous.json()['pending_save'], previous.text
    assert previous.json()['reaction_effect']['cancelled']
    assert not previous.json()['reaction_effect']['awaiting_save']
    assert previous.json()['reaction_effect']['save'] == done.json()['reaction_effect']['save']
    await db_session.refresh(target)
    assert target.hp_current == 30 and target.class_resources['indomitable_remaining'] == 1
    assert target.class_resources['bardic_inspiration']['uses_remaining'] == 0
