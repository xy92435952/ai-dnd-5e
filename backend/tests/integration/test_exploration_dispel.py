"""Dispel a positioned creature through the public exploration spell command."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.narrative_cantrip import DisguiseAppearance
from schemas.physical_damage import TouchPosition
from services.combat_spell_effect_service import _apply_condition_to_enemy
from services.dnd_rules import calc_derived
from services.exploration_disguise_service import record_disguise
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import apparent, cast_command, enable, submit
from tests.integration.test_exploration_disguise_observers import npc
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401


pytestmark = pytest.mark.integration
HAT = '一顶绣着星纹的紫帽'


def appearance():
    return {'height_inches': 0, 'build': 'same', 'outfit': 'ordinary', 'illusory_accessories': [HAT]}


def request(view, caster, target_id, *, level=3):
    return {'character_id': caster.id, 'request_id': str(uuid4()), 'spell': 'dispel-magic',
        'expected_world_tick': view['world_tick'], 'expected_session_revision': view['session_revision'],
        'spell_level': level, 'target_id': target_id}


async def prepare(client, db, party, level, *, counter=False):
    session, target, caster, host, guest = party
    await enable(db, target)
    target.spell_slots = {**target.spell_slots, '5th': 1}
    await db.commit()
    cast = cast_command(await observe(client, session, target, host), target,
        spell_level=level, appearance=appearance())
    await submit(client, session, host, cast)
    caster.char_class, caster.level = 'Wizard', 9
    caster.ability_scores = {**caster.ability_scores, 'int': 18}
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = ['Dispel Magic']
    caster.spell_slots = {'3rd': 1, '5th': 1}
    if counter:
        target.char_class, target.level = 'Wizard', 9
        target.derived = calc_derived('Wizard', target.level, target.ability_scores)
        target.known_spells = target.prepared_spells = ['Disguise Self', 'Counterspell']
        target.spell_slots = {**target.spell_slots, '3rd': 1}
    await db.commit()


@pytest.mark.parametrize('effect_level,dispel_level,face,ended', [
    (1, 3, None, True), (5, 3, 11, True), (5, 3, 10, False), (5, 5, None, True),
])
async def test_dispel_records_original_level_without_showing_private_spell(
        client, db_session, two_observers, combat_server_dice, monkeypatch, effect_level, dispel_level, face, ended):
    session, target, caster, host, guest = two_observers
    await prepare(client, db_session, two_observers, effect_level)
    before = await observe(client, session, caster, guest)
    assert HAT in str(apparent(before, target))
    assert before['dispel_slots'] == [{'level': 3, 'remaining': 1}, {'level': 5, 'remaining': 1}]
    assert {row['id'] for row in before['dispel_targets']} == {target.id, caster.id}
    assert all(set(row) == {'id', 'name'} for row in before['dispel_targets'])
    combat_server_dice(d20=[] if face is None else [face])
    dice = dice_spy(monkeypatch)
    body = request(before, caster, target.id, level=dispel_level)
    denied = await client.post(endpoint(session), headers=host, json=body)
    assert denied.status_code == 403
    cast = await submit(client, session, guest, body)
    assert (await submit(client, session, guest, body)).content == cast.content
    result = cast.json()
    assert result['status'] == 'resolved' and result['elapsed_seconds'] == 6 and result['world_tick'] == 2
    outcome, = result['dispel_results']
    assert outcome['spell_level'] == effect_level and outcome['status'] == ('ended' if ended else 'failed')
    assert outcome['spell_name'] == '持续法术' and not outcome['instance_id']
    assert HAT not in cast.text and 'Disguise Self' not in cast.text
    if face is not None:
        assert outcome['check']['dc'] == 15 and outcome['check']['total'] == face + 4 and dice.call_count == 1
    else:
        assert outcome['check'] is None and not dice.call_count
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': int(dispel_level != 3), '5th': int(dispel_level != 5)}
    assert (target.id not in read_gameplay_state(session).adjudication.disguises) is ended
    assert (HAT not in str(apparent(await observe(client, session, caster, guest), target))) is ended


@pytest.mark.parametrize('reason', ['cover', 'height', 'other_plane', 'missing_target', 'silenced', 'unlearned'])
async def test_invalid_casts_spend_no_time_or_resources(client, db_session, two_observers, reason):
    session, target, caster, _, guest = two_observers
    await prepare(client, db_session, two_observers, 1)
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    target_id = target.id
    if reason == 'cover':
        scene.positions[target.id] = TouchPosition(x=6, y=5)
        scene.grid_data['5_5'] = 'wall'
    elif reason == 'height':
        scene.positions[target.id] = TouchPosition(x=5, y=5, z=121)
    elif reason == 'other_plane':
        target.class_resources = {**(target.class_resources or {}), 'current_plane': 'ethereal'}
    elif reason == 'missing_target':
        target_id = 'invented-creature'
    elif reason == 'silenced':
        caster.conditions = ['silenced']
    else:
        caster.known_spells = caster.prepared_spells = []
    write_gameplay_state(session, state)
    await db_session.commit()
    view = await observe(client, session, caster, guest)
    response = await client.post(endpoint(session), headers=guest, json=request(view, caster, target_id))
    assert response.status_code == 400, response.text
    if reason not in {'silenced', 'unlearned'}:
        assert target_id not in {row['id'] for row in view.get('dispel_targets', [])}
    await db_session.refresh(caster)
    assert caster.spell_slots == {'3rd': 1, '5th': 1}
    assert (await observe(client, session, caster, guest))['world_tick'] == 1


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_reaction_restores_the_original_target_and_check_modifier(
        client, db_session, two_observers, combat_server_dice, monkeypatch, answer):
    session, target, caster, host, guest = two_observers
    await prepare(client, db_session, two_observers, 5, counter=True)
    body = request(await observe(client, session, caster, guest), caster, target.id)
    waiting = await submit(client, session, guest, body)
    assert waiting.json()['status'] == 'pending_counterspell' and waiting.json()['world_tick'] == 1
    assert (await submit(client, session, guest, body)).content == waiting.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert caster.spell_slots['3rd'] == 0 and target.id in read_gameplay_state(session).adjudication.disguises
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.derived = calc_derived('Wizard', caster.level, caster.ability_scores)
    await db_session.commit()
    combat_server_dice(d20=[11] if answer == 'decline' else [])
    dice = dice_spy(monkeypatch)
    snap = (await client.get(f'/game/sessions/{session.id}', headers=host)).json()
    prompt = snap['game_state']['pending_exploration_reaction']
    assert prompt['spell_name'] == '消除魔法'
    reaction = {'prompt_id': prompt['id'], 'character_id': target.id, 'reaction_type': answer}
    if answer == 'counterspell':
        reaction['spell_slot_level'] = 3
    route = f'/game/sessions/{session.id}/exploration-reaction'
    settled = await send(client, route, host, reaction)
    assert (await send(client, route, host, reaction)).content == settled.content
    terminal = (await submit(client, session, guest, body)).json()
    assert terminal['world_tick'] == 2
    await db_session.refresh(session)
    if answer == 'decline':
        assert terminal['status'] == 'resolved' and terminal['dispel_results'][0]['check']['total'] == 15
        assert target.id not in read_gameplay_state(session).adjudication.disguises and dice.call_count == 1
    else:
        assert terminal['status'] == 'countered'
        assert target.id in read_gameplay_state(session).adjudication.disguises and not dice.call_count


async def test_named_npc_world_disguise_ends_without_touching_unrelated_record(
        client, db_session, two_observers, monkeypatch):
    session, target, caster, _, guest = two_observers
    await prepare(client, db_session, two_observers, 1)
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    npc(state, 'confident-guard', 6).name = '值守卫兵'
    npc(state, 'hidden-guard', 7, hidden=True)
    write_gameplay_state(session, state)
    disguise = DisguiseAppearance.model_validate(appearance())
    record_disguise(session, 'world-npc:confident-guard', 1, 15, disguise)
    record_disguise(session, 'world-npc:hidden-guard', 1, 15, disguise)
    guard = {'id': 'known-guard-statistics', 'name': '值守卫兵', 'source_monster_id': 'confident-guard',
        'hp_current': 8, 'conditions': [], 'condition_durations': {}, 'class_resources': {}}
    _apply_condition_to_enemy(guard, 'blessed', 10, caster_id='other-source', spell_name='Bless',
        spell_level=1, is_concentration=True)
    session.game_state = {**session.game_state, 'enemies': [guard]}
    await db_session.commit()
    monkeypatch.setattr('services.exploration_npc_ruling_service.request_reactions', AsyncMock(return_value='{}'))
    view = await observe(client, session, caster, guest)
    assert 'confident-guard' in {row['id'] for row in view['dispel_targets']}
    assert 'hidden-guard' not in {row['id'] for row in view['dispel_targets']}
    cast = await submit(client, session, guest, request(view, caster, 'confident-guard'))
    assert {row['spell_name'] for row in cast.json()['dispel_results'] if row['status'] == 'ended'} == {'Bless', '持续法术'}
    await db_session.refresh(session)
    assert not session.game_state['enemies'][0]['conditions']
    effects = read_gameplay_state(session).adjudication.disguises
    assert set(effects) == {target.id, 'world-npc:hidden-guard'}


async def test_self_without_magic_is_still_a_legal_target(client, db_session, two_observers):
    session, _, caster, _, guest = two_observers
    await prepare(client, db_session, two_observers, 1)
    caster.conditions = ['blinded']
    await db_session.commit()
    view = await observe(client, session, caster, guest)
    cast = await submit(client, session, guest, request(view, caster, caster.id))
    assert cast.json()['status'] == 'resolved'
    assert 'dispel_results' not in cast.json()
