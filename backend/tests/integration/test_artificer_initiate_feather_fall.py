from uuid import uuid4

import pytest

from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.character_control_service import set_character_control
from services.instant_counterspell_service import windows
from tests.integration.test_exploration_subtle_feather_fall_289 import install_countering_enemy
from tests.integration.test_feather_fall_group_166 import authored_group  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, start_reaction_move, upload_env,  # noqa: F401
)
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    add_carrier_ledge, fall_choice, grouped_prompt, native,
)

pytestmark = pytest.mark.integration


def learn_feather_fall(caster, slots):
    caster.known_spells = caster.prepared_spells = []
    caster.feats = [{'name': 'Artificer Initiate', 'spell': 'Feather Fall', 'cantrip': 'Mending', 'tool': 'smith'}]
    caster.class_resources = {**(caster.class_resources or {}), RESOURCE_KEY: 1}
    caster.spell_slots = slots
    caster.equipment = {'gear': [{'name': "Smith's tools", 'held': True, 'quantity': 1}]}


@pytest.mark.parametrize('mode', ['free', 'slot', 'countered', 'takeover'])
async def test_native_exploration_feather_fall_uses_selected_feat_resource(client, db_session, falling, mode):
    session, caster, target, headers, url, body = falling
    slots = {'1st': 1, '4th': 1} if mode == 'slot' else {}
    learn_feather_fall(caster, slots)
    if mode == 'countered':
        install_countering_enemy(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 20},
            target.id: {'x': 6, 'y': 5, 'z': 20}})
    if mode == 'takeover':
        set_character_control(session, caster, user_id=None)
    hp = target.hp_current
    await db_session.commit()

    path = url + '/exploration-reaction'
    selected = {**body, 'feather_fall_source': SOURCE_ID}
    if mode == 'takeover':
        path = url + '/ai-takeover'
        selected = {'character_id': caster.id, 'request_id': str(uuid4())}
    else:
        restored = await client.get(url, headers=headers)
        assert restored.status_code == 200, restored.text
        pending = restored.json()['game_state']['pending_exploration_reaction']
        choices = [(row.get('feather_fall_source'), row.get('spell_slot_level')) for row in pending['options']]
        assert choices == ([(SOURCE_ID, None), (SLOT_SOURCE, 1), (SLOT_SOURCE, 4)] if mode == 'slot'
                           else [(SOURCE_ID, None)])
        illegal = await client.post(path, headers=headers, json={**selected, 'spell_slot_level': 1})
        assert illegal.status_code == 422, illegal.text
        if mode == 'slot':
            selected.update(feather_fall_source=SLOT_SOURCE, spell_slot_level=4)
        if mode == 'free':
            caster.equipment = {'gear': [{'name': "Smith's tools", 'held': False}]}
            await db_session.commit()
            denied = await client.post(path, headers=headers, json=selected)
            assert denied.status_code == 409 and '未消耗' in denied.text, denied.text
            await db_session.refresh(caster)
            await db_session.refresh(target)
            assert caster.class_resources[RESOURCE_KEY] == 1 and target.hp_current == hp
            caster.equipment = {'gear': [{'name': "Smith's tools", 'held': True, 'quantity': 1}]}
            await db_session.commit()

    response = await client.post(path, headers=headers, json=selected)
    assert response.status_code == 200, response.text
    effect = response.json()['reaction_effect']
    assert effect['feather_fall_source'] == (SLOT_SOURCE if mode == 'slot' else SOURCE_ID)
    assert effect['slot_level_number'] == (4 if mode == 'slot' else 1)
    assert effect['material_cost']['item_name'] == "Smith's tools"
    assert effect['material_cost']['consumed'] is False
    for actor in (session, caster, target):
        await db_session.refresh(actor)
    assert caster.class_resources[RESOURCE_KEY] == int(mode == 'slot')
    assert caster.spell_slots == ({'1st': 1, '4th': 0} if mode == 'slot' else {})
    assert caster.equipment['gear'][0]['quantity'] == 1
    assert target.hp_current == hp - (6 if mode == 'countered' else 0)
    assert not windows(session)
    if mode == 'countered':
        assert effect['counterspelled'] and session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    replay = await client.post(path, headers=headers, json=selected)
    assert replay.status_code == 200 and replay.json() == response.json()


async def test_grouped_exploration_counterspell_retains_the_original_paid_feat(client, db_session, authored_group):
    session, caster, first, second, headers, url, root, queues, rolls, dm = authored_group
    learn_feather_fall(caster, {})
    first.char_class, first.level = 'Wizard', 5
    first.known_spells = first.prepared_spells = ['Counterspell']
    first.spell_slots = {'3rd': 1}
    first.conditions, first.class_resources, first.equipment = [], {}, {}
    install_countering_enemy(session, caster, {actor.id: {'x': 5 + index, 'y': 5, 'z': 20}
        for index, actor in enumerate((caster, first, second))})
    await db_session.commit()

    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json()['exploration_reaction_prompt']
    frozen = list(rolls)
    path = url + '/exploration-reaction'
    chosen = {'prompt_id': prompt['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall',
        'target_ids': [first.id, second.id], 'feather_fall_source': SOURCE_ID}
    waiting = await client.post(path, headers=headers, json=chosen)
    assert waiting.status_code == 200 and waiting.json()['pending_damage'], waiting.text
    counter = waiting.json()['exploration_reaction_prompt']
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.class_resources[RESOURCE_KEY] == 0 and caster.spell_slots == {}
    saved, = windows(session).values()
    assert saved.stack[0].spell_level == 1 and saved.cast_state['payment']['feather_fall_source'] == SOURCE_ID
    assert (await client.post(path, headers=headers, json=chosen)).content == waiting.content
    caster.equipment = {}
    await db_session.commit()

    reply = {'prompt_id': counter['id'], 'character_id': first.id, 'reaction_type': 'counterspell', 'spell_slot_level': 3}
    done = await client.post(path, headers=headers, json=reply)
    assert done.status_code == 200 and not done.json()['pending_damage'], done.text
    assert {row['target_id'] for row in done.json()['target_results'] if row.get('protected')} == {first.id, second.id}
    for obj in (first, second, session, caster):
        await db_session.refresh(obj)
    assert (first.hp_current, second.hp_current) == (30, 30)
    assert caster.class_resources[RESOURCE_KEY] == 0 and not windows(session)
    assert rolls == frozen and not any(queues.values())
    assert (await client.post(path, headers=headers, json=reply)).content == done.content
    terminal = await client.post(path, headers=headers, json=chosen)
    assert terminal.status_code == 200 and not terminal.json()['pending_damage']
    assert terminal.json()['reaction_effect']['feather_fall_source'] == SOURCE_ID
    dm.assert_awaited_once()


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('source', [SOURCE_ID, SLOT_SOURCE])
async def test_native_combat_feather_fall_group_preserves_feat_payment(
        client, db_session, authored_reaction_drop, source):
    battle = authored_reaction_drop
    _, _, combat, _, carrier, caster, passenger, host, guest, _, rolls = battle
    free = source == SOURCE_ID
    learn_feather_fall(caster, {} if free else {'1st': 1, '4th': 1})
    await add_carrier_ledge(db_session, battle)
    url, _, _, _, _, _ = await start_reaction_move(client, battle)
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    assert [(row.get('feather_fall_source'), row.get('spell_slot_level')) for row in prompt['options']] == (
        [(SOURCE_ID, None)] if free else [(SOURCE_ID, None), (SLOT_SOURCE, 1), (SLOT_SOURCE, 4)])
    assert not (await native(client, url, '', guest))['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    request = {**fall_choice(caster, combat, prompt, [carrier, passenger]), 'feather_fall_source': source}
    if not free:
        request['spell_slot_level'] = 4
    before = list(rolls)
    done = await native(client, url, '/reaction', host, request)
    await db_session.refresh(caster)
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    paid = done['reaction_effect']
    assert paid['feather_fall_source'] == source and paid['slot_level_number'] == (1 if free else 4)
    assert caster.class_resources[RESOURCE_KEY] == int(not free)
    assert caster.spell_slots == ({} if free else {'1st': 1, '4th': 0})
    assert (carrier.hp_current, passenger.hp_current) == (30, 30) and rolls == before
    assert await native(client, url, '/reaction', host, request) == done
    changed = {**request, 'feather_fall_source': SLOT_SOURCE if free else SOURCE_ID}
    if free:
        changed['spell_slot_level'] = 4
    else:
        changed.pop('spell_slot_level')
    await native(client, url, '/reaction', host, changed, status=409)
