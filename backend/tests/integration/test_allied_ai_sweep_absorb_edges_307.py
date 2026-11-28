"""Native parent-receipt and lethal boundaries for delegated AI Sweeping Attack."""
from copy import deepcopy

import pytest

from services import combat_hit_maneuver_service
from services.ai_counterspell_service import identity
from services.character_control_service import set_character_control
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import enemy_absorb_payment_choice
from tests.integration.test_ai_battle_master import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ai_sweeping import setup_sweep
from tests.integration.test_incoming_rebuke_enemy_absorb_233 import add_counter_guest
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration
ROLLS = [(20, 15), (8, 6), (8, 5), (20, 14), (8, 4)]


@pytest.mark.parametrize('defense', ['decline', 'counterspell'])
@pytest.mark.parametrize('scenario', ['lethal', 'two-absorbers', 'lethal-shield', 'primary-absorb-secondary-shield'])
async def test_allied_sweep_absorb_edges(
    client, db_session, maneuver_battle, recorded_dice, monkeypatch, scenario, defense,
):
    session, combat, hero, actor, host, _, _ = maneuver_battle
    url, ai, planner = await setup_sweep(db_session, maneuver_battle, monkeypatch, level=5)
    ai['combat_id'] = str(combat.id)
    set_character_control(session, actor, user_id=session.user_id)
    await db_session.commit()

    async def post(endpoint, headers, payload):
        response = await client.post(endpoint, headers=headers, json=payload)
        assert response.status_code == 200, (endpoint, response.status_code, response.text)
        return response.json()

    delegated = await post(f'/game/sessions/{session.id}/characters/{actor.id}/controller',
        host, {'kind': 'ai', 'policy': 'assist'})
    assert delegated['controller']['kind'] == 'ai'
    await db_session.refresh(session)
    observer, guest = await add_counter_guest(db_session, session, combat, hero, position=4)
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 4, 'y': 5}}
    rows = {row['character_id']: row for row in combat.turn_order}
    combat.turn_order = [rows[key] for key in ('target', observer.id, actor.id, hero.id, 'second')]
    actor.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee', 'equipped': True,
        'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    actor.fighting_style = 'Defense'
    enemies = deepcopy(session.game_state['enemies'])
    primary, secondary = enemies
    lethal = scenario.startswith('lethal')
    shield = scenario.endswith('shield')
    if shield:
        monkeypatch.setattr(combat_hit_maneuver_service, 'ENEMY_SWEEP_SHIELD_POLICY', True)
    if lethal:
        primary['hp_current'], secondary['hp_current'] = 1, 3
    else:
        save_turn_state(combat, 'target', {**get_turn_state(combat, 'target'), 'reaction_used': False})
    for enemy in ([secondary] if lethal else enemies):
        spell = 'Shield' if shield and enemy is secondary else 'Absorb Elements'
        enemy.update(char_class='Wizard', level=5, known_spells=[spell], prepared_spells=[spell],
            spell_slots={'1st': 1}, equipment={}, class_resources={}, conditions=[])
    if shield:
        secondary['derived']['ac'] = 20
    session.game_state = {**session.game_state, 'enemies': enemies, 'companion_ids': [actor.id, observer.id]}
    await db_session.commit()
    if not shield:
        assert enemy_absorb_payment_choice(session, combat, secondary, [{'damage_type': 'fire', 'damage': 5}])
    if not lethal:
        assert enemy_absorb_payment_choice(session, combat, primary, [{'damage_type': 'fire', 'damage': 9}])
    dice, rolls = recorded_dice
    dice(d20=[15, 14], damage=[6, 5, 4])

    async def persist():
        for item in (session, actor, observer):
            await db_session.refresh(item)
        foes = {enemy['id']: enemy for enemy in session.game_state['enemies']}
        return foes['target'], foes['second']

    async def ai_turn():
        return await post(url + '/ai-turn', host, ai)

    async def current_prompt(caster):
        response = await client.get(url, headers=guest)
        assert response.status_code == 200, response.text
        prompt = response.json()['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == caster and prompt['spell_level'] == 1
        raw = combat_receipt(session, identity(str(combat.id), ai['expected_turn_token'])).response
        assert raw['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
        return prompt

    async def react(command):
        return await post(url + '/reaction', guest, command)

    first = await ai_turn()
    primary, secondary = await persist()
    assert first.get('pending_counterspell') and not first.get('combat_over'), (
        scenario, defense, first.get('damage'), primary['hp_current'], secondary['hp_current'], rolls)
    assert rolls == ROLLS[:len(rolls)] and len(rolls) in ({3} if lethal else {2, 3})
    assert (primary['hp_current'], secondary['hp_current']) == ((0, 3) if lethal else (100, 30))
    assert await ai_turn() == first
    if lethal:
        prompt = await current_prompt('second')
    else:
        assert primary['spell_slots'] == {'1st': 0} and secondary['spell_slots'] == {'1st': 1}
        prompt = await current_prompt('target')
        original_decision = choice(observer, combat, prompt, 'decline')
        first_child = await react(original_decision)
        primary, secondary = await persist()
        assert first_child.get('pending_counterspell') and not first_child.get('combat_over')
        assert (primary['hp_current'], secondary['hp_current']) == (96, 30)
        assert primary['spell_slots'] == secondary['spell_slots'] == {'1st': 0}
        await db_session.refresh(combat)
        assert all(get_turn_state(combat, name)['reaction_used'] for name in ('target', 'second'))
        assert observer.spell_slots == {'3rd': 1} and rolls == ROLLS[:3]
        waiting = await ai_turn()
        assert waiting['pending_counterspell'] and await ai_turn() == waiting
        prompt = await current_prompt('second')
        assert prompt['pending_reaction_id'] != original_decision['pending_reaction_id']
        first_again = await react(original_decision)
        assert (first_again.get('reaction_prompt') or {}).get('pending_reaction_id') != original_decision['pending_reaction_id']
        assert await persist() == (primary, secondary) and rolls == ROLLS[:3]

    command = choice(observer, combat, prompt, defense, **({'spell_slot_level': 3} if defense == 'counterspell' else {}))
    settled = await react(command)
    assert not settled.get('pending_counterspell')
    primary, secondary = await persist()
    sweep_damage = 5 if defense == 'counterspell' else 0 if shield else 2
    secondary_hp = max(0, (3 if lethal else 30) - sweep_damage)
    assert secondary['hp_current'] == secondary_hp and secondary['spell_slots'] == {'1st': 0}
    assert observer.spell_slots == {'3rd': int(defense == 'decline')} and rolls == ROLLS[:3]
    terminal = await ai_turn()
    primary, secondary = await persist()
    assert terminal['damage'] == (9 if lethal else 7)
    assert terminal['combat_over'] is (lethal and defense == 'counterspell')
    assert primary['hp_current'] == (0 if lethal else 93) and secondary['hp_current'] == secondary_hp
    assert terminal['sweeping_attack']['damage_roll']['rolls'] == [5]
    assert terminal['sweeping_attack']['total_damage'] == sweep_damage
    if shield:
        assert terminal['sweeping_attack']['enemy_shield']['outcome'] == ('countered' if sweep_damage else 'resolved')
    assert await ai_turn() == terminal
    assert planner.await_count == 1 and actor.class_resources['superiority_dice_remaining'] == 2
    assert rolls == ROLLS[:3] if lethal else rolls == ROLLS
    assert not (await react(command)).get('pending_counterspell')
    if not lethal:
        original_final = await react(original_decision)
        assert not original_final.get('pending_counterspell') and not original_final.get('reaction_prompt')
    assert await persist() == (primary, secondary)
