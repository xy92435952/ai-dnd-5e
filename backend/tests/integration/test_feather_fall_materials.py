from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from models import Character, Session, User, SessionMember
from services.smoke_scenario_seed import seed_smoke_scenario
from services.exploration_reaction_service import maybe_create_feather_fall_prompt

pytestmark = pytest.mark.integration


@pytest.fixture
async def falling(db_session):
    seeded = await seed_smoke_scenario(db_session, slug='material-fall-'+str(uuid4()), variant='feather-fall')
    session = await db_session.get(Session, seeded.session_id)
    caster = await db_session.get(Character, seeded.companion_ids[0])
    target = await db_session.get(Character, seeded.character_id)
    pending = session.game_state['pending_exploration_reaction']
    headers = {'Authorization': f'Bearer {create_token(seeded.user_id, seeded.username)}'}
    body = {'reaction_type': 'feather_fall', 'character_id': caster.id, 'prompt_id': pending['id']}
    return session, caster, target, headers, f'/game/sessions/{session.id}', body


@pytest.mark.parametrize('cause', ['missing', 'silenced', 'full_hands', 'grapple'])
@pytest.mark.parametrize('recover', ['retry', 'decline'])
async def test_stale_fall_prompt_preserves_resources_then_allows_recovery(client, db_session, falling, cause, recover):
    session, caster, target, headers, url, body = falling
    hp, slots, equipment = target.hp_current, deepcopy(caster.spell_slots), deepcopy(caster.equipment)
    if cause == 'silenced':
        caster.conditions = ['silenced']
    elif cause == 'missing':
        caster.equipment = {**caster.equipment, 'gear': []}
    elif cause == 'full_hands':
        caster.feats = ['War Caster']
        caster.equipment = {'gear': ['Small Feather'], 'shield': {'name': 'Shield'},
            'weapons': [{'name': 'Sword', 'equipped': True}]}
    else:
        caster.equipment = {'gear': ['Small Feather'], 'shield': {'name': 'Shield'}}
        target.conditions = ['grappled']
        target.condition_durations = {'grappled': {'source_id': caster.id}}
    await db_session.commit()
    rejected = await client.post(url+'/exploration-reaction', headers=headers, json=body)
    assert rejected.status_code == 409 and '未消耗反应或法术位' in rejected.text, rejected.text
    for obj in (session, caster, target):
        await db_session.refresh(obj)
    assert caster.spell_slots == slots and target.hp_current == hp
    assert session.game_state['pending_exploration_reaction']['id'] == body['prompt_id']
    restored = await client.get(url, headers=headers)
    assert restored.status_code == 200 and restored.json()['game_state']['pending_exploration_reaction']['can_decline']
    if recover == 'retry':
        caster.equipment, caster.conditions = equipment, []
        target.conditions, target.condition_durations = [], {}
        await db_session.commit()
    else:
        body = {**body, 'reaction_type': 'decline'}
    response = await client.post(url+'/exploration-reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    for obj in (session, caster, target):
        await db_session.refresh(obj)
    assert caster.spell_slots['1st'] == (0 if recover == 'retry' else 1)
    assert target.hp_current == hp-(0 if recover == 'retry' else 6)
    assert 'pending_exploration_reaction' not in session.game_state
    caster.equipment = {'gear': []}
    await db_session.commit()
    assert (await client.post(url+'/exploration-reaction', headers=headers, json=body)).json() == response.json()


@pytest.mark.parametrize('after_commit', [False, True])
async def test_fall_material_and_response_fault_share_one_transaction(client, db_session, falling, monkeypatch, after_commit):
    import api.game_routes.exploration_reactions as endpoint
    session, caster, target, headers, url, body = falling
    original = endpoint.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await original(db, session, **kwargs)
        raise RuntimeError('feather material response lost')
    with monkeypatch.context() as patch:
        patch.setattr(endpoint, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='feather material response lost'):
            await client.post(url+'/exploration-reaction', headers=headers, json=body)
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 1-int(after_commit)
    if after_commit:
        caster.equipment = {'gear': []}
        await db_session.commit()
    response = await client.post(url+'/exploration-reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_effect']['material_cost']['consumed'] is False
    await db_session.refresh(caster)
    assert caster.spell_slots['1st'] == 0
    assert (await client.post(url+'/exploration-reaction', headers=headers, json=body)).json() == response.json()


async def test_fall_material_prompt_checks_grapple_hand_in_full_party(db_session, falling):
    session, caster, target, _, _, _ = falling
    original = deepcopy(session.game_state['pending_exploration_reaction'])
    session.game_state = {key: value for key, value in session.game_state.items() if key != 'pending_exploration_reaction'}
    caster.equipment = {'gear': ['Small Feather'], 'shield': {'name': 'Shield'}}
    target.conditions, target.condition_durations = ['grappled'], {'grappled': {'source_id': caster.id}}
    params = dict(session=session, target=target, characters=[caster, target],
        trap=original['trap'], resolution=original['trap_resolution'])
    assert maybe_create_feather_fall_prompt(**params) is None
    assert 'pending_exploration_reaction' not in session.game_state
    caster.equipment = {'gear': [{'name': 'Small Feather', 'held': True}]}
    assert maybe_create_feather_fall_prompt(**params)['type'] == 'feather_fall'


async def test_fall_material_replay_keeps_multiplayer_ownership(client, db_session, falling):
    from services.character_control_service import set_character_control
    session, caster, target, host, url, body = falling
    guest = User(username='fall-guest-'+str(uuid4()), password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id,
        character_id=target.id, role='host'), SessionMember(session_id=session.id,
        user_id=guest.id, character_id=caster.id, role='player')])
    set_character_control(session, caster, user_id=guest.id)
    session.game_state = {**session.game_state, 'pending_exploration_reaction': {
        **session.game_state['pending_exploration_reaction'], 'reactor_user_id': guest.id}}
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url+'/exploration-reaction', headers=host, json=body)).status_code == 403
    response = await client.post(url+'/exploration-reaction', headers=headers, json=body)
    assert response.status_code == 200, response.text
    caster.equipment = {'gear': []}
    await db_session.commit()
    public = (await client.get(url, headers=host)).json()['game_state']
    for row in public['trap_states'].values():
        assert 'material_cost' not in (row.get('last_trigger', {}).get('feather_fall') or {})
    assert (await client.post(url+'/exploration-reaction', headers=headers, json=body)).json() == response.json()
    assert (await client.post(url+'/exploration-reaction', headers=host, json=body)).status_code == 403


@pytest.mark.parametrize('full_hands', [False, True])
async def test_ai_takeover_rechecks_materials_before_accepting_fall(client, db_session, falling, full_hands):
    from services.character_control_service import set_character_control
    session, caster, target, headers, url, _ = falling
    set_character_control(session, caster, user_id=None)
    # Occupy one hand without inventing shield proficiency for this Wizard.
    caster.equipment = {'gear': ['Small Feather', {'name': 'Torch', 'held': True}]}
    if full_hands:
        target.conditions = ['grappled']
        target.condition_durations = {'grappled': {'source_id': caster.id}}
    hp = target.hp_current
    await db_session.commit()
    request = {'character_id': caster.id, 'request_id': str(uuid4())}
    response = await client.post(url+'/ai-takeover', headers=headers, json=request)
    assert response.status_code == 200, response.text
    await db_session.refresh(caster); await db_session.refresh(target)
    assert caster.spell_slots['1st'] == int(full_hands)
    assert target.hp_current == hp-(6 if full_hands else 0)
    assert (await client.post(url+'/ai-takeover', headers=headers, json=request)).json() == response.json()
