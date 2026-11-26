"""Shield admission follows the list confirmed through the preparation endpoint."""
from uuid import uuid4

import pytest

from api.game_routes.campaign import _long_rest_class_resources
from services.character_preparation_service import grant_preparation
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_spell_hit_shield import shield_battle, spell_battle, start  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['legacy', 'confirmed_empty', 'removed_shield', 'outside_window'])
async def test_wizard_shield_after_empty_preparation(
    client, db_session, shield_battle, combat_server_dice, mode,
):
    session, _, _, headers, _, wizard = shield_battle
    if mode != 'legacy':
        session.combat_active = False
        if mode == 'removed_shield':
            wizard.prepared_spells = ['护盾术']
        if mode != 'outside_window':
            state = read_gameplay_state(session)
            grant_preparation(state, wizard, 'long_rest')
            write_gameplay_state(session, state)
        await db_session.commit()
        sheet_url = f'/characters/{wizard.id}'
        request = {
            'prepared_spells': [], 'request_id': str(uuid4()),
            'expected_session_revision': session.session_revision,
        }
        result = await client.patch(sheet_url + '/prepared-spells', headers=headers, json=request)
        assert result.status_code == 200, result.text
        assert result.json()['prepared_spells'] == []
        replay = await client.patch(sheet_url + '/prepared-spells', headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == result.json(), replay.text
        sheet = await client.get(sheet_url, headers=headers)
        assert sheet.status_code == 200 and sheet.json()['prepared_spells'] == [], sheet.text
        assert '_prepared_spells_confirmed' not in sheet.json()['class_resources']
        await db_session.refresh(session)
        await db_session.refresh(wizard)
        if mode == 'removed_shield':
            wizard.class_resources = _long_rest_class_resources(wizard, 'Wizard')
        session.combat_active = True
        await db_session.commit()

    # A normal attack still hits AC 15 with this roll. A Shield can prevent it
    # only when admission finds a spell in the caster's eligible source.
    combat_server_dice(d20=[10], damage=[3])
    _, _, resolved = await start(client, shield_battle)
    waiting = mode in {'legacy', 'outside_window'}
    assert bool(resolved.get('pending_defense')) == waiting
    if not waiting:
        assert resolved['damage'] == 6
    await db_session.refresh(wizard)
    assert wizard.known_spells == ['护盾术'] and wizard.spell_slots == {'1st': 3}
    assert wizard.hp_current == (100 if waiting else 94)
