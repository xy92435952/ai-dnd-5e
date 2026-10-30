"""Typed effects and Ready concentration survive catalog changes after payment."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_absorb_elements_service import apply_absorb_elements_state, _instances
from services.combat_core_spell_service import apply_core_spell
from services.mage_armor_service import apply_mage_armor
from services.spell_reference_service import SpellReferenceIndex
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_saved_spell_identity import historical_record
from tests.unit.test_effect_spell_identity import rename

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('english', ['Mage Armor', 'Sleep', 'Shield', 'Absorb Elements'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('legacy', [False, True])
async def test_typed_effect_reload_dispel_and_receipt(client, db_session, shield_battle,
        monkeypatch, english, removed, legacy):
    from tests.integration.test_dispel_magic import setup
    from services.dnd_rules import get_effective_derived
    session, caster, combat, headers, _, ward = shield_battle
    url, body, roller = await setup(db_session, shield_battle[:4], monkeypatch)
    ward.conditions = ['fire_resistance']
    ward.condition_durations = {}
    ward.hp_current = 12
    baseline = get_effective_derived(ward)['ac']
    local = SpellReferenceIndex().canonical(english)
    if english == 'Mage Armor':
        apply_mage_armor(ward, caster.id, spell_level=5)
        if legacy:
            ward.condition_durations['mage_armor']['spell_name'] = local
    elif english == 'Sleep':
        await apply_core_spell(db_session, kind='sleep', caster_id=caster.id,
            spell_level=5, enemies=[], target_ids=[ward.id], session=session,
            roller=lambda _: {'total': 40, 'rolls': [8] * 5})
        if legacy:
            ward.condition_durations['magical_sleep']['spell_name'] = local
    elif english == 'Shield':
        ward.conditions += ['shield_spell']
        ward.condition_durations = {'shield_spell': {'rounds': 1, 'spell_level': 5}}
        if not legacy:
            ward.condition_durations['shield_spell'].update(spell_name='Shield', source_id=ward.id)
    elif legacy:
        # Older untimed riders have no proof of owning a resistance condition.
        ward.conditions += ['cold_resistance']
        ward.class_resources = {**ward.class_resources, 'absorb_elements': {
            'damage_type': 'cold', 'damage_dice': '5d6', 'slot_level': 5}}
    else:
        apply_absorb_elements_state(ward, 'fire', 2, combat=combat)
        apply_absorb_elements_state(ward, 'cold', 5, combat=combat)
    await db_session.commit()
    if removed:
        monkeypatch.delitem(SPELL_REGISTRY, local)
    else:
        rename(monkeypatch, english, '重载后的' + english)
    before = deepcopy((ward.conditions, ward.condition_durations, ward.class_resources))
    assert (await client.get(url, headers=headers)).status_code == 200
    await db_session.refresh(ward)
    assert (ward.conditions, ward.condition_durations, ward.class_resources) == before
    body['target_id'] = ward.id
    proposal = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert proposal.status_code == 200, proposal.text
    command = {'pending_spell_id': proposal.json()['pending_spell_id']}
    result = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert roller.call_count == 1  # The two absorb instances keep their own levels.
    assert (await client.post(url + '/spell-confirm', headers=headers, json=command)).json() == result.json()
    assert roller.call_count == 1
    for obj in (ward, caster, session, combat):
        await db_session.refresh(obj)
    assert caster.spell_slots['3rd'] == 2
    assert ward.hp_current == 12 and ward.spell_slots == {'1st': 3}
    expected = ['fire_resistance']
    if english == 'Sleep':
        expected += ['prone']
    if english == 'Absorb Elements' and legacy:
        expected += ['cold_resistance']
    assert ward.conditions == expected
    assert ward.condition_durations == {} and not _instances(ward)
    assert get_effective_derived(ward)['ac'] == baseline
    assert session.game_state['enemies'][0]['conditions'] == ['blessed']


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('rename_at', ['held', 'save'])
async def test_ready_release_retains_effect_identity_until_end(client, db_session, shield_battle,
        combat_server_dice, combat_turn_intent, monkeypatch, caster_kind, legacy, rename_at):
    from tests.integration.test_banishment_ready_saves import setup
    from tests.ready_trigger_helpers import post_with_ready_release
    from services.combat_banishment_service import advance_banishments, LEDGER_KEY
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    from sqlalchemy.orm.attributes import flag_modified
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await setup(client, db_session, shield_battle, monkeypatch,
        combat_turn_intent, caster_kind=caster_kind)
    if legacy:
        await historical_record(db_session, combat, source, 'ready_action')
    await db_session.refresh(combat)
    original = deepcopy(combat.turn_states[source]['ready_action'])
    combat_server_dice(d20=[2])
    if rename_at == 'held':
        rename(monkeypatch, 'Banishment', '重载后放逐')
    waiting = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    if rename_at == 'save':
        rename(monkeypatch, 'Banishment', '重载后放逐')
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
    for obj in (caster, ward, session, combat):
        await db_session.refresh(obj)
    actor = caster if caster_kind == 'character' else session.game_state['enemies'][0]
    concentration = actor.concentration if caster_kind == 'character' else actor['concentration']
    resources = actor.class_resources if caster_kind == 'character' else actor['class_resources']
    assert concentration == original['spell_name']
    assert resources['_concentration_instance']['spell_identity']['spell_id'] == '5e_2014:spell:banishment'
    assert ward.id not in combat.entity_positions
    assert caster.spell_slots['4th'] == (1 if caster_kind == 'character' else 2)
    assert ward.class_resources['indomitable_remaining'] == 1
    monkeypatch.delitem(SPELL_REGISTRY, '重载后放逐')
    assert await advance_banishments(db_session, session=session, combat=combat) == []
    await db_session.commit()
    before = deepcopy(combat.grid_data)
    assert (await client.get(url, headers=headers)).status_code == 200
    await db_session.refresh(combat)
    assert combat.grid_data == before
    if caster_kind == 'character':
        command = {'character_id': caster.id, 'combat_id': combat.id, 'request_id': str(uuid4())}
        ended = await client.post(url + '/concentration/end', headers=headers, json=command)
        assert ended.status_code == 200, ended.text
        assert (await client.post(url + '/concentration/end', headers=headers, json=command)).json() == ended.json()
    else:
        await set_concentration_with_cleanup(db_session, session, actor, None, caster_id=source)
        state = deepcopy(session.game_state)
        state['enemies'] = [actor if e['id'] == source else e for e in state['enemies']]
        session.game_state = state
        flag_modified(session, 'game_state')
        await db_session.commit()
    for obj in (caster, ward, session, combat):
        await db_session.refresh(obj)
    assert ward.id in combat.entity_positions and 'incapacitated' not in ward.conditions
    assert all(t['status'] == 'returned' for c in combat.grid_data[LEDGER_KEY]['casts'].values() for t in c['targets'].values())
    slots = deepcopy(caster.spell_slots)
    replay = await client.post(url + '/move', headers=headers, json=move)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(caster)
    assert caster.spell_slots == slots
