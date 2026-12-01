"""Explore with Cure Wounds through the original resource and touch target."""
from uuid import uuid4

import pytest

from models import Character
from schemas.gameplay import CreatureStatistics
from schemas.physical_damage import TouchPosition
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_artificer_initiate_disguise import create
from tests.integration.test_artificer_initiate_ready_cure_wounds import FEAT
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise_observers import npc
from tests.integration.test_exploration_illusion_interaction import observe
from tests.integration.test_exploration_narrative_cantrips import endpoint
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


async def prepare(client, db, two_observers, sample_module, sample_user, *, resource=SOURCE_ID, z=5, hp=8):
    feats = [FEAT]
    if resource == 'magic_initiate':
        feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Cleric', 'spell': 'Cure Wounds',
            'cantrips': ['Light', 'Guidance']}]
    made = await create(client, db, sample_module, sample_user, two_observers[3],
        slot_caster=resource in {SLOT_SOURCE, 'slot'}, feats=feats)
    assert made.status_code == 200, made.text
    caster = await db.get(Character, made.json()['id'])
    if resource in {SLOT_SOURCE, 'slot'}:
        caster.spell_slots = {'1st': 2, '2nd': 1}
    if resource in {'slot', 'magic_initiate'}:
        caster.ability_scores = {**caster.ability_scores, 'wis': 14}
    if resource == 'slot':
        caster.char_class = 'Cleric'
        caster.prepared_spells = ['Cure Wounds']
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    session, _, patient, owner, guest = await attach(db, two_observers, caster, sample_user)
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.positions[caster.id] = TouchPosition(x=4, y=5)
    scene.positions[patient.id] = TouchPosition(x=5, y=5, z=z)
    patient.hp_current = hp
    patient.derived = {**patient.derived, 'hp_max': 30}
    write_gameplay_state(session, state)
    await db.commit()
    return session, caster, patient, owner, guest


def command(view, caster, target, resource=SOURCE_ID, rank=1):
    return {'spell': 'cure-wounds', 'request_id': str(uuid4()), 'character_id': caster.id, 'target_id': target,
        'spell_level': rank, 'resource': resource, 'expected_world_tick': view['world_tick'],
        'expected_session_revision': view['session_revision']}


@pytest.mark.parametrize('resource,rank,modifier', [
    (SOURCE_ID, 1, 3), (SLOT_SOURCE, 2, 3), ('slot', 2, 2), ('magic_initiate', 1, 2),
])
async def test_exploration_cure_wounds_uses_only_the_chosen_source(client, db_session, two_observers, sample_module,
        sample_user, recorded_dice, resource, rank, modifier):
    session, caster, patient, owner, guest = await prepare(
        client, db_session, two_observers, sample_module, sample_user, resource=resource, hp=0)
    patient.death_saves, patient.conditions = {'successes': 1, 'failures': 1}, ['unconscious', 'prone']
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert (resource, rank) in {(slot['resource'], slot['level']) for slot in view['cure_wounds_slots']}
    assert patient.id in {row['id'] for row in view['cure_wounds_targets']}
    assert 'cure_wounds_slots' not in await observe(client, session, patient, guest)
    body = command(view, caster, patient.id, resource, rank)
    assert (await client.post(endpoint(session), headers=guest, json=body)).status_code == 403
    set_dice, rolls = recorded_dice
    natural = [4, 5] if rank == 2 else [4]
    set_dice(damage=natural)
    cast = await send(client, endpoint(session), owner, body)
    outcome = cast.json()
    assert outcome['status'] == 'resolved' and outcome['world_tick'] == view['world_tick'] + 1
    assert outcome['elapsed_seconds'] == 6 and outcome['healing']['restored_hp'] == sum(natural) + modifier
    assert outcome['healing']['dice']['spell_mod'] == modifier
    assert (await send(client, endpoint(session), owner, body)).content == cast.content
    assert (await client.post(endpoint(session), headers=owner, json={**body, 'target_id': caster.id})).status_code == 409
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert patient.hp_current == sum(natural) + modifier and not patient.death_saves and 'prone' in patient.conditions
    assert 'unconscious' not in patient.conditions
    assert caster.spell_slots == ({'1st': 2, '2nd': 0} if rank == 2 else {})
    if resource == 'magic_initiate':
        assert caster.class_resources['magic_initiate_spell_uses_remaining'] == 0
    else:
        assert caster.class_resources[RESOURCE_KEY] == int(resource != SOURCE_ID)
    assert rolls == [(8, point) for point in natural]


@pytest.mark.parametrize('invalid', ['height', 'plane', 'construct', 'source'])
async def test_invalid_exploration_heal_preserves_time_and_resources(client, db_session, two_observers, sample_module,
        sample_user, recorded_dice, invalid):
    session, caster, patient, owner, _ = await prepare(client, db_session, two_observers, sample_module, sample_user,
        z=6 if invalid == 'height' else 5)
    if invalid == 'plane':
        patient.class_resources = {**(patient.class_resources or {}), 'current_plane': 'ethereal'}
    if invalid == 'construct':
        patient.race = 'Construct'
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = command(view, caster, patient.id, SLOT_SOURCE if invalid == 'source' else SOURCE_ID)
    if invalid != 'source':
        assert patient.id not in {row['id'] for row in view['cure_wounds_targets']}
    rejected = await client.post(endpoint(session), headers=owner, json=body)
    assert rejected.status_code == 400, rejected.text
    await db_session.refresh(caster)
    await db_session.refresh(patient)
    assert caster.class_resources[RESOURCE_KEY] == 1 and patient.hp_current == 8 and not recorded_dice[1]
    assert (await observe(client, session, caster, owner))['world_tick'] == view['world_tick']


@pytest.mark.parametrize('answer', ['decline', 'counterspell', 'moved'])
async def test_exploration_cure_wounds_resumes_the_paid_touch(client, db_session, two_observers, sample_module,
        sample_user, recorded_dice, answer):
    session, caster, patient, owner, guest = await prepare(client, db_session, two_observers, sample_module, sample_user)
    patient.char_class, patient.level = 'Wizard', 5
    patient.known_spells = patient.prepared_spells = ['Counterspell']
    patient.spell_slots = {'3rd': 1}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = command(view, caster, patient.id)
    set_dice, rolls = recorded_dice
    set_dice(damage=[4])
    waiting = await send(client, endpoint(session), owner, body)
    assert waiting.json()['status'] == 'pending_counterspell' and waiting.json()['world_tick'] == view['world_tick']
    assert (await send(client, endpoint(session), owner, body)).content == waiting.content and not rolls
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.class_resources[RESOURCE_KEY] == 0
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.feats = []
    if answer == 'moved':
        state = read_gameplay_state(session)
        state.world.physical_scene.positions[patient.id] = TouchPosition(x=3, y=5)
        write_gameplay_state(session, state)
    await db_session.commit()
    route = f'/game/sessions/{session.id}'
    guest_state = (await client.get(route, headers=guest)).json()['game_state']
    prompt = guest_state['pending_exploration_reaction']
    assert prompt['spell_name'] == '治愈创伤' and 'healing_target' not in str(prompt)
    reaction = {'prompt_id': prompt['id'], 'character_id': patient.id,
        'reaction_type': 'counterspell' if answer == 'counterspell' else 'decline'}
    if answer == 'counterspell':
        reaction['spell_slot_level'] = 3
    settled = await send(client, route+'/exploration-reaction', guest, reaction)
    assert (await send(client, route+'/exploration-reaction', guest, reaction)).content == settled.content
    final = await send(client, endpoint(session), owner, body)
    assert final.json()['status'] == {'moved': 'interrupted', 'decline': 'resolved', 'counterspell': 'countered'}[answer]
    assert final.json()['world_tick'] == view['world_tick'] + 1
    assert (await send(client, endpoint(session), owner, body)).content == final.content
    await db_session.refresh(patient)
    await db_session.refresh(caster)
    assert patient.hp_current == (15 if answer == 'decline' else 8)
    assert caster.class_resources[RESOURCE_KEY] == 0
    assert rolls == ([(8, 4)] if answer == 'decline' else [])


async def test_exploration_heals_unique_world_bound_npc_and_hides_unseen_npc(client, db_session, two_observers,
        sample_module, sample_user, recorded_dice):
    session, caster, patient, owner, _ = await prepare(client, db_session, two_observers, sample_module, sample_user)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[patient.id] = TouchPosition(x=3, y=5)
    npc(state, 'guard', 5).name = '卫兵'
    npc(state, 'unseen', 4, z=5, hidden=True)
    write_gameplay_state(session, state)
    actors = [{'id': identity+'-actor', 'name': identity, 'source_monster_id': identity,
        'hp_current': 5, 'hp_max': 10, 'conditions': []} for identity in ('guard', 'unseen')]
    session.game_state = {**session.game_state, 'enemies': actors}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    ids = {row['id'] for row in view['cure_wounds_targets']}
    assert 'guard' in ids and 'unseen' not in ids
    set_dice, _ = recorded_dice
    set_dice(damage=[4])
    cast = await send(client, endpoint(session), owner, command(view, caster, 'guard'))
    assert cast.json()['healing']['restored_hp'] == 5
    await db_session.refresh(session)
    assert [actor['hp_current'] for actor in session.game_state['enemies']] == [10, 5]
    assert read_gameplay_state(session).world.entities['guard'].state['hp_current'] == 10


async def test_first_encounter_keeps_the_healed_authored_creature(client, db_session, two_observers,
        sample_module, sample_user, recorded_dice):
    from services.game_combat_setup_service import init_combat
    from services.stoneskin_presence_service import LEDGER

    session, caster, patient, owner, _ = await prepare(client, db_session, two_observers, sample_module, sample_user)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[patient.id] = TouchPosition(x=3, y=5)
    guard = npc(state, 'first-guard', 5)
    guard.statistics = CreatureStatistics(hp_current=3)
    guard.state['creature_type'] = 'humanoid'
    write_gameplay_state(session, state)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**(sample_module.parsed_content or {}),
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'gameplay_world': {'entities': {guard.id: guard.model_dump(mode='json')}},
        'monsters': [{'id': guard.id, 'name': guard.name, 'type': 'humanoid', 'hp': 11, 'ac': 12, 'actions': []}]}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert guard.id in {row['id'] for row in view['cure_wounds_targets']}
    set_dice, _ = recorded_dice
    set_dice(damage=[4], d20=[12])
    result = await send(client, endpoint(session), owner, command(view, caster, guard.id))
    assert result.json()['healing']['restored_hp'] == 7
    await db_session.refresh(session)
    retained, = session.game_state[LEDGER].values()
    assert retained['actor']['hp_current'] == 10 and retained['authored_only']
    assert read_gameplay_state(session).world.entities[guard.id].state['hp_current'] == 10
    await init_combat(session=session, initial_enemies=[{'monster_id': guard.id}],
        characters=[caster], module=sample_module, db=db_session)
    healed, = session.game_state['enemies']
    assert healed['id'] == retained['actor']['id'] and healed['hp_current'] == 10 and healed['hp_max'] == 11
    assert not session.game_state.get(LEDGER)
