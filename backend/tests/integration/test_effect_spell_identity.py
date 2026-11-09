from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException

from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_spell_effect_service import _apply_condition_to_enemy
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.unit.test_effect_spell_identity import rename
from services.spell_reference_service import SpellReferenceIndex

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('hero_last', [False, True])
async def test_removing_only_one_enemy_source_persists_and_emits_current_state(db_session, fighter_battle, hero_last):
    session, hero, _, _ = fighter_battle
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    for caster in (['remaining-caster', hero.id] if hero_last else [hero.id, 'remaining-caster']):
        _apply_condition_to_enemy(target, 'restrained', 17 if caster == 'remaining-caster' else 10, caster_id=caster, spell_name='Web',
            spell_level=2, is_concentration=True)
    session.game_state = state
    await db_session.commit()
    updates = await clear_concentration_effects_for_caster(db_session, session, hero.id,
        spell_name='Web', characters=[hero])
    await db_session.commit()
    await db_session.refresh(session)
    target = session.game_state['enemies'][0]
    assert [r['caster_id'] for r in target['condition_sources']['restrained']] == ['remaining-caster']
    assert target['conditions'] == ['restrained']
    assert target['condition_durations']['restrained']['source_id'] == 'remaining-caster'
    assert target['condition_durations']['restrained']['duration_rounds'] == 17
    assert updates and updates[0]['conditions'] == ['restrained'] and updates[0]['removed_conditions'] == []


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('fault', [None, 'before', 'after'])
async def test_dispel_aliases_after_reload_and_fault_keep_two_original_instances(client, db_session,
        fighter_battle, monkeypatch, legacy, fault):
    from tests.integration.test_dispel_magic import setup
    from api.combat import spell_rolls
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    target.update(conditions=[], condition_durations={}, condition_sources={})
    local = SpellReferenceIndex().canonical('Blindness/Deafness')
    # Two saved nonconcentration casts share spell identity, not cast identity.
    for condition, name in [('blinded', local), ('deafened', 'Blindness/Deafness')]:
        _apply_condition_to_enemy(target, condition, 10, caster_id='original-caster', spell_name=name,
            spell_level=5, is_concentration=False)
        if legacy:
            target['condition_sources'][condition][0].pop('spell_identity', None)
            target['condition_durations'][condition].pop('spell_identity', None)
    instances = [row['condition_instance_id'] for rows in target['condition_sources'].values() for row in rows]
    assert len(instances) == len(set(instances)) == 2
    other = {**deepcopy(target), 'id': 'untargeted'}
    state['enemies'].append(other)
    session.game_state = state
    await db_session.commit()
    rename(monkeypatch, 'Blindness/Deafness', '重载后目盲')
    proposal = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    command = {'pending_spell_id': proposal.json()['pending_spell_id']}
    commit = spell_rolls.commit_revisioned
    if fault:
        async def lost(db, session, **kwargs):
            if fault == 'after':
                await commit(db, session, **kwargs)
            else:
                await db.rollback()
            raise HTTPException(503, 'Synthetic effect response loss')
        monkeypatch.setattr(spell_rolls, 'commit_revisioned', lost)
        failed = await client.post(url + '/spell-confirm', headers=headers, json=command)
        assert failed.status_code == 503
        monkeypatch.setattr(spell_rolls, 'commit_revisioned', commit)
    result = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200, result.text
    count = roller.call_count
    assert count == (4 if fault == 'before' else 2)
    repeated = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert repeated.json() == result.json() and roller.call_count == count
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['3rd'] == 2
    assert session.game_state['enemies'][0]['conditions'] == []
    assert session.game_state['enemies'][1] == other


async def test_corrupt_effect_identity_rejects_without_spending(client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_dispel_magic import setup
    session, hero, combat, headers = fighter_battle
    url, body, roller = await setup(db_session, fighter_battle, monkeypatch)
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    target.update(conditions=[], condition_durations={}, condition_sources={})
    _apply_condition_to_enemy(target, 'restrained', 10, caster_id='original', spell_name='Web', spell_level=2)
    target['condition_sources']['restrained'][0]['spell_identity'] = {'version': 1, 'spell_id': '5e_2014:spell:shield'}
    session.game_state = state
    await db_session.commit()
    result = await client.post(url + '/spell', headers=headers, json=body)
    assert result.status_code == 409
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.spell_slots['3rd'] == 3 and not roller.called
    assert not combat.turn_states.get(hero.id, {}).get('action_used')
    assert session.game_state['enemies'][0] == target


@pytest.mark.parametrize('renamed', [False, True])
async def test_banishment_survives_catalog_removal_then_ends_and_replays(client, db_session,
        fighter_battle, monkeypatch, combat_server_dice, renamed):
    from tests.integration.test_banishment_cast import setup
    from services.combat_banishment_service import advance_banishments, LEDGER_KEY
    from services.spell_service import SPELL_REGISTRY
    session, hero, combat, headers = fighter_battle
    url, body = await setup(db_session, fighter_battle, monkeypatch)
    local = SpellReferenceIndex().canonical('Banishment')
    if renamed:
        rename(monkeypatch, 'Banishment', '旧译异界驱离')
        local = '旧译异界驱离'
    combat_server_dice(d20=[2])
    cast = await client.post(url + '/spell', headers=headers, json=body)
    assert cast.status_code == 200, cast.text
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.concentration == local and hero.class_resources['_concentration_instance']['spell_identity']['spell_id'] == '5e_2014:spell:banishment'
    if not renamed:
        resources = deepcopy(hero.class_resources)
        resources['_concentration_instance'].pop('spell_identity')
        hero.class_resources = resources
        await db_session.commit()
    monkeypatch.delitem(SPELL_REGISTRY, local)
    assert await advance_banishments(db_session, session=session, combat=combat) == []
    await db_session.commit()
    before = deepcopy(combat.grid_data)
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200
    await db_session.refresh(combat)
    assert combat.grid_data == before and 'target' not in combat.entity_positions
    command = {'character_id': hero.id, 'combat_id': combat.id, 'request_id': str(uuid4())}
    ended = await client.post(url + '/concentration/end', headers=headers, json=command)
    assert ended.status_code == 200, ended.text
    assert (await client.post(url + '/concentration/end', headers=headers, json=command)).json() == ended.json()
    for obj in (session, hero, combat):
        await db_session.refresh(obj)
    assert hero.concentration is None and hero.spell_slots['4th'] == 1
    assert 'target' in combat.entity_positions and 'incapacitated' not in session.game_state['enemies'][0].get('conditions', [])
    assert all(r['status'] == 'returned' for c in combat.grid_data[LEDGER_KEY]['casts'].values() for r in c['targets'].values())


async def test_changed_controller_ends_only_owned_legacy_effect_and_can_recover_receipt(client, db_session,
        fighter_battle, monkeypatch):
    from models import SessionMember
    from services.character_control_service import set_character_control
    from tests.integration.test_access_boundaries import _register, _h
    session, hero, combat, owner_headers = fighter_battle
    guest = await _register(client, 'effect-controller')
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest['user_id'], role='player')])
    set_character_control(session, hero, user_id=guest['user_id'])
    hero.concentration = '5e_2014:spell:web'
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    for caster in [hero.id, 'other-caster']:
        _apply_condition_to_enemy(target, 'restrained', 10, caster_id=caster,
            spell_name=SpellReferenceIndex().canonical('Web'), spell_level=2, is_concentration=True)
    for record in target['condition_sources']['restrained']:
        record.pop('spell_identity', None)
    target['condition_durations']['restrained'].pop('spell_identity', None)
    session.game_state = state
    await db_session.commit()
    rename(monkeypatch, 'Web', '换译蛛网')
    url = f'/game/combat/{session.id}/concentration/end'
    body = {'character_id': hero.id, 'combat_id': combat.id, 'request_id': str(uuid4())}
    assert (await client.post(url, headers=owner_headers, json=body)).status_code == 403
    completed = await client.post(url, headers=_h(guest['token']), json=body)
    assert completed.status_code == 200, completed.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.concentration is None
    assert [s['caster_id'] for s in session.game_state['enemies'][0]['condition_sources']['restrained']] == ['other-caster']
    set_character_control(session, hero, user_id=hero.user_id)
    hero.concentration = 'new later concentration'
    await db_session.commit()
    assert (await client.post(url, headers=_h(guest['token']), json=body)).status_code == 403
    replay = await client.post(url, headers=owner_headers, json=body)
    assert replay.status_code == 200 and replay.json() == completed.json(), replay.text
    await db_session.refresh(hero)
    assert hero.concentration == 'new later concentration'
