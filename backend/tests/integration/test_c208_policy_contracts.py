"""Independent D1 contracts through admitted commands and encounter setup.

Service-local timer cases belong to test_c208_ray_frost_world. These cases use
an actual paid attack, actual end/turn commands and a real six-second activity.
"""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import CombatState, SessionMember, User
from schemas.gameplay import WorldEntity
from services.character_roster import CharacterRoster
from services.combat_death_save_service import turn_token
from services.combat_turn_limits_service import calculate_entity_turn_limits
from services.game_combat_setup_service import init_combat
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import enter_combat_clock, world_tick
from services.ray_of_frost_service import CONDITION, sources
from services.stoneskin_presence_service import LEDGER
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


async def reload(db, *rows):
    for row in rows:
        await db.refresh(row)


async def frost_hit(db, client, battle, dice, *, untouched_exit=False, authored=False):
    session, caster, combat, headers, original = battle
    equip(caster)  # Existing real Mending supplies a later authoritative6sec action.
    caster.cantrips = [*caster.cantrips, '霜能射线']
    enemy = {**session.game_state['enemies'][0], 'speed': 30, 'immunities': ['cold']}
    if authored:
        enemy['source_monster_id'] = 'policy-original-npc'
        state = read_gameplay_state(session)
        state.world.entities['policy-original-npc'] = WorldEntity(
            id='policy-original-npc', name=enemy['name'], kind='npc', state={'hp_current':100})
        write_gameplay_state(session, state)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    if untouched_exit:
        # The caster acts last. A real end-turn wraps to an untouched new round
        # before that original caster's next start, rather than editing paid flags.
        combat.turn_order = list(reversed(combat.turn_order))
        combat.current_turn_index = 1
    enter_combat_clock(session, combat)
    await db.commit()
    dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}'
    rolled = await client.post(url+'/spell-roll', headers=headers, json={
        **original, 'spell_name':'霜能射线', 'spell_level':0,
        'expected_turn_token':turn_token(combat)})
    assert rolled.status_code == 200, rolled.text
    confirm_body = {'pending_spell_id':rolled.json()['pending_spell_id']}
    applied = await client.post(url+'/spell-confirm', headers=headers, json=confirm_body)
    assert applied.status_code == 200, applied.text
    await reload(db, session, caster, combat)
    saved_source = deepcopy(sources(session.game_state['enemies'][0])[0])
    assert (await calculate_entity_turn_limits(db, session, 'target'))[1] == 4
    assert session.game_state['enemies'][0]['hp_current'] == 100
    if untouched_exit:
        advanced = await client.post(url+'/end-turn', headers=headers, json={
            'combat_id':combat.id, 'expected_turn_token':turn_token(combat), 'request_id':str(uuid4())})
        assert advanced.status_code == 200, advanced.text
        await reload(db, session, caster, combat)
        assert combat.current_turn_index == 0 and combat.round_number == 2
        assert sources(session.game_state['enemies'][0])[0]['condition_instance_id'] == saved_source['condition_instance_id']
        assert not combat.turn_states['target'].get('action_used')
    return url, saved_source


async def close(client, session, combat, headers):
    body = {'combat_id':combat.id, 'request_id':str(uuid4())}
    response = await client.post(f'/game/combat/{session.id}/end', headers=headers, json=body)
    assert response.status_code == 200 and response.json()['combat_over'], response.text
    return body, response.json()


async def public_reads_do_not_advance(db, client, session, caster, headers, *, combat=False):
    def mechanics():
        # Session GET may synchronize multiplayer presence. That is not time,
        # effect or cost progression, and must not be mistaken for a rule write.
        state = {key:value for key,value in session.game_state.items() if key != 'multiplayer'}
        return deepcopy((state, caster.class_resources, caster.spell_slots,
                         caster.hp_current, session.combat_revision))
    before = mechanics()
    paths = [f'/game/sessions/{session.id}']
    if combat:
        paths.append(f'/game/combat/{session.id}')
    for path in paths:
        response = await client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        assert all(key not in response.text for key in ['ray_frost_clock', 'condition_instance_id', LEDGER])
    await reload(db, session, caster)
    assert before == mechanics()


@pytest.mark.parametrize('final_elapsed', [0, 1])
async def test_frost_http_exit_world_action_and_current_driver_replay(
        client, db_session, spell_battle, combat_server_dice, final_elapsed):
    session, caster, combat, headers, _ = spell_battle
    url, original_source = await frost_hit(db_session, client, spell_battle,
        combat_server_dice, untouched_exit=final_elapsed == 0)
    guest = User(id=str(uuid4()), username='policy-guest-'+uuid4().hex[:8], password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    session.game_state = {**session.game_state, 'multiplayer': {
        'game_started':True, 'current_speaker_user_id':caster.user_id}}
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
                      role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow()),
    ])
    await db_session.commit()
    guest_headers = {'Authorization':f'Bearer {create_token(guest.id, guest.username)}'}
    body = {'combat_id':combat.id, 'request_id':str(uuid4())}
    tick_before, slots = world_tick(session), deepcopy(caster.spell_slots)
    paid = deepcopy((session.game_state, combat.turn_states, session.combat_revision))
    denied = await client.post(url+'/end', headers=guest_headers, json=body)
    assert denied.status_code == 403, denied.text
    await reload(db_session, session, combat)
    assert paid == (session.game_state, combat.turn_states, session.combat_revision)
    ended = await client.post(url+'/end', headers=headers, json=body)
    assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
    await reload(db_session, session, caster)
    assert world_tick(session) == tick_before + final_elapsed
    remaining = sources(session.game_state['enemies'][0])
    if final_elapsed == 0:
        assert len(remaining) == 1
        row = remaining[0]
        assert row['condition_instance_id'] == original_source['condition_instance_id']
        assert row['caster_id'] == caster.id
        assert row['ray_frost_clock']['combat_id'] == combat.id
        assert row['ray_frost_clock']['world_expires_at_tick'] == tick_before + 1
    else:
        assert remaining == [] and CONDITION not in session.game_state['enemies'][0]['conditions']
    await public_reads_do_not_advance(db_session, client, session, caster, headers)
    saved = deepcopy((session.game_state, caster.spell_slots, session.combat_revision))
    assert (await client.post(url+'/end', headers=guest_headers, json=body)).status_code == 403
    replay = await client.post(url+'/end', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == ended.json(), replay.text
    await reload(db_session, session, caster)
    assert saved == (session.game_state, caster.spell_slots, session.combat_revision)
    # This goes through the public known-spell/target/cost/clock endpoint, not a
    # synthetic tick or direct helper invocation.
    request, first = await start_mending(client, session, caster, headers)
    await reload(db_session, session, caster)
    assert first['credited_rounds'] == 1
    assert world_tick(session) == tick_before + final_elapsed + 1
    assert sources(session.game_state['enemies'][0]) == []
    assert CONDITION not in session.game_state['enemies'][0]['conditions']
    assert caster.spell_slots == slots and session.game_state['enemies'][0]['hp_current'] == 100
    current = deepcopy((session.game_state, caster.class_resources, caster.spell_slots))
    duplicate = await client.post(f'/game/sessions/{session.id}/casting/start', headers=headers, json=request)
    assert duplicate.status_code == 200 and duplicate.json() == first, duplicate.text
    await reload(db_session, session, caster)
    assert current == (session.game_state, caster.class_resources, caster.spell_slots)


@pytest.mark.parametrize('reenter_original', [False, True], ids=['same_name_is_new', 'authored_original_returns'])
async def test_frost_paid_source_survives_encounter_replacement_without_deadline_reset(
        client, db_session, spell_battle, combat_server_dice, reenter_original):
    session, caster, combat, headers, _ = spell_battle
    _, original_source = await frost_hit(db_session, client, spell_battle,
        combat_server_dice, untouched_exit=True, authored=True)
    initial_tick = world_tick(session)
    await close(client, session, combat, headers)
    await reload(db_session, session, caster)
    source = deepcopy(sources(session.game_state['enemies'][0])[0])
    assert source['condition_instance_id'] == original_source['condition_instance_id']
    deadline = source['ray_frost_clock']['world_expires_at_tick']
    assert deadline == initial_tick + 1

    async def encounter(module=None):
        await init_combat(session=session, db=db_session, module=module,
            characters=await CharacterRoster(db_session, session).party(),
            initial_enemies=[{'name':'Target', 'hp':100, 'speed':30}])
        await db_session.commit()
        await reload(db_session, session, caster)
        return await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))

    new = await encounter()
    assert new.id != combat.id and world_tick(session) == initial_tick
    assert 'target' not in new.entity_positions  # Equal names do not identify the original NPC.
    retained = session.game_state[LEDGER]['target']['actor']
    assert sources(retained)[0] == source
    assert not sources(session.game_state['enemies'][0])
    await public_reads_do_not_advance(db_session, client, session, caster, headers, combat=True)
    if reenter_original:
        await close(client, session, new, headers)
        await reload(db_session, session, caster)
        module = SimpleNamespace(parsed_content={'monsters':[{
            'id':'policy-original-npc', 'name':'Target', 'hp':100, 'speed':30}]})
        new = await encounter(module)
        target = next(e for e in session.game_state['enemies'] if e['id'] == 'target')
        assert 'target' in new.entity_positions and sources(target)[0] == source
        assert (await calculate_entity_turn_limits(db_session, session, 'target'))[1] == 4
        assert new.turn_states['target']['movement_max'] == 4
        assert world_tick(session) == initial_tick
    await close(client, session, new, headers)
    await reload(db_session, session, caster)
    assert world_tick(session) == initial_tick  # An untouched replacement adds no six seconds.
    request, first = await start_mending(client, session, caster, headers)
    await reload(db_session, session, caster)
    assert first['credited_rounds'] == 1 and world_tick(session) == deadline
    assert all(not sources(e) for e in session.game_state['enemies'])
    if 'target' in (session.game_state.get(LEDGER) or {}):
        assert sources(session.game_state[LEDGER]['target']['actor']) == []
    assert 'target' not in (session.game_state.get(LEDGER) or {})
    await public_reads_do_not_advance(db_session, client, session, caster, headers)
    before = deepcopy(session.game_state)
    assert (await client.post(f'/game/sessions/{session.id}/casting/start', headers=headers, json=request)).json() == first
    await db_session.refresh(session)
    assert session.game_state == before
