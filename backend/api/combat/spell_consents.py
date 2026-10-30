"""Out-of-turn willingness; confirmation never executes or pays for a spell."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import CombatState
from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import _broadcast_combat
from api.combat.mutation_route import CombatMutationRoute
from api.combat.schemas import SpellConsentRequest
from schemas.combat_responses import SpellConsentResult
from schemas.ws_events import CombatUpdate
from services.character_roster import CharacterRoster
from services.combat_command_service import replay_for_current_operator, remember_combat_response
from services.spell_consent_service import change_consent
from services.state_revision_service import commit_revisioned

router = APIRouter(prefix='/game', tags=['combat'], route_class=CombatMutationRoute)


@router.post('/combat/{session_id}/spell-consent', response_model=SpellConsentResult)
async def spell_consent(session_id: str, req: SpellConsentRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    key = f'spell-consent:{req.request_id}'
    replay = await replay_for_current_operator(db, session, user_id, key, req.model_dump())
    if replay is not None:
        return replay
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id)
                             .order_by(CombatState.created_at.desc()))
    if not session.combat_active or not combat or str(combat.id) != req.combat_id:
        raise HTTPException(409, '战斗已改变，请刷新后重试。')
    party = {str(c.id): c for c in await CharacterRoster(db, session).party()}
    entities = {**party, **{str(e['id']): e for e in (session.game_state or {}).get('enemies', []) if e.get('id')}}
    caster, target = entities.get(req.caster_id), entities.get(req.target_id)
    if caster is None or target is None:
        raise HTTPException(400, '请选择当前战役和遭遇内的生物。')
    actor_id = req.caster_id if req.action == 'request' else req.target_id
    if actor_id not in party:
        raise HTTPException(403, '非队伍生物的意愿由其自身决定，不能替它请求或回应。')
    await assert_can_act(session, user_id, actor_id, db,
                         require_current_turn=False, allow_incapacitated=True)
    if req.action == 'request':
        from services.spell_service import spell_service
        from services.rule_support_service import spell_admission_error
        from services.third_caster_learning_service import third_caster_spell_access_error
        from services.spell_reference_service import canonical_spell_name
        name = canonical_spell_name(req.spell_name, caster)
        spell = spell_service.get(name)
        error = spell_admission_error(req.spell_name, spell) or third_caster_spell_access_error(
            caster, req.spell_name, spell, 4)
        if error:
            raise HTTPException(400, error)
        from services.spell_effect_identity_service import same_effect_spell
        if not any(same_effect_spell({'spell_name': name}, {'spell_name': req.spell_name})
                   for name in [*(caster.known_spells or []), *(caster.prepared_spells or [])]):
            raise HTTPException(400, '请先学习或准备石皮术，再请求目标确认意愿。')
    record = await change_consent(db, session=session, combat=combat, caster=caster, target=target,
        action=req.action, expected_version=req.expected_version)
    response = {'consent_id': record['id'], 'status': record['status'], 'version': record['version'],
        'caster_id': req.caster_id, 'target_id': req.target_id}
    remember_combat_response(session, key=key, combat_id=combat.id, actor_id=actor_id,
        payload=req.model_dump(), response=response)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='spell_consent'), db)
    return response
