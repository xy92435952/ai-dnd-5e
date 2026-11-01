"""Inventory events invalidate contact before the outer revision is committed."""
from copy import deepcopy

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Character, Session
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_long_casting_player import player_cast, body, view, post  # noqa: F401
from tests.integration.test_mending_perception import arrange
from tests.integration.test_mending_precontact import touch
from tests.integration.test_stoneskin import fighter_battle, internal_stoneskin  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('event', ['sell', 'potion', 'shield'])
@pytest.mark.parametrize('rollback', [False, True])
async def test_real_inventory_mutation_clears_contact_before_commit(client, db_session, player_cast, event, rollback):
    from api.character_inventory_shop import sell_character_item
    from api.character_inventory_use_item import use_character_item
    from api.character_inventory_equipment import update_character_equipment
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    item = deepcopy(peer.equipment['gear'][0])
    if event == 'potion':
        item.update(name='Healing Potion', cost=50, consumable=True, effect='heal')
        peer.equipment = {'gear': [item]}
    elif event == 'shield':
        item.update(name='Shield', equipped=True, ac_bonus=2, cost=10)
        peer.equipment = {'shield': item}
    else:
        item.update(name='Dagger', equipped=False, cost=2, damage='1d4', type='simple_melee', properties=['thrown(20/60)'])
        peer.equipment = {'weapons': [item], 'gold': 0}
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    assert read_gameplay_state(s).adjudication.mending_contacts
    original = deepcopy((s.game_state, peer.equipment, peer.hp_current))
    db_session.info['character_mutation_deferred_commit'] = True
    try:
        if event == 'sell':
            await sell_character_item(db=db_session, character_id=peer.id, item_name='Dagger', item_category='weapon', item_index=0)
        elif event == 'potion':
            await use_character_item(db=db_session, character_id=peer.id, item_name='Healing Potion')
        else:
            await update_character_equipment(db=db_session, character_id=peer.id, item_name='Shield', item_category='shield', equip=False)
            await update_character_equipment(db=db_session, character_id=peer.id, item_name='Shield', item_category='shield', equip=True)
        assert not read_gameplay_state(s).adjudication.mending_contacts
        if rollback:
            await db_session.rollback()
            for entity in (s, peer): await db_session.refresh(entity)
            assert (s.game_state, peer.equipment, peer.hp_current) == original
        else:
            await db_session.commit()
            async with AsyncSession(bind=db_session.bind) as fresh:
                saved = await fresh.get(Session, s.id)
                assert not read_gameplay_state(saved).adjudication.mending_contacts
    finally:
        db_session.info.pop('character_mutation_deferred_commit', None)


@pytest.mark.parametrize('legacy_save', [False, True])
async def test_throw_preview_actual_payment_and_real_recovery_have_distinct_effects(client, db_session, player_cast, legacy_save):
    from types import SimpleNamespace
    from services.combat_ammunition_service import consume_attack_weapon_resource
    from services.combat_thrown_recovery_service import record_recoverable_thrown_weapon
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    item = {**peer.equipment['gear'][0], 'name': 'Dagger', 'equipped': True,
        'damage': '1d4', 'type': 'simple_melee', 'properties': ['thrown(20/60)']}
    peer.equipment = {'weapons': [item]}
    peer.is_player, peer.user_id = True, c.user_id
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    saved = deepcopy(s.game_state)
    preview = SimpleNamespace(equipment=deepcopy(peer.equipment), class_resources={})
    consume_attack_weapon_resource(preview, is_ranged=True)
    assert s.game_state == saved and peer.equipment['weapons']
    use = consume_attack_weapon_resource(peer, is_ranged=True, **({} if legacy_save else {'session': s}))
    assert bool(read_gameplay_state(s).adjudication.mending_contacts) == legacy_save
    # The old-save branch intentionally omits the new event to model a save
    # made before this change; real recovery must invalidate that legacy record.
    s.game_state = record_recoverable_thrown_weapon(s.game_state, character_id=peer.id,
        character_name=peer.name, weapon_resource=use.to_dict())
    flag_modified(s, 'game_state')
    await db_session.commit()
    url = f'/game/combat/{s.id}/recover-thrown-weapons'
    response = await client.post(url, headers=h, json={'character_id': peer.id})
    assert response.status_code == 200, response.text
    assert len(response.json()['recovered']) == 1
    await db_session.refresh(s)
    await db_session.refresh(peer)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    assert [x['instance_id'] for x in peer.equipment['weapons']] == ['key-1']
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    prepared = deepcopy(read_gameplay_state(s).adjudication.mending_contacts)
    replay = await client.post(url, headers=h, json={'character_id': peer.id})
    assert replay.status_code == 200 and replay.json()['recovered'] == []
    await db_session.refresh(s)
    assert read_gameplay_state(s).adjudication.mending_contacts == prepared


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('consumed', [False, True])
async def test_real_material_plan_only_invalidates_consumed_item(client, db_session, player_cast, active, consumed):
    from services.spell_material_service import plan_spell_material, pay_spell_material
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    item = {**peer.equipment['gear'][0], 'name': 'Diamond Dust (100 gp)' if consumed else 'Cured Leather'}
    peer.equipment, peer.char_class = {'gear': [item]}, 'Wizard'
    spell = {'name_en': 'Stoneskin' if consumed else 'Mage Armor', 'level': 4 if consumed else 1}
    await db_session.commit()
    casting_id = None
    if active:
        result = await post(client, s, h, 'start', body(c, await view(client, s, c, h), spell_name='Mending', target=target))
        casting_id = result['casting_id']
    else:
        await touch(client, player_cast, target)
    await db_session.refresh(s)
    def contacts():
        state = read_gameplay_state(s).adjudication
        return state.long_castings[casting_id].execution.contacts if active else state.mending_contacts
    saved = deepcopy(s.game_state)
    plan = plan_spell_material(peer, spell)
    assert plan and s.game_state == saved and contacts()
    pay_spell_material(peer, plan, session=s)
    assert bool(contacts()) == (not consumed)
    await db_session.commit()
    await db_session.refresh(s)
    assert bool(contacts()) == (not consumed)


async def test_equipment_bulk_reordering_gold_and_charges_preserve_contact(client, db_session, player_cast):
    from api.character_inventory_equipment import update_character_equipment_bulk
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    peer.equipment = {**peer.equipment, 'gold': 10, 'gear': [*peer.equipment['gear'], {'name': 'Rope'}]}
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    before = deepcopy(read_gameplay_state(s).adjudication.mending_contacts)
    equipment = deepcopy(peer.equipment)
    equipment['gear'].reverse()
    equipment['gear'][1]['charges'] = 2
    equipment['gold'] = 12
    await update_character_equipment_bulk(db=db_session, character_id=peer.id, equipment=equipment)
    assert read_gameplay_state(s).adjudication.mending_contacts == before
    equipment = {**equipment, 'gear': []}
    await update_character_equipment_bulk(db=db_session, character_id=peer.id, equipment=equipment)
    assert not read_gameplay_state(s).adjudication.mending_contacts


@pytest.mark.parametrize('active', [False, True])
async def test_enemy_throw_does_not_restore_contact_when_inventory_is_persisted(client, db_session, player_cast, active):
    from services.combat_enemy_weapon_service import consume_enemy_weapon
    from tests.integration.test_mending_targets import scene
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    item = {**peer.equipment['gear'][0], 'name': 'Dagger', 'equipped': True,
        'damage': '1d4', 'type': 'simple_melee', 'properties': ['thrown(20/60)']}
    peer.equipment = {}
    enemy = {'id': 'thrower', 'name': 'Thrower', 'hp_current': 10, 'conditions': [],
        'class_resources': {}, 'equipment': {'weapons': [item]}}
    s.game_state = {**s.game_state, 'enemies': [enemy]}
    scene(s, c, {'thrower': {'x': 6, 'y': 5}})
    await db_session.commit()
    casting_id = None
    if active:
        result = await post(client, s, h, 'start', body(c, await view(client, s, c, h), spell_name='Mending', target=target))
        casting_id = result['casting_id']
    else:
        await touch(client, player_cast, target)
    await db_session.refresh(s)
    result = consume_enemy_weapon(s, deepcopy(s.game_state['enemies'][0]),
        {'name': 'Dagger', 'type': 'ranged', '_physical_weapon': item})
    assert result['consumed'] and s.game_state['enemies'][0]['equipment']['weapons'] == []
    state = read_gameplay_state(s).adjudication
    assert not (state.long_castings[casting_id].execution.contacts if active else state.mending_contacts)
    assert s.game_state['thrown_weapon_recovery_pool']['items'][0]['item']['instance_id'] == 'key-1'


@pytest.mark.parametrize('two_stage', [False, True])
async def test_actual_spell_payment_invalidates_contact_without_revision_fallback(
        client, db_session, fighter_battle, internal_stoneskin, monkeypatch, two_stage):
    from services import mending_contact_service
    from tests.integration.test_stoneskin import prepare, friend
    from tests.integration.test_mending_executor import equip
    from services.long_casting_clock_service import enter_combat_clock
    s, caster, combat, h = fighter_battle
    url, request = await prepare(db_session, fighter_battle)
    observer = await friend(db_session, fighter_battle)
    equip(observer)
    damage = deepcopy(observer.equipment['gear'][-1]['physical_damage'])
    caster.equipment = {**caster.equipment, 'gear': [{'name': 'Diamond Dust (100 gp)',
        'instance_id': 'contact-dust', 'quantity': 1, 'exposed': True, 'physical_damage': damage}]}
    combat.turn_order = [{'character_id': observer.id, 'is_player': True}, *combat.turn_order]
    combat.current_turn_index = 0
    enter_combat_clock(s, combat)
    await db_session.commit()
    touch_request, _ = await touch(client, (s, observer, h), {'item_id': 'contact-dust', 'break_id': 'split'})
    await db_session.refresh(s)
    await db_session.refresh(combat)
    assert read_gameplay_state(s).adjudication.mending_contacts
    combat.current_turn_index = 1
    await db_session.commit()
    request['expected_turn_token'] = f'1:1:{caster.id}'
    async def no_fallback(db, session):
        return False
    # Prove the actual payment event, independently of final-snapshot cleanup.
    monkeypatch.setattr(mending_contact_service, 'sync_contacts', no_fallback)
    endpoint = '/spell'
    if two_stage:
        pending = await client.post(url + '/spell-roll', headers=h, json=request)
        assert pending.status_code == 200, pending.text
        await db_session.refresh(s)
        assert read_gameplay_state(s).adjudication.mending_contacts
        request = {'pending_spell_id': pending.json()['pending_spell_id']}
        endpoint = '/spell-confirm'
    response = await client.post(url + endpoint, headers=h, json=request)
    assert response.status_code == 200, response.text
    for entity in (s, caster): await db_session.refresh(entity)
    assert not read_gameplay_state(s).adjudication.mending_contacts
    assert not caster.equipment['gear'] and caster.spell_slots['4th'] == 1
    before = deepcopy((s.game_state, caster.equipment, caster.spell_slots))
    replay = await client.post(url + endpoint, headers=h, json=request)
    assert replay.status_code == 200 and replay.json() == response.json()
    for entity in (s, caster): await db_session.refresh(entity)
    assert (s.game_state, caster.equipment, caster.spell_slots) == before
    await post(client, s, h, 'touch', touch_request)
    await db_session.refresh(s)
    assert not read_gameplay_state(s).adjudication.mending_contacts


async def test_legacy_shield_flag_normalization_does_not_fake_a_physical_move(client, db_session, player_cast):
    from api.character_inventory_equipment import update_character_equipment_bulk
    s, c, h = player_cast
    target = await arrange(db_session, s, c, 'peer')
    peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
    peer.equipment = {'shield': {**peer.equipment['gear'][0], 'name': 'Shield', 'ac_bonus': 2}}
    await db_session.commit()
    await touch(client, player_cast, target)
    await db_session.refresh(s)
    before = deepcopy(read_gameplay_state(s).adjudication.mending_contacts)
    equipment = {**peer.equipment, 'shield': {**peer.equipment['shield'], 'equipped': True}}
    await update_character_equipment_bulk(db=db_session, character_id=peer.id, equipment=equipment)
    assert read_gameplay_state(s).adjudication.mending_contacts == before
    equipment = {**equipment, 'shield': {**equipment['shield'], 'equipped': False}}
    await update_character_equipment_bulk(db=db_session, character_id=peer.id, equipment=equipment)
    assert not read_gameplay_state(s).adjudication.mending_contacts
