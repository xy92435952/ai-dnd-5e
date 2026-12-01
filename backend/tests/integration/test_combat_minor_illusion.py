"""Normal Minor Illusion casts use the combat transaction and private scene views."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, reset_turn_state, save_turn_state
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import advance_clock_interval, enter_combat_clock, world_tick
from tests.integration.test_burning_hands_147_acceptance import dice_spy
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_illusion_transitions import enter_illusion_battle, interaction_command
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_instant_counterspell import counter_battle, spell_battle, start  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice, prompt, react

pytestmark = pytest.mark.integration


def spell_command(caster, combat, mode='image', option='chest', **position):
    return {'request_id':str(uuid4()), 'caster_id':str(caster.id), 'combat_id':str(combat.id),
        'expected_turn_token':turn_token(combat), 'spell_name':'次级幻象', 'spell_level':0,
        'illusion_placement':{'mode':mode, 'option_id':option, 'point':{'x':7, 'y':5, 'z':0, **position}}}


async def send(client, url, headers, body):
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize('trusted, description, combined', [
    (True, None, False), (False, None, False), (True, '镶着蓝瓷片的小木柜', False), (True, None, True),
])
async def test_new_image_resolves_on_both_battle_maps_but_only_transfers_on_a_verified_board(
        client, db_session, two_observers, monkeypatch, trusted, description, combined):
    session, caster, visitor, owner, guest = two_observers
    if combined:
        caster.level, caster.subclass = 2, 'Illusion'
        await db_session.commit()
    combat, _ = await enter_illusion_battle(client, db_session, two_observers, trusted=trusted, cast_before=False)
    combat.current_turn_index = 1
    before = deepcopy(caster.spell_slots)
    original_positions = deepcopy(combat.entity_positions)
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    route = f'/game/combat/{session.id}'
    declaration = spell_command(caster, combat, option='custom' if description else 'chest')
    if description:
        declaration['illusion_placement']['illusion_description'] = description
    if combined:
        declaration['illusion_placement']['accompanying_sound'] = {
            'sound_schedule': [{'offset_rounds': 1, 'description': '木腿擦过地板'}]}
        battle_view = await client.get(route, headers=owner)
        assert battle_view.json()['entities'][caster.id]['improved_minor_illusion'] is True
    staged = await send(client, route+'/spell-roll', owner, declaration)
    assert 'illusion_placement' not in staged.text
    assert 'observed_images' not in await observe(client, session, visitor, guest)
    public = await client.get(route, headers=guest)
    assert public.status_code == 200 and 'illusion_placement' not in public.text
    assert 'improved_minor_illusion' not in public.json()['entities'][caster.id]
    if description:
        assert description not in staged.text and description not in public.text
    confirmation = {'pending_spell_id':staged.json()['pending_spell_id']}
    done = await send(client, route+'/spell-confirm', owner, confirmation)
    assert not done.json().get('pending_counterspell')
    assert done.json()['turn_state']['action_used']
    assert (await send(client, route+'/spell-roll', owner, declaration)).content == staged.content
    assert (await send(client, route+'/spell-confirm', owner, confirmation)).content == done.content
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == before and caster.concentration is None
    assert world_tick(session) == 0 and combat.entity_positions == original_positions
    stored, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert stored.cast_id == confirmation['pending_spell_id'] and stored.combat_id == str(combat.id)
    assert stored.spell_save_dc == 15 and stored.expires_at_tick == 10
    initial_view = await observe(client, session, visitor, guest)
    item, = initial_view['observed_images']
    assert item['object_name'] == (description or '木箱') and not item['faint']
    assert 'observed_sounds' not in initial_view
    assert not dice.call_count

    await send(client, route+'/end', owner, {'request_id':str(uuid4()), 'combat_id':str(combat.id)})
    new_view = await observe(client, session, visitor, guest)
    assert new_view['world_tick'] == 1
    if trusted:
        assert new_view['observed_images'][0]['id'] == item['id']
        if combined:
            sound, = new_view['observed_sounds']
            assert sound['id'] == item['id'] and sound['description'] == '木腿擦过地板'
    else:
        assert 'observed_images' not in new_view and not new_view.get('active')


@pytest.mark.parametrize('volume', [None, 'scream'])
async def test_recast_switches_to_sound_and_only_hearing_actor_can_examine(
        client, db_session, two_observers, monkeypatch, combat_server_dice, volume):
    session, caster, visitor, owner, guest = two_observers
    combat, _ = await enter_illusion_battle(client, db_session, two_observers, nearby=True, cast_before=False)
    combat.current_turn_index = 1
    budget = get_turn_state(combat, caster.id)
    budget['additional_actions_remaining'] = 1
    save_turn_state(combat, caster.id, budget)
    await db_session.commit()
    route = f'/game/combat/{session.id}/spell'
    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    await send(client, route, owner, spell_command(caster, combat))
    image, = (await observe(client, session, visitor, guest))['observed_images']
    sound_cast = spell_command(caster, combat, 'sound', 'footsteps', z=5)
    if volume is not None:
        sound_cast['illusion_placement']['sound_volume'] = volume
    await send(client, route, owner, sound_cast)
    await db_session.refresh(combat)
    assert get_turn_state(combat, caster.id)['action_used']
    combat.current_turn_index = 0
    visitor.conditions = ['deafened']
    await db_session.commit()
    silent = await observe(client, session, visitor, guest)
    assert 'observed_sounds' not in silent and 'observed_images' not in silent
    visitor.conditions = []
    await db_session.commit()
    audible = await observe(client, session, visitor, guest)
    sound, = audible['observed_sounds']
    assert sound['id'] != image['id'] and sound['point']['z'] == 5
    assert sound['description'] == '一串脚步声' and sound.get('sound_volume') == volume
    combat_server_dice(d20=[15])
    dice = dice_spy(monkeypatch)
    examine = interaction_command(audible, visitor, 'examine', effect_id=sound['id'])
    touch = await client.post(endpoint(session), headers=guest, json={**examine, 'operation':'touch'})
    assert touch.status_code == 409 and not dice.call_count
    result = await send(client, endpoint(session), guest, examine)
    assert result.json()['investigation'] == {'d20':15, 'total':15, 'dc':15, 'success':True}
    assert (await observe(client, session, visitor, guest))['observed_sounds'][0]['faint']
    assert not (await observe(client, session, caster, owner))['observed_sounds'][0]['faint']
    assert (await send(client, endpoint(session), guest, examine)).content == result.content
    assert sum(call.args == (1,20) for call in dice.call_args_list) == 1


async def test_bad_illusion_declarations_never_consume_resources(client, db_session, two_observers, monkeypatch):
    session, caster, _, owner, _ = two_observers
    combat, _ = await enter_illusion_battle(client, db_session, two_observers, cast_before=False)
    combat.current_turn_index = 1
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    route = f'/game/combat/{session.id}/spell-roll'
    cases = [(spell_command(caster, combat, x=12), 400),
             (spell_command(caster, combat, z=30.01), 400),
             (spell_command(caster, combat, y=3), 400),
             (spell_command(caster, combat, x=20), 400),
             (spell_command(caster, combat, 'image', 'bell'), 422),
             ({**spell_command(caster, combat), 'target_id':str(caster.id)}, 400),
             ({**spell_command(caster, combat), 'spell_level':9}, 400),
             ({**spell_command(caster, combat), 'spell_name':'火焰箭'}, 400),
             ({**spell_command(caster, combat), 'illusion_placement':None}, 400),
             (spell_command(caster, combat, 'sound', 'scheduled'), 422)]
    for option, description in [('custom', None), ('custom', '  '), ('custom', '两行\n描述'),
            ('custom', '声' * 201), ('chair', '木椅')]:
        body = spell_command(caster, combat, 'image', option)
        if description is not None:
            body['illusion_placement']['illusion_description'] = description
        cases.append((body, 422))
    invalid_volume = spell_command(caster, combat, 'image', 'chair')
    invalid_volume['illusion_placement']['sound_volume'] = 'whisper'
    cases.append((invalid_volume, 422))
    forged_combined = spell_command(caster, combat, 'image', 'chair')
    forged_combined['illusion_placement']['accompanying_sound'] = {'description': '敲击声'}
    cases.append((forged_combined, 400))
    for payload, status in cases:
        result = await client.post(route, headers=owner, json=payload)
        assert result.status_code == status, result.text
    caster.equipment = {'gear':[]}
    await db_session.commit()
    blocked = await client.post(route, headers=owner, json=spell_command(caster, combat))
    assert blocked.status_code == 400, blocked.text
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not get_turn_state(combat, caster.id)['action_used']
    assert 'pending_spell' not in get_turn_state(combat, caster.id)
    assert not read_gameplay_state(session).adjudication.narrative_cantrips and not dice.call_count


@pytest.mark.parametrize('scheduled', [False, True])
async def test_battle_created_sound_expires_after_ten_clock_intervals(
        client, db_session, two_observers, monkeypatch, scheduled):
    session, caster, visitor, owner, guest = two_observers
    combat, _ = await enter_illusion_battle(client, db_session, two_observers, cast_before=False)
    combat.current_turn_index = 1
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    route = f'/game/combat/{session.id}/spell'
    declaration = spell_command(caster, combat, 'sound', 'scheduled' if scheduled else 'bell', z=30)
    if scheduled:
        declaration['illusion_placement']['sound_schedule'] = [
            {'offset_rounds': 1, 'description': '短促的鼓点'}, {'offset_rounds': 9, 'description': '一声回响'}]
    original = await send(client, route, owner, declaration)
    await db_session.refresh(session)
    if scheduled:
        assert 'observed_sounds' not in await observe(client, session, visitor, guest)
    for interval in range(1, 10):
        assert (await advance_clock_interval(db_session, session, f'illusion-round:{interval}'))['elapsed_rounds'] == 1
        if scheduled and interval in {1, 2}:
            await db_session.commit()
            observation = await observe(client, session, visitor, guest)
            if interval == 1:
                assert observation['observed_sounds'][0]['description'] == '短促的鼓点'
            else:
                assert 'observed_sounds' not in observation
    await db_session.commit()
    remaining = await observe(client, session, visitor, guest)
    assert remaining['world_tick'] == 9
    assert remaining['observed_sounds'][0]['description'] == ('一声回响' if scheduled else '一声铃响')
    assert (await advance_clock_interval(db_session, session, 'illusion-round:10'))['elapsed_rounds'] == 1
    await db_session.commit()
    ended = await observe(client, session, visitor, guest)
    assert ended['world_tick'] == 10 and 'observed_sounds' not in ended
    assert (await send(client, route, owner, declaration)).content == original.content
    await db_session.refresh(session)
    assert not read_gameplay_state(session).adjudication.narrative_cantrips and not dice.call_count


@pytest.mark.parametrize('scheduled', [False, True])
async def test_slow_completion_keeps_the_original_illusion_placement_and_dc(
        client, db_session, two_observers, combat_server_dice, scheduled):
    session, caster, _, owner, _ = two_observers
    combat, _ = await enter_illusion_battle(client, db_session, two_observers, cast_before=False)
    combat.current_turn_index = 1
    caster.conditions = ['slowed']
    await db_session.commit()
    route = f'/game/combat/{session.id}'
    combat_server_dice(d20=[11])
    declaration = (spell_command(caster, combat, 'sound', 'scheduled', z=5) if scheduled
        else spell_command(caster, combat, 'image', 'footprints', z=5))
    if scheduled:
        declaration['illusion_placement']['sound_schedule'] = [{'offset_rounds': 0, 'description': '破碎的钟鸣'}]
    delay = (await send(client, route+'/spell', owner, declaration)).json()
    assert delay['dice_detail']['slow_spell_delayed'] and delay['turn_state']['action_used']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert not read_gameplay_state(session).adjudication.narrative_cantrips
    combat.round_number = 2
    reset_turn_state(combat, caster.id)
    caster.ability_scores = {**caster.ability_scores, 'int':8}
    await advance_clock_interval(db_session, session, 'illusion-slow-round')
    await db_session.commit()
    snapshot = await client.get(route, headers=owner)
    completion, = snapshot.json()['turn_states'][caster.id]['slow_spell_completions']
    assert completion['available']
    original = {'pending_spell_id':completion['pending_spell_id']}
    response = await send(client, route+'/spell-confirm', owner, original)
    assert response.json()['turn_state']['action_used']
    assert (await send(client, route+'/spell-confirm', owner, original)).content == response.content
    await db_session.refresh(session)
    effect, = read_gameplay_state(session).adjudication.narrative_cantrips.values()
    assert effect.spell_save_dc == 15 and effect.expires_at_tick == 11
    assert effect.point.model_dump() == declaration['illusion_placement']['point']
    if scheduled:
        assert effect.option_id == 'scheduled' and effect.sound_schedule.start_tick == 1
        assert effect.sound_schedule.cues[0].description == '破碎的钟鸣'
    else:
        assert effect.option_id == 'footprints'


@pytest.mark.parametrize('reply', ['decline', 'counterspell'])
@pytest.mark.parametrize('combined', [False, True])
async def test_counterspell_resumes_original_illusion_once_or_creates_none(
        client, db_session, counter_battle, monkeypatch, reply, combined):
    session, caster, combat, headers, _ = counter_battle
    caster.cantrips = ['Minor Illusion']
    caster.equipment = {'gear':['Component Pouch']}
    if combined:
        caster.char_class, caster.subclass = 'Wizard', 'Illusion'
    enter_combat_clock(session, combat)
    await db_session.commit()
    dice = dice_spy(monkeypatch)
    initial_slots = dict(caster.spell_slots)
    body = spell_command(caster, combat, 'image', 'chair', x=6, z=5)
    if combined:
        body['illusion_placement']['accompanying_sound'] = {'description': '木椅叩在石板上'}
    waiting, suffix, root = await start(client, (session, caster, combat, headers, body), direct=reply == 'decline')
    assert waiting['action'] == 'reaction_prompt' and waiting['pending_save']
    await db_session.refresh(session)
    state = read_gameplay_state(session).adjudication
    assert not state.narrative_cantrips and len(state.instant_counter_windows) == 1
    saved = await prompt(client, session, caster, headers)
    payload = choice(caster, combat, saved, reply, **({'spell_slot_level':3} if reply == 'counterspell' else {}))
    reaction = await react(client, session, headers, payload)
    assert not reaction['pending_save']
    final = await send(client, f'/game/combat/{session.id}'+suffix, headers, root)
    assert not final.json()['pending_save']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    state = read_gameplay_state(session).adjudication
    assert not state.instant_counter_windows and get_turn_state(combat, caster.id)['action_used']
    assert caster.spell_slots['1st'] == initial_slots['1st']
    assert caster.spell_slots['3rd'] == initial_slots['3rd'] - int(reply == 'counterspell')
    assert session.game_state['enemies'][0]['spell_slots']['3rd'] == 1
    if reply == 'decline':
        assert final.json()['dice_result']['counterspelled']
        assert not state.narrative_cantrips
    else:
        effect, = state.narrative_cantrips.values()
        assert effect.point.model_dump() == body['illusion_placement']['point'] and effect.option_id == 'chair'
        assert effect.accompanying_sound_description == ('木椅叩在石板上' if combined else None)
        assert '木椅叩在石板上' not in final.text and effect.expires_at_tick == 10
    assert not dice.call_count
