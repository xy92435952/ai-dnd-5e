"""War Domain's verified armor grant reaches paid commands and safe replays."""
from copy import deepcopy
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def cleric(db, fixture):
    session, caster, combat, headers, body = fixture
    caster.char_class, caster.subclass, caster.level = 'Cleric', 'War', 1
    caster.derived = calc_derived('Cleric', 1, caster.ability_scores, 'War')
    caster.known_spells = caster.prepared_spells = ['祝福']
    caster.equipment = {'armor': [{'name': 'Plate', 'equipped': True}], 'gear': ['Component Pouch']}
    body.update(spell_name='祝福', target_ids=[caster.id])
    await db.commit()
    return f'/game/combat/{session.id}', body


@pytest.mark.parametrize('route', ['spell', 'spell-roll', 'ready-action'])
async def test_plate_wearing_war_cleric_casts_once_and_replays_after_losing_grant(
        client, db_session, spell_battle, route):
    session, caster, combat, headers, _ = spell_battle
    url, body = await cleric(db_session, spell_battle)
    before = deepcopy((caster.equipment, session.game_state, combat.turn_states))
    public = await client.get(url, headers=headers)
    actor = public.json()['entities'][caster.id]
    assert actor['spell_casting_block_reason'] is None
    assert 'equipment' not in actor
    for entity in (caster, session, combat): await db_session.refresh(entity)
    assert before == (caster.equipment, session.game_state, combat.turn_states)
    if route == 'ready-action':
        body.update(entity_id=caster.id, action_type='spell', target_id=caster.id, trigger='target_moves')
    first = await client.post(url+'/'+route, headers=headers, json=body)
    assert first.status_code == 200, first.text
    if route == 'spell-roll':
        await db_session.refresh(caster)
        assert caster.spell_slots['1st'] == 3
        route, body = 'spell-confirm', {'pending_spell_id': first.json()['pending_spell_id']}
        first = await client.post(url+'/'+route, headers=headers, json=body)
        assert first.status_code == 200, first.text
    for entity in (caster, session, combat): await db_session.refresh(entity)
    assert caster.spell_slots['1st'] == 2
    assert caster.concentration == ('准备法术: 祝福' if route == 'ready-action' else '祝福')
    assert bool(combat.turn_states[caster.id].get('ready_action')) is (route == 'ready-action')
    assert ('blessed' in caster.conditions) is (route != 'ready-action')
    # Simulate a later source change: old paid receipts still recover; fresh
    # eligibility becomes false without erasing the already-cast concentration.
    caster.subclass = 'Light'
    await db_session.commit()
    saved = deepcopy((caster.spell_slots, caster.class_resources, caster.concentration,
                      caster.conditions, session.game_state, combat.turn_states))
    replay = await client.post(url+'/'+route, headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    public = await client.get(url, headers=headers)
    assert '没有重甲熟练' in public.json()['entities'][caster.id]['spell_casting_block_reason']
    for entity in (caster, session, combat): await db_session.refresh(entity)
    assert saved == (caster.spell_slots, caster.class_resources, caster.concentration,
                     caster.conditions, session.game_state, combat.turn_states)


@pytest.mark.parametrize('after', [False, True])
async def test_war_cleric_confirmation_fault_recovers_original_payment(
        client, db_session, spell_battle, monkeypatch, after):
    session, caster, combat, headers, _ = spell_battle
    url, body = await cleric(db_session, spell_battle)
    proposal = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    request = {'pending_spell_id': proposal.json()['pending_spell_id']}
    commit = AsyncSession.commit
    async def fail(db):
        if after: await commit(db)
        raise RuntimeError('war armor confirmation fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    with pytest.raises(RuntimeError, match='war armor confirmation fault'):
        await client.post(url+'/spell-confirm', headers=headers, json=request)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == (2 if after else 3)
    assert ('blessed' in caster.conditions) is after
    recovered = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert recovered.status_code == 200, recovered.text
    assert (await client.post(url+'/spell-confirm', headers=headers, json=request)).json() == recovered.json()
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 2 and caster.conditions == ['blessed']
