"""Native Shield choices preserve the hit, selected resource and cast visibility."""
import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_KEY
from tests.integration.test_active_hit_confirmation import hit_battle  # noqa: F401
from tests.integration.test_active_protection import active_battle, incoming_battle, protection_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_magic_initiate_shield_185 import equip_feat
from tests.integration.test_magic_missile_shield import missile_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import choice, shield_battle, start  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import only_enemy_counter, recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def configure_observer(session, ward, *, hands_occupied=False):
    ward.char_class, ward.subclass, ward.level = 'Sorcerer', 'Draconic Bloodline', 7
    ward.class_resources = {**(ward.class_resources or {}),
        'metamagic_known': ['subtle', 'quickened'], 'sorcery_points': 7}
    ward.equipment = ({'weapons': [{'name': 'Dagger', 'equipped': True}],
        'gear': [{'name': 'Torch', 'held': True}]} if hands_occupied else {})
    ward.conditions = ['silenced'] if hands_occupied else []
    set_character_control(session, ward, user_id=session.user_id)


async def request(client, url, headers, body=None, *, status=200):
    result = await (client.get(url, headers=headers) if body is None else client.post(url, headers=headers, json=body))
    assert result.status_code == status, result.text
    return result.json()


@pytest.mark.parametrize('mode', ['ordinary', 'subtle', 'subtle-occupied'])
async def test_weapon_shield_keeps_selected_slot_and_only_ordinary_cast_is_countered(
        client, db_session, hit_battle, recorded_dice, mode):
    session, _, combat, headers, ward, _, origin = hit_battle
    blocked_components = mode == 'subtle-occupied'
    subtle = mode != 'ordinary'
    configure_observer(session, ward, hands_occupied=blocked_components)
    ward.spell_slots = {'1st': 1, '2nd': 1}
    enemy_id = await only_enemy_counter(db_session, session, combat, point={'x': 6, 'y': 4})
    dice, rolls = recorded_dice
    dice(d20=[10])
    url = f'/game/combat/{session.id}'

    opened = await request(client, url + '/attack-roll', headers, origin)
    assert opened['hit'] and opened['pending_defense']
    prompt = (await request(client, url, headers))['turn_states'][ward.id]['pending_attack_reaction']
    options = {item.get('metamagic') for item in prompt['options']
        if item['type'] == 'shield' and item.get('spell_slot_level') == 2}
    assert options == ({'subtle'} if blocked_components else {None, 'subtle'})
    body = {**choice(ward, combat, prompt), 'spell_slot_level': 2}
    if blocked_components:
        await request(client, url + '/reaction', headers, body, status=409)
        await db_session.refresh(ward)
        assert ward.spell_slots == {'1st': 1, '2nd': 1} and ward.class_resources['sorcery_points'] == 7
    if subtle:
        body['metamagic'] = 'subtle'
    result = await request(client, url + '/reaction', headers, body)
    effect = result['reaction_effect']
    assert effect['slot_used'] == '2nd' and effect['slot_level'] == 2
    assert bool(effect.get('counterspelled')) is not subtle
    assert effect['hit_blocked'] is subtle
    assert effect.get('metamagic') == ('subtle' if subtle else None)
    assert effect.get('sorcery_points_paid', 0) == int(subtle)
    assert await request(client, url + '/reaction', headers, body) == result
    changed = {**body, 'metamagic': None if subtle else 'subtle'}
    await request(client, url + '/reaction', headers, changed, status=409)
    root = await request(client, url + '/attack-roll', headers, origin)
    assert root['hit'] is not subtle and not root['pending_defense']
    assert root['attack_total'] == opened['attack_total'] and root['d20'] == opened['d20'] == 10

    await db_session.refresh(ward)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    enemy = next(item for item in session.game_state['enemies'] if item['id'] == enemy_id)
    assert enemy['spell_slots'] == {'3rd': int(subtle)}
    assert ward.hp_current == 30 and ward.spell_slots == {'1st': 1, '2nd': 0}
    assert ward.class_resources['sorcery_points'] == 7 - int(subtle)
    assert ('shield_spell' in ward.conditions) is subtle
    assert get_turn_state(combat, ward.id)['reaction_used']
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert rolls == [(20, 10)]


async def test_missile_shield_can_pay_an_actual_magic_initiate_use_and_one_point(
        client, db_session, missile_battle, recorded_dice):
    session, caster, combat, headers, _, ward = missile_battle
    equip_feat(ward)
    configure_observer(session, ward, hands_occupied=True)
    ward.spell_slots = {'2nd': 1}
    await db_session.commit()
    dice, rolls = recorded_dice
    dice(damage=[3])

    url, confirm, waiting = await start(client, missile_battle)
    assert waiting['pending_defense']
    prompt = (await request(client, url, headers))['turn_states'][ward.id]['pending_attack_reaction']
    feat, = [item for item in prompt['options'] if item.get('shield_source') == 'magic_initiate']
    assert feat['metamagic'] == 'subtle' and feat.get('spell_slot_level') is None
    body = {**choice(ward, combat, prompt), 'shield_source': 'magic_initiate', 'metamagic': 'subtle'}
    result = await request(client, url + '/reaction', headers, body)
    effect = result['reaction_effect']
    assert (effect['slot_used'], effect['slot_level'], effect['resource_source']) == (None, 1, 'magic_initiate')
    assert effect['spell_blocked'] and effect['sorcery_points_paid'] == 1
    assert result['damage'] == 0 and result['dice_result']['attack'] is None
    assert await request(client, url + '/reaction', headers, body) == result
    terminal = await request(client, url + '/spell-confirm', headers, confirm)
    assert terminal['damage'] == 0 and not terminal.get('pending_defense')
    await db_session.refresh(ward)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 and ward.concentration == 'Bless'
    assert ward.spell_slots == {'2nd': 1} and caster.spell_slots == {'1st': 2, '4th': 2}
    assert ward.class_resources[MAGIC_INITIATE_RESOURCE_KEY] == 0
    assert ward.class_resources['sorcery_points'] == 6
    assert get_turn_state(combat, ward.id)['reaction_used'] and rolls == []
