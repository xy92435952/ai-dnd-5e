"""Explicit house rule: an action and a free hand to drag one downed ally.

Same or smaller size, double base movement, separate occupied squares. No weight
simulation. Rescue never heals, stabilizes or suppresses death saving throws.
"""
from fastapi import HTTPException
from models import Character, GameLog
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
from services.combat_grapple_rules_service import entity_size, grapple_admission_error, grapple_sources
from services.combat_turn_state_service import save_turn_state
from services.dnd_rules import get_life_state, normalize_conditions


def _get(entity, name, default=None):
    return entity.get(name, default) if isinstance(entity, dict) else getattr(entity, name, default)


def valid_rescue_link(actor, target, positions):
    if actor is None or target is None:
        return False
    aid, tid = str(_get(actor,'id')), str(_get(target,'id'))
    a,b=(positions or {}).get(aid), (positions or {}).get(tid)
    return bool(a and b and aid != tid and max(abs(a['x']-b['x']),abs(a['y']-b['y'])) <= 1
        and get_life_state(actor)=='alive' and not set(normalize_conditions(_get(actor,'conditions',[]) or [])).intersection({'unconscious','incapacitated','paralyzed','petrified','stunned'})
        and not (_get(actor,'class_resources',{}) or {}).get('wild_shape_active')
        and get_life_state(target) in {'dying','stable'}
        and (_get(actor,'class_resources',{}) or {}).get('rescue_target')==tid
        and (_get(target,'class_resources',{}) or {}).get('assisted_by')==aid)


def release_rescue(actor, target=None):
    resources=dict(actor.class_resources or {})
    resources.pop('rescue_target',None)
    actor.class_resources=resources
    if target and (target.class_resources or {}).get('assisted_by')==str(actor.id):
        target.class_resources={k:v for k,v in (target.class_resources or {}).items() if k!='assisted_by'}


async def rescue_candidate(db, actor, positions):
    target_id=(actor.class_resources or {}).get('rescue_target') if actor else None
    if not target_id:return None
    target=await db.get(Character,target_id)
    if not valid_rescue_link(actor,target,positions) or grapple_sources(target.condition_durations) or grapple_admission_error(actor,target,positions,action_type='grapple'):
        release_rescue(actor,target)
        return None
    return target


async def release_separated_rescues(db, session, combat, moved_ids):
    """Release paired rescue links outside reach after all descents finish."""
    if not moved_ids:
        return
    party = {str(character.id): character for character in await CharacterRoster(db, session).party()
             if character.session_id is None or str(character.session_id) == str(session.id)}
    positions = combat.entity_positions or {}
    for actor_id, actor in party.items():
        target_id = str((actor.class_resources or {}).get('rescue_target') or '')
        if actor_id not in moved_ids and target_id not in moved_ids:
            continue
        target = party.get(target_id)
        start, end = positions.get(actor_id), positions.get(target_id)
        if not (target and start and end and (target.class_resources or {}).get('assisted_by') == actor_id):
            continue
        reach = max(5, int((actor.derived or {}).get('grapple_reach_ft', 5)))
        horizontal = max(abs(start['x'] - end['x']), abs(start['y'] - end['y'])) * 5
        height = abs((start.get('z') or 0) - (end.get('z') or 0))
        if max(horizontal, height) > reach:
            release_rescue(actor, target)


async def resolve_rescue(db, *, session, combat, player, target_id, turn_state, release=False):
    try:validate_can_take_action(player)
    except CombatActionRuleError as exc:raise HTTPException(exc.status_code,exc.detail) from exc
    if release:
        target=await db.get(Character,(player.class_resources or {}).get('rescue_target')) if (player.class_resources or {}).get('rescue_target') else None
        release_rescue(player,target)
        narration=f'{player.name}放下了救援中的同伴。'
    else:
        from services.combat_action_rules_service import require_slow_action
        require_slow_action(player, turn_state, 'action')
        if turn_state.get('action_used') or turn_state.get('attacks_made',0):
            raise HTTPException(400,'救援拖拽需要一个完整动作。')
        party=await CharacterRoster(db,session).party()
        target=next((c for c in party if str(c.id)==str(target_id)),None)
        if not target or str(target.id)==str(player.id):raise HTTPException(400,'请选择本队倒地的同伴。')
        if get_life_state(target) not in {'dying','stable'}:raise HTTPException(400,'救援拖拽仅用于活着的倒地同伴。')
        if (player.class_resources or {}).get('wild_shape_active'):raise HTTPException(400,'基础救援需要空手，请先恢复原形。')
        if (player.class_resources or {}).get('rescue_target'):raise HTTPException(400,'请先放下当前同伴。')
        if (target.class_resources or {}).get('assisted_by'):raise HTTPException(400,'该同伴已经被另一人扶住。')
        held=[str(c.id) for c in party if str(player.id) in grapple_sources(c.condition_durations)]
        held += [str(e.get('id')) for e in (session.game_state or {}).get('enemies',[]) if str(player.id) in grapple_sources(e.get('condition_durations'))]
        error=grapple_admission_error(player,target,combat.entity_positions,action_type='grapple',held_targets=held)
        if error:raise HTTPException(400,error)
        if entity_size(target)>entity_size(player):raise HTTPException(400,'基础救援只能拖拽同等或更小体型的同伴。')
        if grapple_sources(target.condition_durations):raise HTTPException(400,'同伴仍被擒抱，须先解除控制。')
        player.class_resources={**(player.class_resources or {}),'rescue_target':str(target.id)}
        target.class_resources={**(target.class_resources or {}),'assisted_by':str(player.id)}
        turn_state['action_used']=True
        save_turn_state(combat,str(player.id),turn_state)
        narration=f'{player.name}扶住{target.name}，可以拖拽移动（基础代价翻倍；未治疗或稳定）。'
    db.add(GameLog(session_id=session.id,role='player',content=narration,log_type='combat'))
    return {'action':'release_rescue' if release else 'rescue_drag','narration':narration,
        'target_id':str(target.id) if target else None,'turn_state':turn_state,'class_resources':player.class_resources,
        'combat_over':False,'outcome':None}


async def clear_rescue_links(db, session):
    from sqlalchemy import select
    rows=await db.execute(select(Character).where(Character.session_id==str(session.id)))
    for character in rows.scalars().all():
        resources=character.class_resources or {}
        if 'rescue_target' in resources or 'assisted_by' in resources:
            character.class_resources={k:v for k,v in resources.items() if k not in {'rescue_target','assisted_by'}}
