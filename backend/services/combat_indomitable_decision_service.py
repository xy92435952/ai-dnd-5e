"""Resume a saved failed-save decision through the existing combat command queue."""
from fastapi import HTTPException

from services.indomitable_service import PENDING_INDOMITABLE, reroll_failed_save
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_death_save_service import turn_token, finish_turn_death_save
from services.combat_command_service import remember_combat_response
from services.state_revision_service import commit_revisioned


async def resolve_indomitable_decision(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    pending = state.get(PENDING_INDOMITABLE)
    if (not pending or pending['pending_reaction_id'] != req.pending_reaction_id
            or str(combat.id) != req.combat_id or req.reaction_type not in {'indomitable', 'decline'}):
        raise HTTPException(409, '豁免选择已经改变，请刷新战斗状态。')
    continuation = pending['continuation']
    if continuation['kind'] != 'death_save' or continuation['turn_token'] != turn_token(combat):
        raise HTTPException(409, '豁免所属回合已经改变，请刷新。')
    save = pending['save_result']
    if req.reaction_type == 'indomitable':
        save = reroll_failed_save(character, save, death_save=True)
    state.pop(PENDING_INDOMITABLE, None)
    save_turn_state(combat, character.id, state)
    result = finish_turn_death_save(db, session, combat, character, save,
        use_bardic_inspiration=continuation.get('use_bardic_inspiration', False))
    original_token = continuation['turn_token']
    from services.encounter_objectives import automatic_objective
    if automatic_objective(combat):
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        from services.combat_service import CombatService
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
        result = {**result, 'combat_over': over, **({'outcome': outcome} if over else {})}
    result = {**result, 'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'reaction_prompt': None}
    if save.get('indomitable'):
        result['dice_roll'] = {'faces': 20, 'result': save['d20'], 'rolls': save['indomitable']['rolls'],
            'count': len(save['indomitable']['rolls']), 'label': '不屈：死亡豁免'}
    remember_combat_response(session, key=f'death-save:{combat.id}:{original_token}:{character.id}',
        combat_id=str(combat.id), actor_id=str(character.id), payload={'character_id': character.id,
            'combat_id': str(combat.id), 'expected_turn_token': original_token,
            'use_bardic_inspiration': continuation.get('use_bardic_inspiration', False)}, response=result)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=req.model_dump(exclude={'cutting_words_roll', 'bardic_inspiration_roll'}), response=result)
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='death_save', actor_id=str(character.id),
        actor_name=character.name, target_id=str(character.id), target_name=character.name,
        narration=result['narration'], target_state=result['target_state'], dice_result=result['dice_result'],
        death_save=result['death_save'], combat_over=result.get('combat_over', False),
        outcome=result.get('outcome') if result.get('combat_over') else None), db=db)
    return result
