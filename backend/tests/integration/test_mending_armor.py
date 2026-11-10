"""Armor eligibility through public casting/equipment commands and receipts."""
from copy import deepcopy
from uuid import uuid4
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_long_casting_player import player_cast, view, body, post, start  # noqa: F401
from tests.integration.test_mending_executor import broken, world_tick
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def add_armor(c, name='Plate', equipped=True):
    c.equipment = {**c.equipment, 'armor': [{'name': name, 'equipped': equipped}]}


@pytest.mark.parametrize('kind', ['light', 'medium', 'heavy', 'shield', 'legacy_shield', 'archdruid', 'subtle'])
async def test_preview_and_forged_start_reject_without_spending_or_replacing_concentration(client, db_session, player_cast, kind):
    s, c, h = player_cast
    option = None
    if kind in ('shield', 'legacy_shield'):
        c.equipment = {**c.equipment, 'shield': {'name': 'Shield', **({'equipped': True} if kind == 'shield' else {})}}
    else:
        add_armor(c, {'light': 'Leather', 'medium': 'Hide'}.get(kind, 'Plate'))
    if kind == 'archdruid': c.char_class, c.level = 'Druid', 20
    if kind == 'subtle':
        from tests.integration.test_mending_metamagic import sorcerer
        sorcerer(c); option = 'subtle'
    c.concentration = 'Bless'
    await db_session.commit()
    before = deepcopy((c.equipment, c.class_resources, c.spell_slots, c.concentration, s.game_state))
    state = await view(client, s, c, h, '?metamagic=subtle' if option else '')
    assert '熟练' in state['start_disabled_reason']
    req = body(c, state, spell_name='Mending', target={'item_id': 'key-1', 'break_id': 'split'}, metamagic=option)
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert response.status_code == 400, response.text
    for row in (s, c): await db_session.refresh(row)
    assert (c.equipment, c.class_resources, c.spell_slots, c.concentration, s.game_state) == before


@pytest.mark.parametrize('cls,sub,race,armor,shield', [
    ('Cleric', 'Life', 'Human', 'Plate', True), ('Bard', 'Valor', 'Human', 'Half Plate', True),
    ('Cleric', 'War', 'Human', 'Plate', True),
    ('Wizard', None, 'Mountain Dwarf', 'Half Plate', False), ('Wizard', None, 'Human', None, False),
    ('Warlock', 'Hexblade', 'Human', 'Half Plate', True),
    ('Cleric', 'Nature', 'Human', 'Plate', True),
    ('Cleric', 'Tempest', 'Human', 'Plate', True),
    ('Bard', 'Swords', 'Human', 'Breastplate', False),
])
async def test_qualified_and_stowed_equipment_complete_ten_rounds_then_replay_unqualified(client, db_session, player_cast, cls, sub, race, armor, shield):
    s, c, h = player_cast
    c.char_class, c.subclass, c.race = cls, sub, race
    if cls == 'Warlock':
        c.cantrips = []
        c.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
                    'cantrips': ['Mending', 'Fire Bolt'], 'spell': 'Shield'}]
    add_armor(c, armor or 'Plate', equipped=bool(armor))
    c.equipment = {**c.equipment, 'shield': {'name': 'Shield', 'equipped': shield}}
    await db_session.commit()
    original, first = await start(client, s, c, h)
    for _ in range(9):
        result = await post(client, s, h, 'continue', body(c, await view(client, s, c, h), casting_id=first['casting_id']))
    assert result['phase'] == 'completed'
    for row in (s, c): await db_session.refresh(row)
    assert world_tick(s) == 10 and broken(c)[0]['repaired'] and not broken(c)[1]['repaired']
    assert c.spell_slots == {'1st': 4, '2nd': 2} and c.equipment['gear'][0]['quantity'] == 2
    c.char_class, c.race = 'Wizard', 'Human'; add_armor(c)
    await db_session.commit()
    assert (await post(client, s, h, 'start', original))['phase'] == 'completed'
    await db_session.refresh(s); assert world_tick(s) == 10


async def equip_request(client, s, c, h, equip, payload=None):
    state = await view(client, s, c, h)
    payload = payload or {'request_id': str(uuid4()), 'expected_session_revision': state['session_revision'],
                         'item_name': 'Plate', 'item_category': 'armor', 'equip': equip}
    response = await client.patch(f'/characters/{c.id}/equipment', headers=h, json=payload)
    assert response.status_code == 200, response.text
    return payload, response.json()


@pytest.mark.parametrize('fault', [None, 'before', 'after'])
async def test_equipment_command_interrupts_atomically_and_old_replay_does_not_cancel_new_cast(client, db_session, player_cast, monkeypatch, fault):
    from tests.integration.test_mending_metamagic import sorcerer
    s, c, h = player_cast; sorcerer(c, points=2); add_armor(c, equipped=False)
    await db_session.commit()
    state = await view(client, s, c, h, '?metamagic=subtle')
    original = body(c, state, spell_name='Mending', target={'item_id': 'key-1', 'break_id': 'split'}, metamagic='subtle')
    first = await post(client, s, h, 'start', original)
    state = await view(client, s, c, h)
    req = {'request_id': str(uuid4()), 'expected_session_revision': state['session_revision'],
           'item_name': 'Plate', 'item_category': 'armor', 'equip': True}
    if fault:
        original_commit = AsyncSession.commit
        fail = True
        async def faulty(db):
            nonlocal fail
            if fail and db.info.get('character_mutation_deferred_commit'):
                fail = False
                if fault == 'after': await original_commit(db)
                raise RuntimeError('armor boundary fault')
            return await original_commit(db)
        monkeypatch.setattr(AsyncSession, 'commit', faulty)
        with pytest.raises(RuntimeError, match='armor boundary fault'):
            await equip_request(client, s, c, h, True, req)
        for row in (s, c): await db_session.refresh(row)
        assert c.equipment['armor'][0]['equipped'] is (fault == 'after')
        assert bool(c.concentration) is (fault == 'before')
    _, equipped = await equip_request(client, s, c, h, True, req)
    for row in (s, c): await db_session.refresh(row)
    assert world_tick(s) == 1 and c.class_resources['sorcery_points'] == 1 and not c.concentration
    row = read_gameplay_state(s).adjudication.long_castings[first['casting_id']]
    assert row.phase == 'interrupted' and row.interruption_reason == 'armor_proficiency_lost'
    assert not broken(c)[0].get('repaired')
    await equip_request(client, s, c, h, False)
    assert (await post(client, s, h, 'start', original))['phase'] == 'interrupted'
    _, second = await start(client, s, c, h)
    assert (await equip_request(client, s, c, h, True, req))[1] == equipped
    for row in (s, c): await db_session.refresh(row)
    assert not c.equipment['armor'][0]['equipped'] and c.concentration
    assert read_gameplay_state(s).adjudication.long_castings[second['casting_id']].phase == 'casting'
    assert world_tick(s) == 2 and c.class_resources['sorcery_points'] == 1


async def test_legacy_invalid_cast_preview_is_read_only_and_explicit_end_costs_no_time(client, db_session, player_cast):
    s, c, h = player_cast
    original, first = await start(client, s, c, h)
    await db_session.refresh(c); add_armor(c); await db_session.commit()
    await db_session.refresh(s)
    before = deepcopy(s.game_state)
    state = await view(client, s, c, h)
    assert state['casting']['interruption_reason'] == 'armor_proficiency_lost'
    assert state['continue_disabled_reason'] is None
    await db_session.refresh(s); assert s.game_state == before
    req = body(c, state, casting_id=first['casting_id'])
    result = await post(client, s, h, 'continue', req)
    assert result['phase'] == 'interrupted' and result['credited_rounds'] == 1
    assert (await post(client, s, h, 'continue', req)) == result
    assert (await post(client, s, h, 'start', original))['phase'] == 'interrupted'
    for row in (s, c): await db_session.refresh(row)
    assert world_tick(s) == 1 and not c.concentration and not broken(c)[0].get('repaired')


@pytest.mark.parametrize('qualified', [False, True])
async def test_ai_continuation_rechecks_current_armor_and_human_recovers_same_cast(client, db_session, fighter_battle, monkeypatch, qualified):
    from tests.integration.test_ai_long_casting import setup, round_two, ai
    from tests.integration.test_long_casting_handoff import reload, control
    from services.combat_turn_state_service import get_turn_state
    s, c, combat, h, original, first, decision = await setup(client, db_session, fighter_battle, monkeypatch)
    await round_two(client, db_session, s, combat, h)
    await reload(db_session, c, combat)
    # Legacy/cross-entry changed equipment, not an illegal public combat equip.
    add_armor(c, 'Hide')
    # Keep the original Wizard learning source; changing class is now a
    # separate loss of casting eligibility even when the new armor is legal.
    if qualified: c.race = 'Mountain Dwarf'
    await db_session.commit()
    req, result = await ai(client, db_session, s, combat, h)
    assert result['spell_result']['phase'] == ('casting' if qualified else 'interrupted')
    assert result['spell_result']['credited_rounds'] == (2 if qualified else 1)
    assert (await ai(client, db_session, s, combat, h, req))[1] == result
    await reload(db_session, s, c, combat)
    assert decision.await_count == 1 and not broken(c)[0].get('repaired')
    assert c.spell_slots == {'1st': 4, '2nd': 2}
    if not qualified: assert not get_turn_state(combat, c.id).get('long_spell_cast')
    await control(client, s, c, h, 'human')
    assert (await post(client, s, h, 'start', original))['phase'] == result['spell_result']['phase']
