"""Joint recovery and self-dismissal checks on the public spell and turn routes."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.exploration_disguise_service import record_disguise
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_ai_illusions import command as ai_command, enemy_turn, pick
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_disguise_belongings import equip, physical_choice
from tests.integration.test_exploration_disguise import apparent, cast_command, enable
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import declaration, end_turn, movement, waiting_choice
from tests.integration.test_ready_trigger_choice import choice


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('enemy', [False, True])
async def test_automated_disguise_dismissal_uses_one_action_and_replays_without_leak(
        client, db_session, two_observers, monkeypatch, enemy):
    session, caster, visitor, owner, guest = two_observers
    route = f'/game/combat/{session.id}'
    if enemy:
        combat, actor_id = await enemy_turn(client, db_session, two_observers, 'Disguise Self')
        actor = SimpleNamespace(id=actor_id)
        pick(monkeypatch, '一身旅行斗篷')
        await send(client, route+'/ai-turn', owner, ai_command(combat))
        owners = [guest, owner]
    else:
        await enable(db_session, caster)
        combat = await open_battle(client, db_session, two_observers)
        actor = caster
        body = command(caster, combat)
        body['disguise_cast']['appearance'].update(height_inches=0, build='same', outfit='traveler')
        await send(client, route+'/spell', owner, body)
        await db_session.refresh(combat)
        await end_turn(client, route, owner, combat)
        owners = [guest]
    await db_session.refresh(session)
    await db_session.refresh(combat)
    before = apparent(await observe(client, session, visitor, guest), actor)
    assert before['description'] == '一身旅行斗篷'
    effect, = read_gameplay_state(session).adjudication.disguises.values()
    await db_session.refresh(caster)
    slots = deepcopy(session.game_state['enemies'][0]['spell_slots'] if enemy else caster.spell_slots)
    for headers in owners:
        await end_turn(client, route, headers, combat)
        await db_session.refresh(combat)
    if not enemy:
        pick(monkeypatch, None, action='dodge')
        await send(client, route+'/ai-turn', owner, ai_command(combat))
        await db_session.refresh(session)
        await db_session.refresh(combat)
        set_character_control(session, caster, user_id=None, policy='automatic')
        await db_session.commit()
    assert combat.turn_order[combat.current_turn_index]['character_id'] == actor.id

    async def select(messages):
        choices = json.loads(messages[-1].content.split('本轮候选行动（已经按策略优先级排列）：',1)[1].split('\n',1)[0])
        choice, = [row for row in choices if row['action_type'] == 'dismiss_disguise']
        assert effect.cast_id not in str(choices) and choice['target_id'] is None
        foreign_target = caster.id if enemy else visitor.id
        return SimpleNamespace(content=json.dumps({'option_id': choice['option_id'], 'target_id': foreign_target}))

    model = SimpleNamespace(ainvoke=AsyncMock(side_effect=select))
    monkeypatch.setattr('services.ai_combat_agent.get_llm', lambda **_: model)
    dice = dice_spy(monkeypatch)
    request = ai_command(combat)
    before_revision = session.session_revision
    response = await send(client, route+'/ai-turn', owner, request)
    assert (await send(client, route+'/ai-turn', owner, request)).content == response.content
    assert model.ainvoke.await_count == 1 and not dice.call_count
    assert ('完成一个动作' in response.text and effect.cast_id not in response.text
        and 'dismiss_disguise' not in response.text and '易容术' not in response.text)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not read_gameplay_state(session).adjudication.disguises
    assert get_turn_state(combat, actor.id)['action_used']
    assert session.session_revision > before_revision
    later = apparent(await observe(client, session, visitor, guest), actor)
    assert later['description'] == ('戴着铜面具' if enemy else '深蓝头巾，着灰袍')
    await db_session.refresh(caster)
    assert (session.game_state['enemies'][0]['spell_slots'] if enemy else caster.spell_slots) == slots


async def test_old_automated_choice_cannot_end_a_new_cast(db_session, client, two_observers):
    from services.combat_ai_illusion_service import dismiss_ai_disguise
    from schemas.narrative_cantrip import DisguiseAppearance

    session, caster, _, _, _ = two_observers
    combat = await open_battle(client, db_session, two_observers)
    appearance = DisguiseAppearance(height_inches=0, build='same', outfit='ordinary')
    old = record_disguise(session, caster.id, 1, 13, appearance)
    new = record_disguise(session, caster.id, 1, 16, appearance)
    assert not dismiss_ai_disguise(session, combat, caster,
        {'_planned': True, '_dismiss_disguise_id': old.cast_id})
    assert not get_turn_state(combat, caster.id)['action_used']
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.cast_id == new.cast_id and effect.spell_save_dc == 16


@pytest.mark.parametrize('after_commit', [False, True])
async def test_disguise_confirmation_fault_never_duplicates_equipment_identity_or_payment(
        client, db_session, two_observers, monkeypatch, after_commit):
    from api.combat import spell_rolls

    session, caster, visitor, owner, guest = two_observers
    await equip(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    view = await observe(client, session, caster, owner)
    changed = physical_choice(view, 'Dagger')
    body = command(caster, combat, build='same')
    body['disguise_cast']['appearance'].update(height_inches=0, outfit='ordinary',
        item_changes=[changed], illusory_accessories=['一顶青缎帽'])
    route = f'/game/combat/{session.id}'
    prepared = await send(client, route+'/spell-roll', owner, body)
    confirmation = {'pending_spell_id': prepared.json()['pending_spell_id']}
    commit = spell_rolls.commit_revisioned

    async def fault(db, state, **kwargs):
        if after_commit:
            await commit(db, state, **kwargs)
        raise RuntimeError('lost disguise confirmation')

    with monkeypatch.context() as patch:
        patch.setattr(spell_rolls, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='lost disguise confirmation'):
            await client.post(route+'/spell-confirm', headers=owner, json=confirmation)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    before_item = caster.equipment['weapons'][0].get('instance_id')
    before_effect = read_gameplay_state(session).adjudication.disguises.get(caster.id)
    assert bool(before_item) is after_commit and bool(before_effect) is after_commit
    assert caster.spell_slots['1st'] == (1 if after_commit else 2)

    fixed = await send(client, route+'/spell-confirm', owner, confirmation)
    assert (await send(client, route+'/spell-confirm', owner, confirmation)).content == fixed.content
    await db_session.refresh(caster)
    await db_session.refresh(session)
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    item_id = caster.equipment['weapons'][0]['instance_id']
    assert item_id == effect.appearance.item_changes[0].item_id
    assert effect.appearance.illusory_accessories == ['一顶青缎帽']
    assert caster.spell_slots['1st'] == 1
    if after_commit:
        assert effect.cast_id == before_effect.cast_id and item_id == before_item
    shown = apparent(await observe(client, session, visitor, guest), caster)
    assert '一顶青缎帽' in str(shown) and item_id not in str(shown)


async def configure_sorcerer(db, caster, *, points=2):
    await enable(db, caster)
    caster.char_class, caster.level = 'Sorcerer', 3
    caster.derived = calc_derived(caster.char_class, caster.level, caster.ability_scores)
    caster.class_resources = {**(caster.class_resources or {}),
        'metamagic_known': ['extended', 'subtle'], 'sorcery_points': points}
    await db.commit()


@pytest.mark.parametrize('entry', ['direct', 'confirm', 'ready'])
async def test_battle_extended_disguise_pays_once_and_starts_at_effect_application(
        client, db_session, two_observers, entry):
    session, caster, visitor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster)
    combat = await open_battle(client, db_session, two_observers)
    route = f'/game/combat/{session.id}'
    if entry == 'ready':
        body = {**declaration(caster, combat, visitor.id, 'disguise'), 'metamagic': 'extended'}
        staged = await send(client, route+'/ready-action', owner, body)
        assert (await send(client, route+'/ready-action', owner, body)).content == staged.content
        await db_session.refresh(combat)
        await db_session.refresh(caster)
        await db_session.refresh(session)
        assert caster.spell_slots['1st'] == caster.class_resources['sorcery_points'] == 1
        assert not read_gameplay_state(session).adjudication.disguises
        assert 'duration_rounds' not in staged.text
        await end_turn(client, route, owner, combat)
        await db_session.refresh(combat)
        queued = await send(client, route+'/move', guest, movement(combat, visitor, 3))
        assert queued.json()['pending_movement']
        offered = await waiting_choice(client, route, owner, caster)
        body = choice(caster, combat, offered, 'ready_spell')
        suffix = '/reaction'
    else:
        body = {**command(caster, combat), 'metamagic': 'extended'}
        suffix = '/spell'
        if entry == 'confirm':
            prepared = await send(client, route+'/spell-roll', owner, body)
            body = {'pending_spell_id': prepared.json()['pending_spell_id']}
            suffix = '/spell-confirm'
    applied = await send(client, route+suffix, owner, body)
    assert (await send(client, route+suffix, owner, body)).json() == applied.json()
    await db_session.refresh(caster)
    await db_session.refresh(session)
    effect = read_gameplay_state(session).adjudication.disguises[caster.id]
    assert effect.expires_at_tick == world_tick(session) + 1200
    assert caster.class_resources['sorcery_points'] == caster.spell_slots['1st'] == 1
    assert caster.concentration is None


@pytest.mark.parametrize('metamagic', ['subtle', 'extended'])
async def test_exploration_disguise_metamagic_retains_original_cost_and_perceptibility(
        client, db_session, two_observers, metamagic):
    from services.exploration_disguise_service import active_disguise
    from services.world_state_service import advance_world_time
    from tests.integration.test_exploration_disguise import advance_clock_interval, submit

    session, caster, reactor, owner, guest = two_observers
    await configure_sorcerer(db_session, caster, points=1)
    reactor.char_class, reactor.level = 'Wizard', 5
    reactor.derived = calc_derived(reactor.char_class, reactor.level, reactor.ability_scores)
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 1}
    await db_session.commit()
    before = await observe(client, session, caster, owner)
    assert before['disguise_metamagic_options'] == ['extended', 'subtle']
    assert 'disguise_metamagic_options' not in await observe(client, session, reactor, guest)
    body = cast_command(before, caster, metamagic=metamagic)
    started = await submit(client, session, owner, body)
    if metamagic == 'extended':
        assert started.json()['status'] == 'pending_counterspell'
        assert (await submit(client, session, owner, body)).content == started.content
        await db_session.refresh(session)
        await db_session.refresh(caster)
        assert not read_gameplay_state(session).adjudication.disguises
        assert caster.spell_slots['1st'] == 1 and caster.class_resources['sorcery_points'] == 0
        shared = await client.get(f'/game/sessions/{session.id}', headers=guest)
        prompt = shared.json()['game_state']['pending_exploration_reaction']
        await send(client, f'/game/sessions/{session.id}/exploration-reaction', guest,
            {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': 'decline'})
    applied = await submit(client, session, owner, body)
    assert applied.json()['status'] == 'resolved'
    assert (await submit(client, session, owner, body)).content == applied.content
    await db_session.refresh(caster)
    await db_session.refresh(reactor)
    await db_session.refresh(session)
    ticks = 1200 if metamagic == 'extended' else 600
    assert applied.json()['expires_at_tick'] == ticks + 1
    assert caster.class_resources['sorcery_points'] == 0 and caster.spell_slots['1st'] == 1
    assert reactor.spell_slots == {'3rd': 1}
    current = await observe(client, session, caster, owner)
    assert 'disguise_metamagic_options' not in current
    insufficient = await client.post(endpoint(session), headers=owner,
        json=cast_command(current, caster, metamagic=metamagic))
    assert insufficient.status_code == 400
    advance_world_time(session, ticks//10-1, source_action_id='before-disguise-expiry')
    for round_number in range(9):
        await advance_clock_interval(db_session, session, f'before-disguise-expiry-{round_number}')
    assert world_tick(session) == ticks and active_disguise(session, read_gameplay_state(session), caster.id)
    await advance_clock_interval(db_session, session, 'reach-disguise-expiry')
    assert not active_disguise(session, read_gameplay_state(session), caster.id)
