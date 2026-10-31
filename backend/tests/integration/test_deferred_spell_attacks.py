"""A proposed spell cannot reveal or consume its attack before Counterspell."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_turn_state_service import get_turn_state
from tests.integration.test_instant_counterspell import counter_battle, spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, monkeypatch, *, rays=False):
    from services import combat_spell_prepare_service as service
    s, caster, combat, headers, body = battle
    name, level = ('Scorching Ray', 2) if rays else ('Fire Bolt', 0)
    caster.known_spells = caster.prepared_spells = [name, 'Counterspell']
    body.update(spell_name=name, spell_level=level)
    await db.commit()
    calls = []
    original = service.roll_spell_attack
    async def observe(*args, **kwargs):
        result = await original(*args, **kwargs)
        calls.append(deepcopy(result))
        return result
    monkeypatch.setattr(service, 'roll_spell_attack', observe)
    url = f'/game/combat/{s.id}'
    response = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert response.status_code == 200, response.text
    prepared = response.json()
    assert prepared['spell_attack_required'] and prepared['attack_roll'] is None
    assert prepared['hit'] is None and prepared['is_crit'] is None and calls == []
    await db.refresh(combat)
    pending = get_turn_state(combat, caster.id)['pending_spell']
    assert pending['attack_roll_deferred'] and not pending.get('attack_roll')
    assert (await client.post(url+'/spell-roll', headers=headers, json=body)).json() == prepared
    return url, {'pending_spell_id': prepared['pending_spell_id']}, calls


@pytest.mark.parametrize('rays', [False, True])
@pytest.mark.parametrize('survives', [False, True])
async def test_attack_roll_follows_counter_and_replay_never_rerolls(client, db_session,
        counter_battle, combat_server_dice, monkeypatch, rays, survives):
    s, caster, combat, headers, _ = counter_battle
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch, rays=rays)
    combat_server_dice(d20=[15], damage=[4])
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    assert rolls == []
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots['2nd'] == (1 if rays else 2)
    assert get_turn_state(combat, caster.id)['action_used']
    answer = choice(caster, combat, await prompt(client, s, caster, headers),
        'counterspell' if survives else 'decline', **({'spell_slot_level': 4} if survives else {}))
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    assert len(rolls) == ((3 if rays else 1) if survives else 0)
    final = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert final.status_code == 200 and not final.json().get('pending_counterspell'), final.text
    assert (final.json()['damage'] > 0) == survives
    saved = deepcopy(rolls)
    assert (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json() == final.json()
    assert rolls == saved
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['hp_current'] == 100-final.json()['damage']


@pytest.mark.parametrize('benefit', ['distracting', 'feinting'])
@pytest.mark.parametrize('survives', [False, True])
async def test_attack_only_benefit_is_preserved_until_real_attack(client, db_session, counter_battle,
        combat_server_dice, monkeypatch, benefit, survives):
    from services.combat_distracting_service import apply_distracting, EFFECT as DISTRACTING
    from services.combat_feinting_service import EFFECT as FEINTING
    from services.combat_death_save_service import turn_token
    s, caster, combat, headers, _ = counter_battle
    if benefit == 'distracting':
        enemies = deepcopy(s.game_state['enemies'])
        apply_distracting(enemies[0], source_id='other-fighter', combat=combat)
        s.game_state = {**s.game_state, 'enemies': enemies}
    else:
        caster.condition_durations = {FEINTING: {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
            'target_id': 'target', 'maneuver': {'name': 'feinting', 'die': '1d8', 'spent': True}}}
    await db_session.commit()
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch)
    await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    async def remains():
        await db_session.refresh(s)
        await db_session.refresh(caster)
        return (DISTRACTING in s.game_state['enemies'][0].get('condition_durations', {})) if benefit == 'distracting' else FEINTING in caster.condition_durations
    assert await remains() and rolls == []
    combat_server_dice(d20=[15], damage=[4])
    answer = choice(caster, combat, await prompt(client, s, caster, headers),
        'counterspell' if survives else 'decline', **({'spell_slot_level': 4} if survives else {}))
    await react(client, s, headers, answer)
    assert await remains() is (not survives)
    if survives:
        assert len(rolls) == 1 and rolls[0]['advantage']
        assert any(benefit in reason for reason in rolls[0]['advantage_sources'])


@pytest.mark.parametrize('rays', [False, True])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_deferred_attack_fault_recovery_keeps_paid_cast(client, db_session, counter_battle,
        combat_server_dice, monkeypatch, rays, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import instant_counterspell_service as service
    s, caster, combat, headers, _ = counter_battle
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch, rays=rays)
    await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    answer = choice(caster, combat, await prompt(client, s, caster, headers), 'counterspell', spell_slot_level=4)
    resume, commit = service.continue_cast, AsyncSession.commit
    async def bad_effect(*args, **kwargs):
        await resume(*args, **kwargs)
        raise RuntimeError('deferred attack failure')
    async def bad_commit(db):
        if fault == 'after_commit': await commit(db)
        raise RuntimeError('deferred attack failure')
    combat_server_dice(d20=[15], damage=[4])
    with monkeypatch.context() as patch:
        if fault == 'effect': patch.setattr(service, 'continue_cast', bad_effect)
        else: patch.setattr(AsyncSession, 'commit', bad_commit)
        with pytest.raises(RuntimeError, match='deferred attack failure'):
            await client.post(url+'/reaction', headers=headers, json=answer)
    await db_session.rollback()
    for entity in (s, caster, combat): await db_session.refresh(entity)
    assert caster.spell_slots['2nd'] == (1 if rays else 2)
    assert caster.spell_slots['4th'] == (0 if fault == 'after_commit' else 1)
    assert (s.game_state['enemies'][0]['hp_current'] < 100) == (fault == 'after_commit')
    attempts = len(rolls)
    done = await react(client, s, headers, answer)
    assert len(rolls) == attempts + (0 if fault == 'after_commit' else 3 if rays else 1)
    saved = deepcopy(rolls)
    assert await react(client, s, headers, answer) == done
    root = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert root.status_code == 200 and root.json()['damage'] == done['damage'], root.text
    assert rolls == saved
    await db_session.refresh(s)
    assert s.game_state['enemies'][0]['hp_current'] == 100-done['damage']


@pytest.mark.parametrize('rays', [False, True])
async def test_legacy_saved_attack_is_not_replaced(client, db_session, counter_battle,
        combat_server_dice, monkeypatch, rays):
    from services.combat_turn_state_service import save_turn_state
    from services.combat_spell_prepare_service import roll_spell_attack
    from services.spell_service import spell_service
    s, caster, combat, headers, body = counter_battle
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch, rays=rays)
    state = get_turn_state(combat, caster.id)
    pending = deepcopy(state['pending_spell'])
    pending.pop('attack_roll_deferred')
    combat_server_dice(d20=[20], damage=[4])
    old = await roll_spell_attack(db_session, combat_obj=combat, session=s, caster=caster,
        caster_id=caster.id, spell=spell_service.get(body['spell_name']), target_id='target', enemies=s.game_state['enemies'])
    pending.update(attack_roll=old, hit=old['hit'], is_crit=old['is_crit'])
    state['pending_spell'] = pending
    save_turn_state(combat, caster.id, state)
    await db_session.commit()
    rolls.clear()
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert waiting.status_code == 200 and waiting.json()['pending_save'] and not rolls, waiting.text
    combat_server_dice(d20=[15], damage=[4])
    await react(client, s, headers, choice(caster, combat, await prompt(client, s, caster, headers), 'counterspell', spell_slot_level=4))
    final = (await client.post(url+'/spell-confirm', headers=headers, json=confirm)).json()
    actual = final['dice_detail']['rays'][0]['attack_roll'] if rays else final['dice_detail']['attack_roll']
    assert actual == old and len(rolls) == (2 if rays else 0)


@pytest.mark.parametrize('invalid', ['silenced', 'unlearned', 'slots_lost'])
async def test_cancelled_unpaid_proposal_does_not_roll_or_charge(client, db_session, counter_battle,
        monkeypatch, invalid):
    s, caster, combat, headers, _ = counter_battle
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch, rays=invalid == 'slots_lost')
    await db_session.refresh(caster)
    if invalid == 'silenced': caster.conditions = ['silenced']
    elif invalid == 'unlearned': caster.known_spells = caster.prepared_spells = []
    else: caster.spell_slots = {**caster.spell_slots, '2nd': 0}
    before = deepcopy(caster.spell_slots)
    await db_session.commit()
    result = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    if invalid == 'slots_lost': assert result.status_code == 400, result.text
    else: assert result.status_code == 200 and result.json()['cancelled'], result.text
    assert not rolls
    await db_session.refresh(caster)
    assert caster.spell_slots == before


@pytest.mark.parametrize('controller', ['human', 'ai', 'ai_never'])
async def test_control_handoff_does_not_reveal_or_repeat_deferred_attack(client, db_session,
        counter_battle, sample_user, combat_server_dice, monkeypatch, controller):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control, reconcile_control_change
    from services.instant_counterspell_service import windows
    s, caster, combat, headers, _ = counter_battle
    if controller == 'human':
        guest = User(id=str(uuid4()), username='deferred-controller', password_hash='unused')
        db_session.add(guest)
        await db_session.flush()
        s.is_multiplayer, s.host_user_id = True, sample_user.id
        host = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=caster.id,
            role='host', last_seen_at=datetime.utcnow())
        seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
        db_session.add_all([host, seat])
    url, confirm, rolls = await prepare(client, db_session, counter_battle, monkeypatch)
    combat_server_dice(d20=[15], damage=[4])
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=confirm)
    assert waiting.status_code == 200 and waiting.json()['pending_save'] and not rolls
    saved = await prompt(client, s, caster, headers)
    for entity in (s, caster, combat):
        await db_session.refresh(entity)
    if controller == 'human':
        set_character_control(s, caster, user_id=guest.id)
        host.character_id, seat.character_id = None, caster.id
        await db_session.commit()
        new_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        public = (await client.get(url, headers=headers)).json()
        assert saved['pending_reaction_id'] not in str(public) and 'instant_counter_windows' not in str(public)
        answer = choice(caster, combat, saved, 'counterspell', spell_slot_level=4)
        for endpoint, body in (('reaction', answer), ('spell-confirm', confirm)):
            assert (await client.post(url+'/'+endpoint, headers=headers, json=body)).status_code == 403
        assert not rolls
        done = await react(client, s, new_headers, answer)
        assert done['damage'] > 0
        assert await react(client, s, new_headers, answer) == done
        assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
        final = await client.post(url+'/spell-confirm', headers=new_headers, json=confirm)
        assert final.status_code == 200 and final.json()['damage'] == done['damage']
    else:
        if controller == 'ai_never':
            caster.class_resources = {**(caster.class_resources or {}), 'counterspell_policy': 'never'}
        set_character_control(s, caster, user_id=None)
        assert await reconcile_control_change(db_session, s)
        await db_session.commit()
    for entity in (s, caster, combat):
        await db_session.refresh(entity)
    assert len(rolls) == (0 if controller == 'ai_never' else 1)
    assert not windows(s) and not get_turn_state(combat, caster.id).get('pending_spell')
    assert get_turn_state(combat, caster.id)['action_used']
    assert caster.spell_slots['3rd'] == (1 if controller == 'ai' else 2)
    assert caster.spell_slots['4th'] == (0 if controller == 'human' else 1)
    assert s.game_state['enemies'][0]['hp_current'] == (100 if controller == 'ai_never' else 92)
