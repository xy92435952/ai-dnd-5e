"""Original world return saves survive Absorb, control handoff and CON choices."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog, SessionMember, User
from services.banishment_continuation_service import LEDGER
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from services.exploration_reaction_service import pending_exploration_reaction
from services.long_casting_clock_service import world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_hazard_absorb_native_156 import dice_plan
from tests.integration.test_world_banishment_returns import prepare, command

pytestmark = pytest.mark.integration


async def snapshot(db, session, hero):
    await db.refresh(session)
    await db.refresh(hero)
    logs = list((await db.scalars(select(GameLog.id).where(GameLog.session_id == session.id)
                                 .order_by(GameLog.id))).all())
    return deepcopy((session.game_state, session.session_revision, hero.hp_current,
        hero.spell_slots, hero.class_resources, hero.conditions, hero.condition_durations,
        hero.concentration, logs))


async def test_world_original_save_absorb_and_concentration_follow_current_controller(
    client, db_session, fighter_battle, monkeypatch,
):
    session, hero, _, headers = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle, saving=True, concentrate=True)
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Eldritch Knight', 13
    hero.derived = calc_derived('Fighter', 13, hero.ability_scores, 'Eldritch Knight')
    hero.equipment, hero.known_spells, hero.prepared_spells = {}, ['Absorb Elements'], []
    hero.spell_slots = {'1st': 2, '3rd': 1}
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 2}
    ledger = deepcopy(session.game_state[LEDGER])
    for cell in ledger['casts'][key]['arena']['grid_data'].values():
        cell['damage_dice'] = '2d6'
    session.game_state = {**session.game_state, LEDGER: ledger}
    guest = User(id=str(uuid4()), username='world-absorb-controller', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player'),
    ])
    await db_session.commit()
    hp = hero.hp_current
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    queues, calls = dice_plan(monkeypatch, d20=[1, 1, 1, 20], damage=[6, 6])
    base = f'/game/sessions/{session.id}'
    body = command(hero, identity)
    first = await client.post(base + '/banishment-returns', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['status'] == 'awaiting_choice', first.text
    await snapshot(db_session, session, hero)
    initial = pending_exploration_reaction(session)
    assert initial['save_kind'] == 'world_banishment_hazard' and hero.hp_current == hp
    save_choice = {'prompt_id': initial['id'], 'character_id': hero.id, 'reaction_type': 'indomitable'}
    after_save = await client.post(base + '/exploration-reaction', headers=headers, json=save_choice)
    assert after_save.status_code == 200, after_save.text
    offered = after_save.json()['exploration_reaction_prompt']
    assert offered and offered['type'] == 'absorb_elements', after_save.text
    assert [row['spell_slot_level'] for row in offered['options']] == [1, 3]
    await snapshot(db_session, session, hero)
    assert hero.hp_current == hp and hero.class_resources['indomitable_remaining'] == 1
    assert len(calls) == 4  # Two original fire dice and original/repeated DEX.
    before = await snapshot(db_session, session, hero)
    assert (await client.post(base + '/exploration-reaction', headers=headers, json=save_choice)).json() == after_save.json()
    assert await snapshot(db_session, session, hero) == before

    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    payment = {'prompt_id': offered['id'], 'character_id': hero.id,
               'reaction_type': 'absorb_elements', 'spell_slot_level': 3}
    assert (await client.post(base + '/exploration-reaction', headers=headers, json=payment)).status_code == 403
    paid = await client.post(base + '/exploration-reaction', headers=guest_headers, json=payment)
    assert paid.status_code == 200, paid.text
    concentration = paid.json()['exploration_reaction_prompt']
    assert concentration['save_kind'] == 'concentration' and concentration['damage_applied'] == 6
    assert concentration['save_result']['dc'] == 10
    await snapshot(db_session, session, hero)
    assert hero.hp_current == hp - 6 and hero.spell_slots == {'1st': 2, '3rd': 0}
    assert hero.class_resources['absorb_elements']['damage_dice'] == '3d6'
    earlier = await client.post(base + '/exploration-reaction', headers=guest_headers, json=save_choice)
    assert earlier.status_code == 200 and earlier.json()['exploration_reaction_prompt']['id'] == concentration['id'], earlier.text
    con_choice = {'prompt_id': concentration['id'], 'character_id': hero.id, 'reaction_type': 'indomitable'}
    final = await client.post(base + '/exploration-reaction', headers=guest_headers, json=con_choice)
    assert final.status_code == 200 and final.json()['exploration_reaction_prompt'] is None, final.text
    await snapshot(db_session, session, hero)
    assert hero.hp_current == hp - 6 and hero.concentration == 'Bless'
    assert hero.class_resources['indomitable_remaining'] == 0
    assert world_tick(session) == 0 and len(calls) == 6 and all(not values for values in queues.values())
    before = await snapshot(db_session, session, hero)
    for original in (save_choice, payment, con_choice):
        replay = await client.post(base + '/exploration-reaction', headers=guest_headers, json=original)
        again = await client.post(base + '/exploration-reaction', headers=guest_headers, json=original)
        assert replay.status_code == again.status_code == 200, (replay.text, again.text)
        assert replay.json() == again.json() and replay.json()['exploration_reaction_prompt'] is None
        assert replay.json()['target_state']['hp_current'] == hp - 6
        assert '_world_banishment_return' not in replay.text and '_concentration_check' not in replay.text
        assert (await client.post(base + '/exploration-reaction', headers=headers, json=original)).status_code == 403
    root = await client.post(base + '/banishment-returns', headers=guest_headers, json=body)
    assert root.status_code == 200 and root.json()['status'] == 'completed' and root.json()['damage'] == 6
    assert await snapshot(db_session, session, hero) == before
