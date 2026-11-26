"""The unprotected member keeps its actual injury, CON and original receipts."""
from copy import deepcopy

import pytest
from sqlalchemy.orm.attributes import flag_modified

from tests.integration.test_feather_fall_group_166 import authored_group, snapshot, public_only  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401

pytestmark = pytest.mark.integration


async def test_group_save_feather_choice_and_unselected_concentration_resume_once(
        client, db_session, authored_group):
    from services.dnd_rules import calc_derived
    from services.gameplay_domain import read_gameplay_state
    session, caster, target, peer, headers, url, root, queues, rolls, dm = authored_group
    target.char_class, target.subclass, target.level = 'Fighter', 'Champion', 13
    target.derived = calc_derived('Fighter', 13, target.ability_scores, 'Champion')
    target.class_resources = {'indomitable_remaining': 2}
    target.concentration = 'Bless'
    queues[20].extend([1, 20])
    await db_session.commit()
    start = await client.post('/game/action', headers=headers, json=root)
    assert start.status_code == 200, start.text
    first = start.json()['exploration_reaction_prompt']
    assert first['type'] == 'indomitable'
    save_choice = {'prompt_id': first['id'], 'character_id': target.id, 'reaction_type': 'decline'}
    saved = await client.post(url+'/exploration-reaction', headers=headers, json=save_choice)
    assert saved.status_code == 200, saved.text
    prompt = saved.json()['exploration_reaction_prompt']
    assert prompt['type'] == 'feather_fall'
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id,
              'reaction_type': 'feather_fall', 'target_ids': [peer.id]}
    protected = await client.post(url+'/exploration-reaction', headers=headers, json=choice)
    assert protected.status_code == 200, protected.text
    concentration = protected.json()['exploration_reaction_prompt']
    assert concentration['type'] == 'indomitable' and concentration['save_kind'] == 'concentration'
    await snapshot(db_session, session, [caster, target, peer])
    assert target.hp_current == 24 and peer.hp_current == 30
    assert caster.spell_slots == {'1st': 1} and target.class_resources['indomitable_remaining'] == 2
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 0
    final_choice = {'prompt_id': concentration['id'], 'character_id': target.id, 'reaction_type': 'indomitable'}
    done = await client.post(url+'/exploration-reaction', headers=headers, json=final_choice)
    assert done.status_code == 200, done.text
    terminal = await snapshot(db_session, session, [caster, target, peer])
    assert target.hp_current == 24 and target.concentration == 'Bless'
    assert target.class_resources['indomitable_remaining'] == 1
    assert not done.json().get('exploration_reaction_prompt')
    for request in (save_choice, choice, final_choice):
        replay = await client.post(url+'/exploration-reaction', headers=headers, json=request)
        assert replay.status_code == 200, replay.text
        public_only(replay.json())
        assert not replay.json()['exploration_reaction_prompt']
        assert not replay.json()['pending_concentration'] and not replay.json()['pending_damage']
        rows = {row['target_id']: row for row in replay.json()['target_results']}
        assert rows[target.id]['target_state']['hp_current'] == 24
        assert replay.json()['caster_state']['hp_current'] == (24 if request['character_id'] == target.id else caster.hp_current)
    replay = await client.post('/game/action', headers=headers, json=root)
    assert replay.status_code == 200 and not replay.json()['exploration_reaction_prompt']
    assert await snapshot(db_session, session, [caster, target, peer]) == terminal
    assert not any(queues.values()) and len(rolls) == 8
    dm.assert_awaited_once()


async def test_group_original_parent_tamper_rejected_before_payment(client, db_session, authored_group):
    session, caster, target, peer, headers, url, root, queues, rolls, dm = authored_group
    start = await client.post('/game/action', headers=headers, json=root)
    assert start.status_code == 200, start.text
    prompt = start.json()['exploration_reaction_prompt']
    await db_session.refresh(session)
    state = deepcopy(session.game_state)
    identity = state['pending_exploration_reaction']['_feather_fall_group']
    state['_feather_fall_groups'][identity]['trap']['landing_z_ft'] = 10
    session.game_state = state
    flag_modified(session, 'game_state')
    await db_session.commit()
    before = await snapshot(db_session, session, [caster, target, peer])
    response = await client.post(url+'/exploration-reaction', headers=headers,
        json={'prompt_id': prompt['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall',
              'target_ids': [peer.id]})
    assert response.status_code == 409, response.text
    assert await snapshot(db_session, session, [caster, target, peer]) == before
    assert caster.spell_slots == {'1st': 2} and target.hp_current == peer.hp_current == 30


async def test_protected_group_reports_descent_without_inventing_landing_damage(
        client, db_session, authored_group):
    session, caster, target, peer, headers, url, root, queues, rolls, dm = authored_group
    start = await client.post('/game/action', headers=headers, json=root)
    assert start.status_code == 200, start.text
    prompt = start.json()['exploration_reaction_prompt']
    result = await client.post(url+'/exploration-reaction', headers=headers, json={
        'prompt_id': prompt['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall',
        'target_ids': [target.id, peer.id]})
    assert result.status_code == 200, result.text
    data = result.json()
    assert not any(row.get('kind') == 'damage' for row in data['dice_display'])
    assert len([row for row in data['dice_display'] if row.get('reaction_type') == 'feather_fall']) == 1
    assert not {'damage_before', 'damage_after', 'damage_prevented'} & data['reaction_effect'].keys()
    assert all(row['protected'] and row['status'] == 'descending' and row['current_z'] == 20
               for row in data['reaction_effect']['targets'])
    assert all('damage_roll' not in row and 'final_damage' not in row for row in data['target_results'])
