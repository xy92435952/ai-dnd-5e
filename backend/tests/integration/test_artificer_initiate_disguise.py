from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from models import Character
from services.artificer_initiate_service import RESOURCE_KEY, SLOT_SOURCE, SOURCE_ID
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state
from services.mending_source_service import resolve_source
from services.spell_material_service import plan_spell_material
from services.spell_service import spell_service
from tests.integration.test_artificer_disguise import attach, cantrip_scene, two_observers  # noqa: F401
from tests.integration.test_ai_illusions import command as ai_command, pick
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe
from tests.integration.test_exploration_narrative_cantrips import endpoint
from tests.integration.test_ready_illusions import choice, declaration, end_turn, movement, waiting_choice
from tests.integration.test_long_casting_player import player_cast  # noqa: F401
from tests.integration.test_mending_executor import broken, world_tick
from tests.integration.test_mending_metamagic import finish
from tests.integration.test_mending_sources import begin

pytestmark = pytest.mark.integration

FEAT = {'name': 'Artificer Initiate', 'cantrip': 'Mending', 'spell': 'Disguise Self', 'tool': 'smith'}


async def create(client, db, module, user, auth, *, slot_caster=False, **changes):
    module.user_id = user.id
    await db.commit()
    payload = {
        'module_id': module.id, 'name': '专长施法测试', 'char_class': 'Fighter', 'race': 'Human',
        'level': 1, 'equipment_choice': 1, 'fighting_style_choice': 'Defense', 'feats': [FEAT],
        'ability_scores': {'str': 12, 'dex': 14, 'con': 12, 'int': 16, 'wis': 10, 'cha': 18},
    }
    if slot_caster:
        payload.update(char_class='Sorcerer', equipment_choice=0, cantrips=['Fire Bolt', 'Light', 'Mage Hand', 'Minor Illusion'],
                       known_spells=['Shield', 'Sleep'])
    return await client.post('/characters/create', headers=auth, json={**payload, **changes})


@pytest.mark.parametrize('mode', ['free', 'slot', 'battle', 'ready', 'delegated'])
async def test_native_artificer_initiate_disguise(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, mode):
    owner = two_observers[3]
    use_slot = mode == 'slot'
    made = await create(client, db_session, sample_module, sample_user, owner, slot_caster=use_slot)
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    assert "Smith's tools" in hero.tool_proficiencies
    assert not any(item.get('name') == "Smith's tools" for item in hero.equipment.get('gear', []))
    assert resolve_source(hero, SOURCE_ID).ability == 'int'
    assert hero.class_resources[RESOURCE_KEY] == 1
    setup = await attach(db_session, two_observers, hero, sample_user)
    session, _, observer, owner, guest = setup

    if mode in {'free', 'slot'}:
        view = await observe(client, session, hero, owner)
        assert {option['resource'] for option in view['disguise_slots']} == (
            {SOURCE_ID, SLOT_SOURCE} if use_slot else {SOURCE_ID})
        body = cast_command(view, hero, resource=SLOT_SOURCE if use_slot else SOURCE_ID)
        done = await submit(client, session, owner, body)
        assert (await submit(client, session, owner, body)).content == done.content
    else:
        combat = await open_battle(client, db_session, setup)
        url = f'/game/combat/{session.id}'
        if mode == 'battle':
            staged = await send(client, url + '/spell-roll', owner, command(hero, combat, resource=SOURCE_ID))
            body = {'pending_spell_id': staged.json()['pending_spell_id']}
            done = await send(client, url + '/spell-confirm', owner, body)
            assert (await send(client, url + '/spell-confirm', owner, body)).content == done.content
        elif mode == 'delegated':
            set_character_control(session, hero, user_id=None, policy='automatic')
            await db_session.commit()
            model, _ = pick(monkeypatch, '一身旅行斗篷')
            body = ai_command(combat)
            done = await send(client, url + '/ai-turn', owner, body)
            assert (await send(client, url + '/ai-turn', owner, body)).content == done.content
            assert model.ainvoke.await_count == 1
        else:
            body = declaration(hero, combat, observer.id, 'disguise', resource=SOURCE_ID)
            staged = await send(client, url + '/ready-action', owner, body)
            assert (await send(client, url + '/ready-action', owner, body)).content == staged.content
            await db_session.refresh(hero)
            assert hero.class_resources[RESOURCE_KEY] == 0
            await db_session.refresh(combat)
            await end_turn(client, url, owner, combat)
            await db_session.refresh(combat)
            moved = await send(client, url + '/move', guest, movement(combat, observer, 3))
            assert moved.json()['pending_movement']
            prompt = await waiting_choice(client, url, owner, hero)
            body = choice(hero, combat, prompt, 'ready_spell')
            done = await send(client, url + '/reaction', owner, body)
            assert (await send(client, url + '/reaction', owner, body)).content == done.content

    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources[RESOURCE_KEY] == int(use_slot)
    assert hero.spell_slots == ({'1st': 1} if use_slot else {})
    assert read_gameplay_state(session).adjudication.disguises[hero.id].spell_save_dc == 13

    if mode == 'free':
        denied = await client.post(endpoint(session), headers=owner,
            json=cast_command(await observe(client, session, hero, owner), hero, resource=SOURCE_ID))
        assert denied.status_code == 400, denied.text
        for kind, count in [('short', 0), ('long', 1)]:
            url = f'/game/sessions/{session.id}/rest?rest_type={kind}'
            proposal = await send(client, url, owner, {'request_id': str(uuid4())})
            await send(client, url, guest, {'request_id': str(uuid4()), 'proposal_id': proposal.json()['rest_id']})
            await db_session.refresh(hero)
            assert hero.class_resources[RESOURCE_KEY] == count


async def test_native_artificer_initiate_choices_and_level_up(
        client, db_session, sample_module, sample_user, two_observers):
    owner = two_observers[3]
    result = await client.get('/characters/options', headers=owner)
    assert result.status_code == 200, result.text
    catalog = result.json()['artificer_initiate_options']
    assert {'Mending'} <= {entry['name_en'] for entry in catalog['cantrips']}
    assert {'Disguise Self'} <= {entry['name_en'] for entry in catalog['spells']}
    assert catalog['tools']['smith'] == '铁匠工具'
    for invalid in ({'spell': 'Shield'}, {'cantrip': 'Disguise Self'}, {'tool': 'thieves'}):
        denied = await create(client, db_session, sample_module, sample_user, owner, feats=[{**FEAT, **invalid}])
        assert denied.status_code == 400 and '奇械师入门' in denied.text, denied.text

    made = await create(client, db_session, sample_module, sample_user, owner, feats=[])
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    url = f'/characters/{hero.id}/level-up'
    for level in (1, 2, 3):
        changes = {'expected_level': level, 'use_average_hp': True, 'request_id': str(uuid4())}
        if level == 2:
            changes['subclass_choice'] = 'Champion'
        if level == 3:
            changes['feat_choice'] = FEAT
        await send(client, url, owner, changes)
    await db_session.refresh(hero)
    assert hero.level == 4 and hero.class_resources[RESOURCE_KEY] == 1
    assert "Smith's tools" in hero.tool_proficiencies
    assert resolve_source(hero, SOURCE_ID).ability == 'int'


async def test_native_feat_mending_uses_original_intelligence_and_keeps_free_cast(client, db_session, player_cast):
    session, caster, owner = player_cast
    caster.feats = [FEAT]
    caster.cantrips = []
    caster.class_resources = {RESOURCE_KEY: 1}
    caster.equipment = {**caster.equipment, 'gear': [
        {'name': "Smith's tools", 'held': True}, caster.equipment['gear'][1],
    ]}
    await db_session.commit()
    slots = dict(caster.spell_slots)
    req, first = await begin(client, session, caster, owner, SOURCE_ID)
    await db_session.refresh(session)
    execution = read_gameplay_state(session).adjudication.long_castings[first['casting_id']].execution
    assert (execution.learning_source.id, execution.learning_source.ability) == (SOURCE_ID, 'int')
    assert (await finish(client, session, caster, owner, first))['phase'] == 'completed'
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert world_tick(session) == 10 and broken(caster)[0]['repaired']
    assert caster.class_resources[RESOURCE_KEY] == 1 and caster.spell_slots == slots
    replay = await client.post(f'/game/sessions/{session.id}/casting/start', headers=owner, json=req)
    assert replay.status_code == 200 and replay.json()['phase'] == 'completed'


def test_artificer_initiate_focus_checks_selected_tool_and_cast_ability():
    spell = spell_service.get('修复术')
    tool = {'name': "Smith's tools", 'held': True, 'quantity': 1}
    caster = SimpleNamespace(char_class='Sorcerer', feats=[FEAT], level=1, cantrips=['Mending'],
        prepared_spells=[], known_spells=[], derived={'spell_ability': 'cha'}, conditions=[],
        class_resources={}, equipment={'gear': [tool]})
    material = plan_spell_material(caster, spell, learning_source=resolve_source(caster, SOURCE_ID))
    assert material.item_name == "Smith's tools" and material.hand_use == 'held'
    assert material.before == material.after
    with pytest.raises(HTTPException):
        plan_spell_material(caster, spell, learning_source=resolve_source(caster, 'class:Sorcerer'))
    tool['held'] = False
    with pytest.raises(HTTPException):
        plan_spell_material(caster, spell, learning_source=resolve_source(caster, SOURCE_ID))
