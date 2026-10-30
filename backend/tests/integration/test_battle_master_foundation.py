from tests.level_up_helpers import level_up_intent
import pytest
import asyncio
from sqlalchemy import select

from api.auth import create_token
from models import Character, CombatState, GameLog
from services.dnd_rules import calc_derived
from services.game_combat_setup_service import init_combat

pytestmark = pytest.mark.integration
SCORES = dict(str=14, dex=14, con=14, int=14, wis=14, cha=14)


@pytest.mark.parametrize('selected', [None, ['rally', 'feinting', 'lunging']])
async def test_student_tool_persists_through_http_creation_and_cannot_be_respecced(client, db_session, sample_module, sample_user, selected):
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    response = await client.post('/characters/create', headers=headers, json={'module_id': sample_module.id,
        'name': 'Artisan', 'race': 'Human', 'char_class': 'Fighter', 'subclass': 'Battle Master', 'level': 3,
        'ability_scores': SCORES, 'feature_choices': {'student_of_war_tool': 'weaver'},
        **({'maneuver_choices': selected} if selected is not None else {})})
    assert response.status_code == 200, response.text
    character = response.json()
    actor = await db_session.get(Character, character['id'])
    assert actor.class_resources['maneuvers_known'] == (selected or ['precision', 'trip', 'disarm'])
    assert '织布工具' in actor.tool_proficiencies and '铁匠工具' not in actor.tool_proficiencies
    invalid = await client.post(f'/characters/{actor.id}/level-up', headers=headers, json=level_up_intent(actor, {
        'expected_level': 3, 'ability_score_increases': {'str': 2}, 'feature_choices': {'student_of_war_tool': 'smith'}}))
    assert invalid.status_code == 400, invalid.text
    advanced = await client.post(f'/characters/{actor.id}/level-up', headers=headers, json=level_up_intent(actor, {
        'expected_level': 3, 'ability_score_increases': {'str': 2}}))
    assert advanced.status_code == 200, advanced.text
    await db_session.refresh(actor)
    assert actor.level == 4 and actor.tool_proficiencies.count('织布工具') == 1
    assert actor.class_resources['feature_choices']['student_of_war_tool'] == 'weaver'


async def test_student_tool_unlocks_at_level_three_with_existing_background_tools(client, db_session, sample_user):
    derived = calc_derived('Fighter', 2, SCORES)
    actor = Character(id='tool-student', user_id=sample_user.id, name='Student', race='Human',
        char_class='Fighter', level=2, ability_scores=SCORES, derived=derived, hp_current=derived['hp_max'],
        class_resources={}, fighting_style='Defense', tool_proficiencies=['盗贼工具'], is_player=True)
    db_session.add(actor)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    response = await client.post(f'/characters/{actor.id}/level-up', headers=headers, json=level_up_intent(actor, {
        'expected_level': 2, 'subclass_choice': 'Battle Master', 'maneuver_choices': ['trip', 'precision', 'disarm'],
        'feature_choices': {'student_of_war_tool': 'alchemist'}}))
    assert response.status_code == 200, response.text
    await db_session.refresh(actor)
    assert actor.tool_proficiencies == ['盗贼工具', '炼金工具']
    assert response.json()['character']['tool_proficiencies'] == actor.tool_proficiencies


async def test_relentless_recovers_at_new_initiative_but_never_on_snapshot(client, db_session,
        sample_session, sample_module, sample_character, sample_user):
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 15
    hero.derived = calc_derived('Fighter', 15, hero.ability_scores, 'Battle Master')
    hero.class_resources = {'superiority_dice_remaining': 0}
    await init_combat(session=sample_session, initial_enemies=[{'name': 'Bandit', 'hp': 70}],
        characters=[hero], module=sample_module, db=db_session)
    await db_session.commit()
    await db_session.refresh(hero)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == sample_session.id))
    entry = next(row for row in combat.turn_order if row['character_id'] == hero.id)
    assert hero.class_resources['superiority_dice_remaining'] == 1
    assert entry['initiative_recovery']['recovered'] == 1
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == sample_session.id))).all()
    assert len([log for log in logs if (log.dice_result or {}).get('feature') == 'relentless']) == 1
    hero.class_resources = {'superiority_dice_remaining': 0}
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    for _ in range(2):
        snapshot = await client.get(f'/game/combat/{sample_session.id}', headers=headers)
        assert snapshot.status_code == 200, snapshot.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 0


@pytest.mark.parametrize('replace', [False, True])
async def test_learning_and_optional_replacement_commit_once_with_milestone(client, db_session,
        sample_session, sample_character, sample_user, replace):
    from schemas.gameplay import MilestoneDefinition, MilestoneRequirement, WorldFact
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.progression_service import evaluate_milestones
    hero = sample_character
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Battle Master', 6
    hero.derived = calc_derived('Fighter', 6, hero.ability_scores, 'Battle Master')
    hero.class_resources = {'superiority_dice_remaining': 2, 'maneuvers_known': ['precision', 'trip', 'disarm']}
    state = read_gameplay_state(sample_session)
    state.progression.milestones['learn'] = MilestoneDefinition(id='learn', title='Learn', target_level=7,
        requirements=[MilestoneRequirement(kind='fact', subject_id='won')])
    state.world.facts['won'] = WorldFact(id='won', subject_id='hero', text='Complete')
    write_gameplay_state(sample_session, state)
    evaluate_milestones(sample_session, [hero])
    await db_session.commit()
    payload = {'expected_level': 6, 'request_id': 'learn-seven', 'maneuver_choices': ['rally', 'lunging']}
    if replace:
        payload['maneuver_replacement'] = {'old_maneuver': 'trip', 'new_maneuver': 'feinting'}
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    url = f'/characters/{hero.id}/level-up'
    results = await asyncio.gather(*(client.post(url, headers=headers, json=level_up_intent(hero, payload)) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(hero)
    assert hero.level == 7 and hero.class_resources['superiority_dice_remaining'] == 3
    assert hero.class_resources['maneuvers_known'] == ['precision', 'feinting' if replace else 'trip', 'disarm', 'rally', 'lunging']
    altered = {**payload, 'maneuver_replacement': {'old_maneuver': 'disarm', 'new_maneuver': 'evasive'}}
    assert (await client.post(url, headers=headers, json=level_up_intent(hero, altered))).status_code == 409
    await db_session.refresh(sample_session)
    receipt = read_gameplay_state(sample_session).progression.level_up_results['learn-seven']
    assert ('maneuver_replacement' in receipt['payload']) == replace
