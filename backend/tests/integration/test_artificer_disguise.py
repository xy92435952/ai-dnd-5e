from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from models import Character, SessionMember
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_reaction_component_service import pay_absorb_elements
from services.dnd_rules import get_cantrips_count, get_spell_slots
from services.feather_fall_service import character_can_cast_feather_fall
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_illusions import command as ai_command, pick
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import choice, declaration, end_turn, movement, waiting_choice
from tests.integration.test_spell_preparation_timing import prepare

pytestmark = pytest.mark.integration


async def create_artificer(client, db, module, user, auth, spells=(), **changes):
    module.user_id = user.id
    await db.commit()
    payload = {'module_id': module.id, 'name': '奇械师施法测试', 'char_class': '奇械师', 'race': 'Human',
        'level': 1, 'equipment_choice': 0, 'cantrips': ['修复术', '法师之手'], 'known_spells': list(spells),
        'ability_scores': {'str': 8, 'dex': 14, 'con': 12, 'int': 16, 'wis': 10, 'cha': 18}, **changes}
    return await client.post('/characters/create', headers=auth, json=payload)


async def attach(db, setup, hero, user):
    session, original, observer, owner, guest = setup
    session.player_character_id, original.session_id, hero.session_id = hero.id, None, session.id
    host = await db.scalar(select(SessionMember).where(
        SessionMember.session_id == session.id, SessionMember.user_id == user.id))
    host.character_id = hero.id
    state = read_gameplay_state(session)
    positions = state.world.physical_scene.positions
    positions[hero.id] = positions.pop(original.id)
    write_gameplay_state(session, state)
    set_character_control(session, hero, user_id=user.id)
    await db.commit()
    return session, hero, observer, owner, guest


async def change_tool_hold(client, db, hero, session, auth, *, held=True, combat=None):
    await db.refresh(hero)
    await db.refresh(session)
    index, item = next((i, item) for i, item in enumerate(hero.equipment['gear'])
                       if item['name'] == "Thieves' Tools")
    battle_context = {}
    if combat:
        await db.refresh(combat)
        battle_context = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    response = await send(client, f'/characters/{hero.id}/held-item', auth, {
        'item_name': item['name'], 'item_index': index, 'item_category': 'gear', 'held': held,
        'item_snapshot': item, 'request_id': str(uuid4()), 'expected_session_revision': session.session_revision,
        **battle_context,
    })
    assert response.json()['item_id']
    await db.refresh(hero)
    assert hero.equipment['gear'][index]['held'] is held


def test_artificer_slot_and_cantrip_progression():
    expected_slots = [(2,), (2,), (3,), (3,), (4, 2), (4, 2), (4, 3), (4, 3),
                      (4, 3, 2), (4, 3, 2), (4, 3, 3), (4, 3, 3), (4, 3, 3, 1),
                      (4, 3, 3, 1), (4, 3, 3, 2), (4, 3, 3, 2), (4, 3, 3, 3, 1),
                      (4, 3, 3, 3, 1), (4, 3, 3, 3, 2), (4, 3, 3, 3, 2)]
    assert [tuple(get_spell_slots('奇械师', level).values()) for level in range(1, 21)] == expected_slots
    assert [get_cantrips_count('Artificer', level) for level in range(1, 21)] == [2]*9 + [3]*4 + [4]*7


def test_artificer_reactions_use_own_preparation_and_the_held_tool():
    tool = {'name': "Thieves' Tools", 'held': True, 'quantity': 0}
    hero = SimpleNamespace(id='artificer', char_class='Artificer', level=1, hp_current=10,
        class_resources={}, feats=[], conditions=[], prepared_spells=['Feather Fall', 'Absorb Elements'],
        spell_slots={'1st': 2}, equipment={'gear': [tool]}, tool_proficiencies=["Thieves' Tools"])
    assert not character_can_cast_feather_fall(hero)
    with pytest.raises(HTTPException, match='工具'):
        pay_absorb_elements(hero)
    assert hero.spell_slots == {'1st': 2}
    tool['quantity'] = 1
    assert character_can_cast_feather_fall(hero)
    assert pay_absorb_elements(hero)['slot_used'] == '1st'
    assert hero.spell_slots == {'1st': 1} and tool['quantity'] == 1
    hero.prepared_spells = ['Absorb Elements']
    assert not character_can_cast_feather_fall(hero)


@pytest.mark.parametrize('mode', ['exploration', 'battle', 'ready', 'delegated'])
async def test_artificer_casts_disguise_through_its_class(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, mode):
    owner = two_observers[3]
    made = await create_artificer(client, db_session, sample_module, sample_user, owner, ['Disguise Self'])
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    assert hero.spell_slots == {'1st': 2} and not hero.known_spells and hero.prepared_spells == ['易容术']
    setup = await attach(db_session, two_observers, hero, sample_user)
    session, _, observer, owner, guest = setup
    view = await observe(client, session, hero, owner)
    denied = await client.post(endpoint(session), headers=owner, json=cast_command(view, hero))
    assert denied.status_code == 400 and '工具' in denied.text, denied.text
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 2}
    await change_tool_hold(client, db_session, hero, session, owner)

    if mode == 'exploration':
        body = cast_command(await observe(client, session, hero, owner), hero)
        done = await submit(client, session, owner, body)
        assert (await submit(client, session, owner, body)).content == done.content
    else:
        combat = await open_battle(client, db_session, setup)
        url = f'/game/combat/{session.id}'
        if mode == 'battle':
            staged = await send(client, url + '/spell-roll', owner, command(hero, combat))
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
            await send(client, url + '/ready-action', owner, declaration(hero, combat, observer.id, 'disguise'))
            await db_session.refresh(combat)
            await db_session.refresh(hero)
            assert hero.spell_slots == {'1st': 1}
            await change_tool_hold(client, db_session, hero, session, owner, held=False, combat=combat)
            await end_turn(client, url, owner, combat)
            await db_session.refresh(combat)
            moved = await send(client, url + '/move', guest, movement(combat, observer, 3))
            assert moved.json()['pending_movement']
            prompt = await waiting_choice(client, url, owner, hero)
            body = choice(hero, combat, prompt, 'ready_spell')
            done = await send(client, url + '/reaction', owner, body)
            assert (await send(client, url + '/reaction', owner, body)).content == done.content

    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 1}
    assert read_gameplay_state(session).adjudication.disguises[hero.id].spell_save_dc == 13
    tools = next(item for item in hero.equipment['gear'] if item['name'] == "Thieves' Tools")
    assert tools.get('quantity') == 1 and tools['held'] is (mode != 'ready')


async def test_artificer_prepares_after_long_rest_and_keeps_preparation_across_level_up(
        client, db_session, two_observers, sample_module, sample_user):
    owner = two_observers[3]
    wrong_rank = await create_artificer(client, db_session, sample_module, sample_user, owner, ['Invisibility'])
    assert wrong_rank.status_code == 400
    made = await create_artificer(client, db_session, sample_module, sample_user, owner, ['Disguise Self'])
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    advance = {'expected_level': 1, 'use_average_hp': True, 'request_id': str(uuid4()),
        'spell_replacements': [{'old_spell': 'Mending', 'new_spell': 'Light'}]}
    await send(client, f'/characters/{hero.id}/level-up', owner, advance)
    await db_session.refresh(hero)
    assert hero.prepared_spells == ['易容术'] and set(hero.cantrips) == {'光明术', '法师之手'}
    session, _, _, _, guest = await attach(db_session, two_observers, hero, sample_user)
    denied, _ = await prepare(client, hero, owner, ['Feather Fall'])
    assert denied.status_code == 409, denied.text
    rest_url = f'/game/sessions/{session.id}/rest'
    proposed = await send(client, rest_url, owner, {'request_id': str(uuid4())})
    await send(client, rest_url, guest, {'request_id': str(uuid4()), 'proposal_id': proposed.json()['rest_id']})
    for choice_names in (['Invisibility'], ['Shield'], ['Disguise Self', 'Feather Fall', 'Detect Magic', 'Absorb Elements', '妖火']):
        invalid, _ = await prepare(client, hero, owner, choice_names)
        assert invalid.status_code == 400, invalid.text
    result, body = await prepare(client, hero, owner, ['Feather Fall', 'Disguise Self'])
    assert result.status_code == 200, result.text
    assert result.json()['max_prepared'] == 4 and result.json()['preparation_minutes'] == 2
    assert (await client.patch(f'/characters/{hero.id}/prepared-spells', headers=owner, json=body)).content == result.content
    await db_session.refresh(hero)
    assert set(hero.prepared_spells) == {'易容术', '跌落之羽'} and hero.spell_slots == {'1st': 2}


async def test_artificer_can_cast_the_separate_magic_initiate_source_without_a_tool(
        client, db_session, two_observers, sample_module, sample_user):
    owner = two_observers[3]
    made = await create_artificer(client, db_session, sample_module, sample_user, owner, ['Disguise Self'],
        feats=[{'name': 'Magic Initiate', 'spellcasting_class': 'Sorcerer', 'spell': 'Disguise Self',
                'cantrips': ['Light', 'Mage Hand']}])
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    session, *_ = await attach(db_session, two_observers, hero, sample_user)
    view = await observe(client, session, hero, owner)
    assert {option['resource'] for option in view['disguise_slots']} == {'slot', 'magic_initiate'}
    body = cast_command(view, hero, resource='magic_initiate')
    result = await submit(client, session, owner, body)
    assert (await submit(client, session, owner, body)).content == result.content
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.spell_slots == {'1st': 2} and hero.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert read_gameplay_state(session).adjudication.disguises[hero.id].spell_save_dc == 14


async def test_public_artificer_creation_requires_an_eligible_extra_tool_for_initial_preparation(
        client, db_session, two_observers, sample_module, sample_user):
    owner = two_observers[3]
    catalog = await client.get('/characters/options', headers=owner)
    assert catalog.status_code == 200, catalog.text
    assert '奇械师' in catalog.json()['classes']
    assert 'Artificer' in catalog.json()['spellcaster_classes']
    assert 'Artificer' not in catalog.json()['magic_initiate_spell_options']
    assert 'tinker' not in catalog.json()['artificer_tool_choices']
    assert catalog.json()['artificer_tool_choices']['smith'] == '铁匠工具'
    for invalid in (None, 'tinker', 'forged-tool'):
        denied = await create_artificer(client, db_session, sample_module, sample_user, owner,
            prepared_spells=['Disguise Self'], artificer_tool=invalid)
        assert denied.status_code == 400 and '工匠工具' in denied.text, denied.text
    conflict = await create_artificer(client, db_session, sample_module, sample_user, owner,
        ['Disguise Self'], prepared_spells=[], artificer_tool='smith')
    assert conflict.status_code == 400, conflict.text
    made = await create_artificer(client, db_session, sample_module, sample_user, owner,
        prepared_spells=['Disguise Self'], artificer_tool='smith')
    assert made.status_code == 200, made.text
    hero = await db_session.get(Character, made.json()['id'])
    assert not hero.known_spells and hero.prepared_spells == ['易容术']
    assert set(hero.tool_proficiencies) == {"Thieves' Tools", "Tinker's Tools", "Smith's tools"}
    assert any(item.get('name') == "Thieves' Tools" for item in hero.equipment['gear'])
    assert not any(item.get('name') == "Smith's tools" for item in hero.equipment['gear'])
