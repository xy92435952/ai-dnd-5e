"""Player routes for positioned 2014 Hideous Laughter."""
from uuid import uuid4

import pytest

from schemas.gameplay import CreatureStatistics
from schemas.physical_damage import TouchPosition
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY
from tests.integration.test_artificer_disguise import cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_cure_wounds import prepare
from tests.integration.test_exploration_disguise_observers import npc
from tests.integration.test_exploration_illusion_interaction import observe
from tests.integration.test_exploration_narrative_cantrips import endpoint
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
NAME = '塔莎狂笑术'


async def scene(client, db, observers, module, user, *, magic=False, height=30):
    session, caster, target, owner, guest = await prepare(
        client, db, observers, module, user, resource='slot', z=height)
    caster.char_class, caster.level = ('Cleric' if magic else 'Wizard'), 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18, 'wis': 12}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    caster.known_spells = caster.prepared_spells = [] if magic else ["Tasha's Hideous Laughter"]
    caster.equipment = {'gear': ['Component Pouch']}
    caster.feats = ([{'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
        'spell': "Tasha's Hideous Laughter", 'cantrips': ['Light', 'Mage Hand']}] if magic else [])
    if magic:
        caster.class_resources = {**caster.class_resources, MAGIC_INITIATE_RESOURCE_KEY: 1}
    await db.commit()
    return session, caster, target, owner, guest


def command(view, caster, target_id, *, rank=1, resource='slot'):
    return {'spell': 'hideous-laughter', 'character_id': caster.id, 'target_id': target_id,
        'request_id': str(uuid4()), 'spell_level': rank, 'resource': resource,
        'expected_world_tick': view['world_tick'], 'expected_session_revision': view['session_revision']}


@pytest.mark.parametrize('ending', ['failure', 'success', 'intelligence_immunity', 'feat'])
async def test_exploration_laughter_real_cast_receipt_and_shared_clock(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, ending):
    from services.exploration_interval_service import advance_exploration_interval

    magic = ending == 'feat'
    session, caster, target, owner, guest = await scene(
        client, db_session, two_observers, sample_module, sample_user, magic=magic)
    target.ability_scores = {**target.ability_scores, 'int': 4 if ending == 'intelligence_immunity' else 5}
    caster.concentration = 'Bless'
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    assert target.id in {row['id'] for row in view['hideous_laughter_targets']}
    assert 'hideous_laughter_slots' not in await observe(client, session, target, guest)
    body = command(view, caster, target.id, rank=1 if magic else 2, resource='magic_initiate' if magic else 'slot')
    assert (await client.post(endpoint(session), headers=guest, json=body)).status_code == 403
    set_rolls, rolls = recorded_dice
    natural = 20 if ending == 'success' else 2
    set_rolls(d20=[natural])
    cast = await send(client, endpoint(session), owner, body)
    outcome = cast.json()
    assert outcome['world_tick'] == view['world_tick'] + 1 and outcome['elapsed_seconds'] == 6
    assert outcome['hideous_laughter']['target_id'] == target.id
    applied = ending in {'feat', 'failure'}
    assert outcome['hideous_laughter']['outcome'] == ('affected' if applied
        else 'saved' if ending == 'success' else 'unaffected')
    assert outcome['hideous_laughter']['save_dc'] == (None if ending == 'intelligence_immunity' else 15)
    assert (await send(client, endpoint(session), owner, body)).content == cast.content
    assert (await client.post(endpoint(session), headers=owner, json={**body, 'target_id': caster.id})).status_code == 409
    for item in (session, caster, target):
        await db_session.refresh(item)
    assert caster.spell_slots == {'1st': 2, '2nd': int(magic)}
    assert caster.concentration == (NAME if applied else None)
    assert target.hp_current == 8 and rolls == ([] if ending == 'intelligence_immunity' else [(20, natural)])
    if magic:
        assert caster.class_resources[MAGIC_INITIATE_RESOURCE_KEY] == 0
    if applied:
        assert set(target.conditions) == {'incapacitated', 'prone'}
        assert target.condition_durations['incapacitated']['save_dc'] == 15
        assert outcome['expires_at_tick'] == world_tick(session) + 10
        for tick in range(10):
            await advance_exploration_interval(db_session, session, f'laughter-tick:{tick}')
            assert ('incapacitated' in target.conditions) is (tick < 9)
        assert target.conditions == ['prone'] and not caster.concentration
        assert len(rolls) == 1
    else:
        assert not target.conditions


@pytest.mark.parametrize('invalid', ['height', 'closed_sight', 'invisible', 'missing_components'])
async def test_exploration_laughter_rejects_ineligible_targets_and_components_without_payment(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, invalid):
    session, caster, target, owner, _ = await scene(
        client, db_session, two_observers, sample_module, sample_user, height=31 if invalid == 'height' else 0)
    state = read_gameplay_state(session)
    if invalid == 'closed_sight':
        state.world.physical_scene.positions[target.id] = TouchPosition(x=10, y=5)
        state.world.physical_scene.grid_data = {'6_5': 'wall'}
    elif invalid == 'invisible':
        target.conditions = ['invisible']
    elif invalid == 'missing_components':
        caster.equipment = {'gear': []}
    write_gameplay_state(session, state)
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    if invalid != 'missing_components':
        assert target.id not in {row['id'] for row in view.get('hideous_laughter_targets', [])}
    else:
        assert view['hideous_laughter_disabled_reason']
    denied = await client.post(endpoint(session), headers=owner, json=command(view, caster, target.id))
    assert denied.status_code == 400, denied.text
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2, '2nd': 1} and not recorded_dice[1]
    assert (await observe(client, session, caster, owner))['world_tick'] == view['world_tick']


@pytest.mark.parametrize('answer', ['decline', 'counterspell', 'moved'])
async def test_exploration_laughter_replaces_concentration_and_resumes_paid_snapshot(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, answer):
    session, caster, target, owner, guest = await scene(client, db_session, two_observers, sample_module, sample_user, height=0)
    caster.concentration = 'Bless'
    target.char_class, target.level = 'Wizard', 5
    target.known_spells = target.prepared_spells = ['Counterspell']
    target.spell_slots = {'3rd': 1}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = command(view, caster, target.id, rank=2)
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2])
    waiting = await send(client, endpoint(session), owner, body)
    assert waiting.json()['status'] == 'pending_counterspell' and not rolls
    assert (await send(client, endpoint(session), owner, body)).content == waiting.content
    for item in (session, caster):
        await db_session.refresh(item)
    assert caster.spell_slots['2nd'] == 0 and not caster.concentration and world_tick(session) == view['world_tick']
    caster.ability_scores = {**caster.ability_scores, 'int': 6}
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    if answer == 'moved':
        state = read_gameplay_state(session)
        state.world.physical_scene.positions[target.id] = TouchPosition(x=6, y=5, z=0)
        write_gameplay_state(session, state)
    await db_session.commit()
    route = f'/game/sessions/{session.id}'
    prompt = (await client.get(route, headers=guest)).json()['game_state']['pending_exploration_reaction']
    assert prompt['spell_name'] == NAME and 'control_target' not in str(prompt)
    reaction = {'prompt_id': prompt['id'], 'character_id': target.id,
        'reaction_type': 'counterspell' if answer == 'counterspell' else 'decline'}
    if answer == 'counterspell':
        reaction['spell_slot_level'] = 3
    result = await send(client, route+'/exploration-reaction', guest, reaction)
    assert (await send(client, route+'/exploration-reaction', guest, reaction)).content == result.content
    final = await send(client, endpoint(session), owner, body)
    assert final.json()['status'] == {'decline': 'resolved', 'moved': 'interrupted', 'counterspell': 'countered'}[answer]
    assert (await send(client, endpoint(session), owner, body)).content == final.content
    for item in (caster, target):
        await db_session.refresh(item)
    applied = answer == 'decline'
    assert bool('incapacitated' in target.conditions) is applied
    assert caster.concentration == (NAME if applied else None) and caster.spell_slots['2nd'] == 0
    assert target.spell_slots['3rd'] == int(answer != 'counterspell')
    if applied:
        assert final.json()['hideous_laughter']['save_dc'] == 15
    assert rolls == ([(20, 2)] if applied else [])


@pytest.mark.parametrize('immune', [False, True])
async def test_exploration_laughter_validates_and_persists_authored_npc_facts(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, immune):
    from services.exploration_interval_service import advance_exploration_interval
    from services.game_combat_setup_service import init_combat
    from services.stoneskin_presence_service import LEDGER

    session, caster, _, owner, _ = await scene(client, db_session, two_observers, sample_module, sample_user)
    state = read_gameplay_state(session)
    guard = npc(state, 'laughter-guard', 7)
    scores = {'int': 4} if immune else {'int': 7, 'wis': 16}
    guard.statistics = CreatureStatistics(hp_current=8, ability_scores=scores)
    hidden = npc(state, 'laughter-hidden', 6, hidden=True)
    hidden.statistics = CreatureStatistics(hp_current=8, ability_scores={'int': 7, 'wis': 16})
    write_gameplay_state(session, state)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**(sample_module.parsed_content or {}),
        'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014',
        'gameplay_world': {'entities': {row.id: row.model_dump(mode='json') for row in (guard, hidden)}},
        'monsters': [{'id': row.id, 'name': row.name, 'type': 'humanoid', 'hp': 11, 'ac': 12, 'actions': []}
                     for row in (guard, hidden)]}
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    ids = {row['id'] for row in view['hideous_laughter_targets']}
    assert guard.id in ids and hidden.id not in ids
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[9, 12])
    cast = (await send(client, endpoint(session), owner, command(view, caster, guard.id))).json()
    await db_session.refresh(session)
    if immune:
        assert cast['hideous_laughter']['outcome'] == 'unaffected'
        assert not session.game_state.get(LEDGER) and not rolls
        return
    assert cast['hideous_laughter'] == {'target_id': guard.id, 'outcome': 'affected', 'save_total': 12, 'save_dc': 15}
    retained, = session.game_state[LEDGER].values()
    assert retained['authored_only'] and retained['actor']['conditions'] == ['incapacitated', 'prone']
    assert not session.game_state.get('enemies')
    await advance_exploration_interval(db_session, session, 'before-laughter-encounter')
    await init_combat(session=session, initial_enemies=[{'monster_id': guard.id}],
        characters=[caster], module=sample_module, db=db_session)
    enemy, = session.game_state['enemies']
    assert enemy['id'] == retained['actor']['id'] and enemy['hp_current'] == 8
    assert enemy['conditions'] == ['incapacitated', 'prone']
    assert enemy['condition_durations']['incapacitated']['save_dc'] == 15
    assert enemy['condition_durations']['incapacitated']['duration_rounds'] == 9
    assert rolls[0] == (20, 9)


async def test_laughter_blocks_exploration_standing_but_crawls_and_saves_on_real_damage(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    import json

    from services.state_applicator import StateApplicator
    from tests.integration.test_exploration_approach import intent, post

    session, caster, target, owner, guest = await scene(client, db_session, two_observers, sample_module, sample_user, height=0)
    state = read_gameplay_state(session)
    npc(state, 'crawl-anchor', 9)
    write_gameplay_state(session, state)
    await db_session.commit()
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2, 1, 20])
    view = await observe(client, session, caster, owner)
    result = await send(client, endpoint(session), owner, command(view, caster, target.id))
    assert result.json()['hideous_laughter']['outcome'] == 'affected'
    setup = session, target, guest
    walk = await intent(client, setup, mode='walk', target='crawl-anchor')
    blocked = await post(client, setup, walk, status=409)
    assert '阻止起身' in blocked['detail']
    crawl = await post(client, setup, await intent(client, setup, mode='crawl', target='crawl-anchor'))
    assert crawl['elapsed_seconds'] == 6 and crawl['distance_feet'] > 0
    await db_session.refresh(target)
    await db_session.refresh(session)
    assert set(target.conditions) == {'incapacitated', 'prone'}
    assert rolls == [(20, 2)]

    saved = await StateApplicator(db_session).apply(session, json.dumps({
        'action_type': 'exploration', 'state_delta': {'characters': [{'id': target.id, 'hp_change': -3}]},
    }), [caster, target], actor_user_id=sample_user.id)
    event, = [item for item in saved.dice_display if item.get('type') == 'condition_damage_save']
    assert event['damage'] == 3 and event['save']['advantage'] and event['ended']
    assert rolls == [(20, 2), (20, 1), (20, 20)]
    assert target.hp_current == 5 and target.conditions == ['prone'] and not caster.concentration


async def test_self_cast_laughter_ends_its_own_concentration_and_keeps_prone(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, caster, _, owner, _ = await scene(client, db_session, two_observers, sample_module, sample_user)
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2])
    view = await observe(client, session, caster, owner)
    cast = (await send(client, endpoint(session), owner, command(view, caster, caster.id))).json()
    await db_session.refresh(caster)
    assert cast['hideous_laughter']['outcome'] == 'affected' and cast['expires_at_tick'] is None
    assert caster.conditions == ['prone'] and not caster.concentration and rolls == [(20, 2)]


async def test_laughter_payment_clock_and_old_concentration_rollback_together(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, monkeypatch):
    from fastapi import HTTPException
    from services import exploration_control_spell_service as control

    session, caster, target, owner, _ = await scene(client, db_session, two_observers, sample_module, sample_user)
    caster.concentration = 'Bless'
    await db_session.commit()
    view = await observe(client, session, caster, owner)
    body = command(view, caster, target.id)
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2, 2])
    original = control.apply_control_spell_to_target

    async def fail_after_effect(*args, **kwargs):
        await original(*args, **kwargs)
        raise HTTPException(503, 'Injected control write interruption')

    with monkeypatch.context() as fault:
        fault.setattr(control, 'apply_control_spell_to_target', fail_after_effect)
        rejected = await client.post(endpoint(session), headers=owner, json=body)
    assert rejected.status_code == 503, rejected.text
    for model in (session, caster, target):
        await db_session.refresh(model)
    assert caster.concentration == 'Bless' and caster.spell_slots == {'1st': 2, '2nd': 1}
    assert not target.conditions and world_tick(session) == view['world_tick']
    applied = await send(client, endpoint(session), owner, body)
    assert applied.json()['hideous_laughter']['outcome'] == 'affected'
    assert (await send(client, endpoint(session), owner, body)).content == applied.content
    assert rolls == [(20, 2), (20, 2)]


def end_command(view, caster):
    return {'operation': 'end-concentration', 'character_id': caster.id, 'request_id': str(uuid4()),
        'concentration_ref': view['concentration']['reference'], 'expected_world_tick': view['world_tick'],
        'expected_session_revision': view['session_revision']}


async def test_voluntary_exploration_end_releases_only_original_cast_and_replays_after_recast(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice):
    session, caster, target, owner, guest = await scene(client, db_session, two_observers, sample_module, sample_user)
    target.conditions = ['poisoned']
    await db_session.commit()
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2, 2])
    cast = command(await observe(client, session, caster, owner), caster, target.id)
    assert (await send(client, endpoint(session), owner, cast)).json()['hideous_laughter']['outcome'] == 'affected'
    view = await observe(client, session, caster, owner)
    assert view['concentration']['spell_name'] == NAME
    assert 'concentration' not in await observe(client, session, target, guest)
    body = end_command(view, caster)
    assert (await client.get(endpoint(session) + '/' + caster.id, headers=guest)).status_code == 403
    assert (await client.post(endpoint(session), headers=guest, json=body)).status_code == 403
    ended = await send(client, endpoint(session), owner, body)
    reply = ended.json()
    assert reply['spell'] == 'end-concentration' and reply['status'] == 'resolved'
    assert reply['world_tick'] == view['world_tick'] and reply['elapsed_seconds'] == 0
    assert reply['session_revision'] == view['session_revision'] + 1
    assert target.id not in ended.text and target.name not in reply['narration']
    for row in (session, caster, target):
        await db_session.refresh(row)
    assert caster.concentration is None
    assert set(target.conditions) == {'poisoned', 'prone'}
    assert world_tick(session) == view['world_tick'] and caster.spell_slots == {'1st': 1, '2nd': 1}
    assert rolls == [(20, 2)]
    after = await observe(client, session, caster, owner)
    assert 'concentration' not in after

    recast = command(after, caster, target.id)
    await send(client, endpoint(session), owner, recast)
    current = await observe(client, session, caster, owner)
    fresh = end_command(current, caster)
    assert fresh['concentration_ref'] != body['concentration_ref']
    assert (await send(client, endpoint(session), owner, body)).content == ended.content
    assert (await client.post(endpoint(session), headers=owner,
        json={**body, 'concentration_ref': fresh['concentration_ref']})).status_code == 409
    assert (await client.post(endpoint(session), headers=owner,
        json={**fresh, 'concentration_ref': body['concentration_ref']})).status_code == 409
    assert (await client.post(endpoint(session), headers=guest,
        json={**body, 'character_id': target.id})).status_code == 403
    for row in (session, caster, target):
        await db_session.refresh(row)
    assert caster.concentration == NAME and 'incapacitated' in target.conditions
    assert caster.spell_slots == {'1st': 0, '2nd': 1} and rolls == [(20, 2), (20, 2)]
    assert session.session_revision == current['session_revision']


async def test_voluntary_exploration_end_preserves_original_hold_until_atomic_retry(
        client, db_session, two_observers, sample_module, sample_user, recorded_dice, monkeypatch):
    from fastapi import HTTPException
    from services import exploration_concentration_command_service as command_service

    session, caster, target, owner, _ = await scene(client, db_session, two_observers, sample_module, sample_user)
    set_rolls, rolls = recorded_dice
    set_rolls(d20=[2])
    cast = command(await observe(client, session, caster, owner), caster, target.id)
    await send(client, endpoint(session), owner, cast)
    await db_session.refresh(session)
    view = await observe(client, session, caster, owner)
    body = end_command(view, caster)
    original_state = session.game_state
    session.game_state = {**original_state, 'pending_exploration_reaction': {'type': 'fixture'}}
    await db_session.commit()
    blocked = await observe(client, session, caster, owner)
    assert blocked['concentration']['disabled_reason'] == '请先完成当前反应'
    assert (await client.post(endpoint(session), headers=owner, json=body)).status_code == 409
    session.game_state = original_state
    await db_session.commit()

    def fail_after_cleanup(*args, **kwargs):
        raise HTTPException(503, 'Injected receipt write interruption')

    with monkeypatch.context() as fault:
        fault.setattr(command_service, 'remember_combat_response', fail_after_cleanup)
        assert (await client.post(endpoint(session), headers=owner, json=body)).status_code == 503
    for row in (session, caster, target):
        await db_session.refresh(row)
    assert session.session_revision == view['session_revision'] and world_tick(session) == view['world_tick']
    assert caster.concentration == NAME and 'incapacitated' in target.conditions
    assert (await observe(client, session, caster, owner))['concentration'] == view['concentration']
    ended = await send(client, endpoint(session), owner, body)
    assert (await send(client, endpoint(session), owner, body)).content == ended.content
    await db_session.refresh(target)
    assert target.conditions == ['prone'] and rolls == [(20, 2)]
