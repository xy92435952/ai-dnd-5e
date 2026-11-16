"""Private Shatter object facts and typed, idempotent world damage.

The area coordinator supplies the authoritative in-area IDs and the shared
damage after Cutting Words. Objects receive no attack/save or creature hooks.
"""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.object_combat import ObjectCombatProfile, ObjectDamageApplication, ObjectDamageResult
from services.combat_object_service import BINDINGS, _bound_object, _present
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id


def _snapshot(session, combat, entity, position):
    return {'version': 1, 'kind': 'shatter_object', 'id': entity.id, 'name': entity.name,
        'combat_id': str(combat.id), 'session_id': str(session.id),
        'location_id': entity.location_id, 'plane': plane_of(None, session),
        'geometry_revision': entity.object_combat.geometry_revision,
        'position': deepcopy(position), 'visibility': entity.visibility.model_dump(mode='json'),
        'public_visible': entity.visibility.scope == 'party',
        'profile': entity.object_combat.model_dump(mode='json', exclude={'applications'})}


def collect_bound_area_objects(session, combat):
    """Private candidates including hidden objects; membership belongs to geometry."""
    state = read_gameplay_state(session)
    rows = []
    for identity in dict.fromkeys(((combat.grid_data or {}).get(BINDINGS) or {}).get('object_ids') or []):
        entity = state.world.entities.get(identity)
        if (entity is None or not _present(entity, session)
                or str(entity.state.get('current_plane') or plane_of(None, session)).casefold() != plane_of(None, session).casefold()):
            continue
        if entity.object_combat and (entity.object_combat.hp_current <= 0
                or entity.object_combat.worn_or_carried or entity.object_combat.magical is True):
            continue
        try:
            entity, position = _bound_object(session, combat, identity, state=state)
        except HTTPException:
            raise HTTPException(400, '当前区域的场景位置资料不完整，无法开始范围结算。') from None
        if entity.object_combat.hp_current > 0:
            rows.append(_snapshot(session, combat, entity, position))
    return rows


def prepare_shatter_object_targets(session, combat, object_ids):
    """Validate original eligibility only for the coordinator's in-area objects."""
    state = read_gameplay_state(session)
    snapshots = []
    for identity in dict.fromkeys(object_ids):
        entity, point = _bound_object(session, combat, identity, state=state)
        profile = entity.object_combat
        if profile.hp_current <= 0 or profile.worn_or_carried or profile.magical is True:
            continue
        if profile.magical is not False or profile.thunder_response is None:
            raise HTTPException(400, '当前区域的场景规则资料不完整，无法开始范围结算。')
        snapshots.append(_snapshot(session, combat, entity, point))
    return snapshots


def apply_shatter_object_damage(session, combat, snapshot, *, damage, application_id):
    """Apply one original area injury, or replay it without touching world state."""
    if (not isinstance(snapshot, dict) or snapshot.get('version') != 1
            or snapshot.get('kind') != 'shatter_object' or snapshot.get('combat_id') != str(combat.id)
            or snapshot.get('session_id') != str(session.id) or str(combat.session_id) != str(session.id)
            or type(damage) is not int or damage < 0 or not isinstance(application_id, str) or not application_id):
        raise HTTPException(409, '物体范围伤害缺少有效的原始结算记录。')
    try:
        original = ObjectCombatProfile.model_validate(snapshot.get('profile'), strict=True)
    except (ValidationError, TypeError):
        raise HTTPException(409, '物体范围伤害缺少有效的原始属性记录。') from None
    if (original.magical is not False or original.worn_or_carried or original.thunder_response is None
            or type(snapshot.get('geometry_revision')) is not int
            or snapshot['geometry_revision'] != original.geometry_revision
            or not isinstance(snapshot.get('visibility'), dict)):
        raise HTTPException(409, '物体范围伤害缺少有效的原始属性记录。')
    fingerprint = sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    state = read_gameplay_state(session)
    entity = state.world.entities.get(snapshot.get('id'))
    if entity is None or entity.kind != 'object' or entity.object_combat is None:
        raise HTTPException(409, '原范围伤害物体已不存在，不能改为其他目标。')
    profile = entity.object_combat
    previous = profile.applications.get(application_id)
    if previous is not None:
        if (previous.combat_id, previous.requested_damage, previous.damage_type, previous.hit,
                previous.snapshot_fingerprint) != (str(combat.id), damage, 'thunder', None, fingerprint):
            raise HTTPException(409, '原物体范围伤害不能更换来源、类型或伤害结果。')
        return {**previous.result.model_dump(), '_object_visibility': deepcopy(snapshot['visibility']),
            'public_visible': snapshot['visibility'].get('scope') == 'party'}
    # The area coordinator has formed this event before saves/defenses. Do not
    # reinterpret its target from later movement, ownership or profile changes.
    if (snapshot.get('location_id') != current_location_id(session)
            or snapshot.get('plane') != plane_of(None, session)):
        raise HTTPException(409, '原范围伤害物体的场景已失效。')
    response = original.thunder_response
    adjusted = (0 if response == 'immune' else damage // 2 if response == 'resistant'
        else damage * 2 if response == 'vulnerable' else damage)
    amount = adjusted if adjusted >= original.damage_threshold else 0
    result = ObjectDamageResult(id=entity.id, name=snapshot.get('name', entity.name),
        hp_before=profile.hp_current, hp_current=max(0, profile.hp_current - amount), hp_max=profile.hp_max,
        damage=amount, damage_type='thunder', burning=profile.burning, ignited=False,
        destroyed=profile.hp_current <= amount)
    profile.hp_current = result.hp_current
    profile.applications[application_id] = ObjectDamageApplication(combat_id=str(combat.id),
        requested_damage=damage, hit=None, damage_type='thunder', snapshot_fingerprint=fingerprint, result=result)
    write_gameplay_state(session, state)
    return {**result.model_dump(), '_object_visibility': deepcopy(snapshot['visibility']),
        'public_visible': snapshot['visibility'].get('scope') == 'party'}
