"""Carry a native third-caster learning decision into actual Disguise Self casts."""
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import Character, SessionMember
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_ai_illusions import command as ai_command, pick
from tests.integration.test_combat_disguise import command, open_battle
from tests.integration.test_combat_minor_illusion import send
from tests.integration.test_exploration_disguise import cast_command, submit
from tests.integration.test_exploration_illusion_interaction import observe, two_observers  # noqa: F401
from tests.integration.test_exploration_narrative_cantrips import cantrip_scene, endpoint  # noqa: F401
from tests.integration.test_ready_illusions import choice, declaration, end_turn, movement, waiting_choice

pytestmark = pytest.mark.integration


async def create_third_caster(client, db, module, user, auth, cls):
    module.user_id = user.id
    await db.commit()
    fighter = cls == 'Fighter'
    initial = ['魔法飞弹', '护盾', '灼热之手'] if fighter else ['睡眠', '七彩喷射', '魔法飞弹']
    free = ['护盾'] if fighter else ['魔法飞弹']
    body = {'module_id': module.id, 'name': f'{cls} disguise source', 'race': 'Human', 'char_class': cls,
        'subclass': 'Eldritch Knight' if fighter else 'Arcane Trickster', 'level': 3,
        'ability_scores': {'str': 12, 'dex': 14, 'con': 14, 'int': 16, 'wis': 8, 'cha': 18},
        'known_spells': initial, 'unrestricted_spells': free,
        'cantrips': ['法师之手', '火焰射线'] if fighter else ['法师之手', '火焰射线', '光明术']}
    if fighter:
        body['fighting_style'] = 'Defense'
    result = await client.post('/characters/create', headers=auth, json=body)
    assert result.status_code == 200, result.text
    hero = await db.get(Character, result.json()['id'])
    assert hero.known_spells == initial
    assert hero.class_resources['third_caster_unrestricted_spells'] == free
    return hero


async def learn_disguise(client, db, hero, auth):
    fighter = hero.char_class == 'Fighter'
    url = f'/characters/{hero.id}/level-up'
    body = {'expected_level': 3, 'request_id': str(uuid4()), 'use_average_hp': True,
        'learned_spells': ['魔法护甲'] if fighter else ['塔莎狂笑术']}
    denied = await client.post(url, headers=auth, json={**body, 'spell_replacements': [{
        'old_spell': '魔法飞弹' if fighter else '睡眠', 'new_spell': '易容术' if fighter else '魔法护甲',
    }]})
    assert denied.status_code == 400 and '受限学派' in denied.text, denied.text
    body['spell_replacements'] = [{'old_spell': 'Shield' if fighter else 'Sleep', 'new_spell': 'Disguise Self'}]
    response = await client.post(url, headers=auth, json=body)
    assert response.status_code == 200, response.text
    assert (await client.post(url, headers=auth, json=body)).content == response.content
    await db.refresh(hero)
    assert hero.level == 4 and hero.prepared_spells == hero.known_spells and '易容术' in hero.known_spells
    assert hero.class_resources['third_caster_unrestricted_spells'] == (['易容术'] if fighter else ['魔法飞弹'])


async def attach_caster(db, setup, hero, user):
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
    hero.equipment = {}  # The scenario starts with both hands free.
    hero.derived = {**hero.derived, 'spell_ability': 'cha', 'spell_save_dc': 20}
    await db.commit()
    return session, hero, observer, owner, guest


@pytest.mark.parametrize('cls', ['Fighter', 'Rogue'])
@pytest.mark.parametrize('mode', ['exploration', 'battle', 'ready', 'delegated'])
async def test_learned_third_caster_disguise_uses_intelligence_and_pays_once(
        client, db_session, two_observers, sample_module, sample_user, monkeypatch, cls, mode):
    owner = two_observers[3]
    hero = await create_third_caster(client, db_session, sample_module, sample_user, owner, cls)
    await learn_disguise(client, db_session, hero, owner)
    setup = await attach_caster(db_session, two_observers, hero, sample_user)
    session, _, observer, owner, guest = setup
    original_slots = hero.spell_slots['1st']
    if mode == 'exploration':
        view = await observe(client, session, hero, owner)
        assert view['disguise_slots'] == [{'level': 1, 'remaining': original_slots, 'resource': 'slot'}]
        body = cast_command(view, hero)
        result = await submit(client, session, owner, body)
        assert (await submit(client, session, owner, body)).content == result.content
    else:
        combat = await open_battle(client, db_session, setup)
        route = f'/game/combat/{session.id}'
        if mode == 'delegated':
            set_character_control(session, hero, user_id=None, policy='automatic')
            await db_session.commit()
            model, _ = pick(monkeypatch, '一身旅行斗篷')
            body = ai_command(combat)
            result = await send(client, route + '/ai-turn', owner, body)
            assert (await send(client, route + '/ai-turn', owner, body)).content == result.content
            assert model.ainvoke.await_count == 1
        elif mode == 'battle':
            staged = await send(client, route + '/spell-roll', owner, command(hero, combat))
            body = {'pending_spell_id': staged.json()['pending_spell_id']}
            result = await send(client, route + '/spell-confirm', owner, body)
            assert (await send(client, route + '/spell-confirm', owner, body)).content == result.content
        else:
            await send(client, route + '/ready-action', owner, declaration(hero, combat, observer.id, 'disguise'))
            await db_session.refresh(session)
            await db_session.refresh(combat)
            assert not read_gameplay_state(session).adjudication.disguises
            await end_turn(client, route, owner, combat)
            await db_session.refresh(combat)
            moved = await send(client, route + '/move', guest, movement(combat, observer, 3))
            assert moved.json()['pending_movement']
            prompt = await waiting_choice(client, route, owner, hero)
            body = choice(hero, combat, prompt, 'ready_spell')
            result = await send(client, route + '/reaction', owner, body)
            assert (await send(client, route + '/reaction', owner, body)).content == result.content
    await db_session.refresh(session)
    await db_session.refresh(hero)
    effect = read_gameplay_state(session).adjudication.disguises[hero.id]
    assert effect.spell_save_dc == 13 and hero.spell_slots == {'1st': original_slots - 1}


async def test_unauthorized_knight_spell_cannot_borrow_a_slot_from_magic_initiate(
        client, db_session, two_observers, sample_module, sample_user):
    owner = two_observers[3]
    hero = await create_third_caster(client, db_session, sample_module, sample_user, owner, 'Fighter')
    session, *_ = await attach_caster(db_session, two_observers, hero, sample_user)
    hero.known_spells = [*hero.known_spells, 'Disguise Self']
    hero.feats = [{'name': 'Magic Initiate', 'spellcasting_class': 'Sorcerer', 'spell': 'Disguise Self',
        'cantrips': ['Light', 'Mage Hand']}]
    hero.class_resources = {**hero.class_resources, 'magic_initiate_spell_uses_remaining': 1}
    await db_session.commit()
    view = await observe(client, session, hero, owner)
    assert view['disguise_slots'] == [{'level': 1, 'remaining': 1, 'resource': 'magic_initiate'}]
    denied = await client.post(endpoint(session), headers=owner, json=cast_command(view, hero))
    assert denied.status_code == 400, denied.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots == {'1st': 2} and not read_gameplay_state(session).adjudication.disguises
    body = cast_command(view, hero, resource='magic_initiate')
    result = await submit(client, session, owner, body)
    assert (await submit(client, session, owner, body)).content == result.content
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.spell_slots == {'1st': 2} and hero.class_resources['magic_initiate_spell_uses_remaining'] == 0
    assert read_gameplay_state(session).adjudication.disguises[hero.id].spell_save_dc == 14
