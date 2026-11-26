"""An eligible NPC Shield can prevent Fire Bolt and Magic Missile before damage."""
import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401


pytestmark = pytest.mark.integration


def capture(case, label, value):
    if directory := os.environ.get('B188_EVIDENCE_DIR'):
        path = Path(directory) / case
        path.mkdir(parents=True, exist_ok=True)
        (path / f'{label}.json').write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8', newline='\n')


async def call(client, case, label, url, headers, payload):
    response = await client.post(url, headers=headers, json=payload)
    capture(case, label, {'url': url, 'request': payload, 'status': response.status_code,
        'raw_response': response.text, 'body': response.json()})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('spell_id,spell_name,level', [
    ('fire-bolt', '火焰射线', 0),
    ('magic-missile', '魔法飞弹', 1),
], ids=['fire-bolt', 'magic-missile'])
async def test_prepared_enemy_wizard_shield_prevents_spell_damage(
    client, db_session, spell_battle, combat_server_dice, monkeypatch, spell_id, spell_name, level,
):
    from services import dnd_dice

    session, caster, combat, headers, command = spell_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 16}
    caster.derived = calc_derived('Wizard', 5, caster.ability_scores)
    caster.cantrips = ['Fire Bolt']
    caster.known_spells = caster.prepared_spells = ['Magic Missile']

    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Prepared Enemy Abjurer', char_class='Wizard', level=5,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1},
        conditions=[], condition_durations={}, equipment={}, class_resources={})
    wizard['derived'] = {**wizard['derived'], 'ac': 15, 'speed': 30}
    target_id = wizard['id']
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, target_id: {'x': 9, 'y': 5}}
    command.update(spell_name=spell_name, spell_level=level, target_ids=[target_id])
    await db_session.commit()
    capture(spell_id, 'before', {'wizard': wizard, 'caster_slots': caster.spell_slots,
        'positions': combat.entity_positions, 'turn_states': combat.turn_states})

    combat_server_dice(d20=[10], damage=[3])
    server_rng = dnd_dice.random.randint
    rolls = []

    def record(low, high):
        result = server_rng(low, high)
        rolls.append([high, result])
        return result

    monkeypatch.setattr(dnd_dice.random, 'randint', record)
    url = f'/game/combat/{session.id}'
    prepared = await call(client, spell_id, 'spell-roll', url + '/spell-roll', headers, command)
    assert not rolls
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 3} and session.game_state['enemies'][0]['hp_current'] == 100
    confirm = {'pending_spell_id': prepared['pending_spell_id']}
    settled = await call(client, spell_id, 'spell-confirm', url + '/spell-confirm', headers, confirm)
    attack = (settled.get('dice_result') or {}).get('attack')
    if spell_id == 'fire-bolt':
        assert attack['d20'] == 10 and 15 <= attack['attack_total'] < 20
        expected_rolls = [[20, 10]]
    else:
        assert attack is None and all(sides != 20 for sides, value in rolls)
        expected_rolls = []
    assert not settled.get('pending_defense') and not settled.get('pending_counterspell')
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    after = next(row for row in session.game_state['enemies'] if row['id'] == target_id)
    before_replay = (deepcopy(after), deepcopy(caster.spell_slots), deepcopy(combat.turn_states), deepcopy(rolls))
    replay = await call(client, spell_id, 'spell-confirm-replay', url + '/spell-confirm', headers, confirm)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert replay == settled
    assert (session.game_state['enemies'][0], caster.spell_slots, combat.turn_states, rolls) == before_replay
    assert caster.spell_slots == {'1st': 3 - level} and combat.turn_states[caster.id]['action_used']
    actual = {'damage': settled['damage'], 'enemy_hp': after['hp_current'], 'enemy_slots': after['spell_slots'],
        'shield_condition': 'shield_spell' in after['conditions'],
        'enemy_reaction_used': bool(combat.turn_states.get(target_id, {}).get('reaction_used')),
        'rolls': rolls}
    expected = {'damage': 0, 'enemy_hp': 100, 'enemy_slots': {'1st': 0}, 'shield_condition': True,
        'enemy_reaction_used': True, 'rolls': expected_rolls}
    capture(spell_id, 'checkpoint', {'actual': actual, 'expected': expected, 'attack': attack,
        'caster_slots': caster.spell_slots, 'replay_equal': replay == settled})
    assert actual == expected
